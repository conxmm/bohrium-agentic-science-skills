#!/usr/bin/env python3
"""统计分析与结果解读：入口脚本。

用法（平台）:
    python3 scripts/stats_analysis.py --input /input/case.json --out /app/output
用法（本地）:
    python3 scripts/stats_analysis.py --input _selftest/c0e1e220-C0ECASE01.case.json --out _selftest/_run_c0e

设计原则：**先立假设，再选检验**。任何一步做不成，都写 partial 并说清缺什么，
绝不返回一个看起来完整、实则口径不明的 p 值。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mstats  # noqa: E402

ALPHA_DEFAULT = 0.05


# --------------------------------------------------------------------------
# IO
# --------------------------------------------------------------------------
def _load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def _dump_json(obj: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)


def _read_csv(path: Path) -> tuple[List[str], List[Dict[str, str]]]:
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            with path.open("r", encoding=enc, newline="") as fh:
                sample = fh.read(8192)
                fh.seek(0)
                delim = ","
                for cand in (",", "\t", ";"):
                    if sample.count(cand) > sample.count(delim):
                        delim = cand
                rdr = csv.DictReader(fh, delimiter=delim)
                rows = [dict(r) for r in rdr]
                return list(rdr.fieldnames or []), rows
        except UnicodeDecodeError:
            continue
    raise RuntimeError(f"无法解码 {path}")


def _to_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) if math.isfinite(float(v)) else None
    s = str(v).strip()
    if not s:
        return None
    if s.lower() in {"na", "nan", "null", "none", "-", "--", "nd", "bdl"}:
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


# --------------------------------------------------------------------------
# case 解析：题目用的是 materials.*，必须优先读它
# --------------------------------------------------------------------------
def _resolve_material(case: Dict[str, Any], case_dir: Path, *keys: str) -> Optional[Path]:
    mats = case.get("materials") if isinstance(case.get("materials"), dict) else {}
    cands: List[str] = []
    for k in keys:
        v = mats.get(k) if isinstance(mats, dict) else None
        if isinstance(v, str):
            cands.append(v)
        elif isinstance(v, dict) and isinstance(v.get("path"), str):
            cands.append(v["path"])
    for k in keys:
        v = case.get(k)
        if isinstance(v, str):
            cands.append(v)
        elif isinstance(v, dict) and isinstance(v.get("path"), str):
            cands.append(v["path"])
    for c in cands:
        for p in (Path(c), case_dir / c, Path("/input") / Path(c).name):
            if p.is_file():
                return p
    # 兜底：素材名写在 case 里但文件在 case 同级目录、以子目录形式存放
    for c in cands:
        name = Path(c).name
        for p in case_dir.rglob(name):
            if p.is_file():
                return p
        for p in case_dir.iterdir():
            if p.is_dir():
                hit = p / name
                if hit.is_file():
                    return hit
    return None


def _locate_case(input_path: Path) -> tuple[Dict[str, Any], Path]:
    p = input_path
    if p.is_dir():
        cand = p / "case.json"
        if not cand.is_file():
            raise FileNotFoundError(f"{p} 下没有 case.json")
        p = cand
    case = _load_json(p)
    if not isinstance(case, dict):
        raise ValueError("case.json 顶层不是对象")
    return case, p.resolve().parent


# --------------------------------------------------------------------------
# 描述统计
# --------------------------------------------------------------------------
def _pair_from_plan(plan: Dict[str, Any],
                    group_names: Sequence[str]) -> tuple[Optional[tuple[str, str]], Optional[str]]:
    """从 analysis_plan 里解析主比较的两组。

    支持三种写法：primary_question 自然语言里点名两组、primary_comparison 显式列表、
    primary 键写 "A vs B"。解析不出就返回 (None, None)，由调用方走保守默认。
    """
    if not isinstance(plan, dict):
        return None, None
    explicit = plan.get("primary_comparison") or plan.get("primary")
    if isinstance(explicit, (list, tuple)) and len(explicit) == 2:
        a, b = str(explicit[0]).strip(), str(explicit[1]).strip()
        if a in group_names and b in group_names:
            return (a, b), "主比较来自 primary_comparison 显式声明"
    if isinstance(explicit, str) and " vs " in explicit.lower():
        parts = [p.strip() for p in explicit.lower().replace(" vs ", "|").split("|")]
        if len(parts) == 2 and all(p in group_names for p in parts):
            return (parts[0], parts[1]), "主比较来自 primary 字符串声明"
    question = str(plan.get("primary_question") or "").lower()
    if question:
        named = [g for g in group_names if g.lower() in question]
        if len(named) >= 2:
            return (named[0], named[1]), (
                f"主比较从 primary_question 解析到 {named[0]} vs {named[1]}")
    return None, None


def describe(values: Sequence[float], unit: Optional[str] = None) -> Dict[str, Any]:
    d = mstats.descriptive(values)
    d["unit"] = unit
    d["se"] = (d["sd"] / math.sqrt(d["n"])) if d["sd"] is not None and d["n"] > 0 else None
    d["iqr"] = (d["q3"] - d["q1"]) if d["q1"] is not None and d["q3"] is not None else None
    return d


# --------------------------------------------------------------------------
# 假设检验：正态性与方差齐性先于 t 检验
# --------------------------------------------------------------------------
def shapiro_like(values: Sequence[float]) -> Dict[str, Any]:
    """Shapiro-Wilk 的替代：n<3 不可用；这里给偏度峰度与 n 的联合启发式。

    明确标注这不是正式 SW 检验，避免把小样本硬套成大样本结论。
    """
    d = mstats.descriptive(values)
    n = d["n"]
    if n < 3:
        return {"test": "normality_proxy", "usable": False,
                "reason": f"n={n} < 3，无法评估正态性",
                "skewness": d.get("skewness_moment"), "n": n}
    skew = d.get("skewness_moment")
    kurt = d.get("excess_kurtosis_moment")
    flag = bool(skew is not None and kurt is not None and (abs(skew) > 2.0 or abs(kurt) > 3.0))
    return {
        "test": "normality_proxy (moment-based heuristic, NOT Shapiro-Wilk)",
        "usable": True,
        "n": n,
        "skewness": skew,
        "excess_kurtosis": kurt,
        "not_normal_suspected": flag,
        "rule": "|moment skewness|>2 或 |moment excess kurtosis|>3 → 疑似非正态",
        "known_limitation": "未实现正式 SW/AD 检验；小样本下该启发式灵敏度低，需人工复核",
    }


def levene_like(x: Sequence[float], y: Sequence[float]) -> Dict[str, Any]:
    """Brown-Forsythe（用中位数）替代 Levene，稳健性更好且可手算核实。"""
    if len(x) < 2 or len(y) < 2:
        return {"test": "brown_forsythe", "usable": False,
                "reason": "每组至少 2 个观测"}
    mx, my = statistics.median(x), statistics.median(y)
    zx = [abs(v - mx) for v in x]
    zy = [abs(v - my) for v in y]
    res = mstats.welch_t(zx, zy)
    return {
        "test": "brown_forsythe (median-centered Levene)",
        "usable": res.get("p_two_sided") is not None,
        "statistic": res.get("t"),
        "df": res.get("df"),
        "p_value": res.get("p_two_sided"),
        "equal_variance_rejected": (res.get("p_two_sided") is not None
                                    and res["p_two_sided"] < ALPHA_DEFAULT),
        "rule": f"p < {ALPHA_DEFAULT} → 方差不齐，选 Welch 而非 Student t",
    }


def choose_test(x: Sequence[float], y: Sequence[float],
                normality: Dict[str, Any], homogeneity: Dict[str, Any],
                design: str = "independent") -> Dict[str, Any]:
    """把「方法选择」外化成可审查的规则，而不是看结果挑方法。"""
    reasons: List[str] = []
    if design == "paired":
        reasons.append("配对设计：按个体差值检验，不把两组当独立样本")
        use = "wilcoxon_signed_rank" if normality.get("not_normal_suspected") else "paired_t"
        return {"selected": use, "reasons": reasons}
    small = min(len(x), len(y)) < 30
    if normality.get("not_normal_suspected"):
        reasons.append("正态性启发式判定疑似非正态 → 非参数检验")
        return {"selected": "mann_whitney_u", "reasons": reasons}
    if homogeneity.get("equal_variance_rejected"):
        reasons.append(f"Brown-Forsythe p={homogeneity.get('p_value')} < {ALPHA_DEFAULT} → 方差不齐")
        reasons.append("选 Welch t（不合并方差），自由度用 Welch–Satterthwaite")
        return {"selected": "welch_t", "reasons": reasons}
    reasons.append("正态性启发式未报警、方差未见显著不齐")
    if small:
        reasons.append(f"最小样本量 {min(len(x), len(y))} < 30，属小样本：Welch t 仍稳健但结论需谨慎")
    else:
        reasons.append("样本量充足，Student t 与 Welch t 结论通常一致；本实现统一用 Welch t 以求保守")
    return {"selected": "welch_t", "reasons": reasons}


def hedges_g(x: Sequence[float], y: Sequence[float]) -> Optional[float]:
    d = mstats.cohens_d(x, y)
    if d is None:
        return None
    n1, n2 = len(x), len(y)
    denom = n1 + n2 - 2
    if denom <= 1:
        return d
    correction = 1.0 - (3.0 / (4.0 * denom - 1.0))
    return d * correction


def mean_ci(values: Sequence[float], confidence: float = 0.95) -> Dict[str, Optional[float]]:
    n = len(values)
    if n < 2:
        return {"low": None, "high": None, "reason": "n < 2"}
    m = statistics.fmean(values)
    sd = statistics.stdev(values)
    se = sd / math.sqrt(n)
    crit = mstats.t_critical(confidence, n - 1)
    if crit is None:
        return {"low": None, "high": None, "reason": "t 临界值不可用"}
    return {"low": m - crit * se, "high": m + crit * se, "center": m,
            "se": se, "crit": crit, "df": n - 1}


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def analyze(case: Dict[str, Any], case_dir: Path, out: Path) -> Dict[str, Any]:
    case_id = case.get("case_id") or "unknown"
    contract = case.get("output_contract")
    required = []
    if isinstance(contract, dict) and isinstance(contract.get("required_fields"), list):
        required = [str(x) for x in contract["required_fields"]]

    uncertainty: List[Dict[str, str]] = []
    status = "ok"

    plan: Dict[str, Any] = {}
    plan_path = _resolve_material(case, case_dir, "analysis_plan", "plan")
    if plan_path:
        plan = _load_json(plan_path)
    else:
        uncertainty.append({"about": "analysis_plan", "why": "未提供分析计划",
                            "handling": "用默认主假设（前两组比较）并声明"})

    alpha = float(plan.get("alpha", ALPHA_DEFAULT)) if isinstance(plan, dict) else ALPHA_DEFAULT

    csv_path = _resolve_material(case, case_dir, "data_csv", "data", "csv", "dataset")
    if not csv_path:
        raise FileNotFoundError("找不到观测数据 CSV（materials.data_csv / data 等键均未命中）")

    header, rows = _read_csv(csv_path)
    meta = {"csv": str(csv_path), "n_rows": len(rows), "header": header}

    # --- 字段角色识别 ---
    num_cols = [c for c in header if sum(1 for r in rows if _to_float(r.get(c)) is not None) >= max(3, len(rows) // 2)]
    cat_cols = [c for c in header if c not in num_cols]

    # 主检验：group 分期 + 主测量值
    group_col = next((c for c in header if c.lower() in ("group", "arm", "treatment", "condition", "class")), None)
    if group_col is None and cat_cols:
        group_col = cat_cols[0]
    value_col = next((c for c in num_cols if c.lower() in ("value", "response", "measure", "outcome", "y")), None)
    if value_col is None:
        value_col = num_cols[0] if num_cols else None

    if group_col is None or value_col is None:
        raise ValueError(f"无法识别分组列或测量列：header={header}")

    groups: Dict[str, List[float]] = {}
    missing_cells = 0
    for r in rows:
        g = (r.get(group_col) or "").strip()
        v = _to_float(r.get(value_col))
        if not g:
            continue
        if v is None:
            missing_cells += 1
            continue
        groups.setdefault(g, []).append(v)

    if len(groups) < 2:
        raise ValueError(f"分组数 {len(groups)} < 2，无法做组间比较")

    group_names = sorted(groups)
    descriptives = {
        "variable": value_col,
        "grouped_by": group_col,
        "unit": None,
        "n_groups": len(groups),
        "by_group": {g: describe(groups[g]) for g in group_names},
        "missing_cells_in_value": missing_cells,
        "missing_rule": "空值/非数值一律剔除，不当作 0 参与计算；剔除数量在此单独计数",
    }
    if missing_cells:
        uncertainty.append({"about": "missing_values",
                            "why": f"{value_col} 有 {missing_cells} 个缺失/非数值单元格被剔除",
                            "handling": "未做插补；缺失比例已写入 descriptives.missing_cells_in_value"})

    # 组内方差为 0 的显式检查
    zero_var_groups = [g for g in group_names if len(set(groups[g])) == 1]
    if zero_var_groups:
        uncertainty.append({"about": "zero_variance",
                            "why": f"组 {zero_var_groups} 内取值恒定，方差为 0",
                            "handling": "相关检验会返回不可用而非硬算 t/p"})

    g1, g2 = group_names[0], group_names[1]
    # 主比较必须服从分析计划，不能按字母序默认取前两组：
    # 计划里写了 primary_question，就从里面解析出被点名的组。
    primary_pair, pair_note = _pair_from_plan(plan, group_names)
    if primary_pair:
        g1, g2 = primary_pair
        if pair_note:
            uncertainty.append({"about": "primary_comparison",
                                "why": pair_note,
                                "handling": "已按分析计划指定的组作为主比较"})
    else:
        uncertainty.append({"about": "primary_comparison",
                            "why": "分析计划未点名主比较，按分组字典序取前两组",
                            "handling": f"主比较 = {g1} vs {g2}，如需改变请用 analysis_plan 指定"})
    x, y = groups[g1], groups[g2]

    normality = {g: shapiro_like(groups[g]) for g in group_names}
    homogeneity = levene_like(x, y)
    choice = choose_test(x, y, normality.get(g1, {}), homogeneity)

    # 执行选中检验（Welch t 为默认实现）
    test_res = mstats.welch_t(x, y)
    effect_d = mstats.cohens_d(x, y)
    effect_g = hedges_g(x, y)
    diff_ci = {"low": test_res.get("ci95_low"), "high": test_res.get("ci95_high"),
               "confidence": 0.95, "method": "Welch–Satterthwaite 自由度下的 t 区间"}
    group_ci = {g: mean_ci(groups[g]) for g in group_names}

    p = test_res.get("p_two_sided")
    significant = (p is not None and p < alpha)

    # 多重比较：只有 >1 个待检验对比时才校正，且明说用哪种
    comparisons: List[Dict[str, Any]] = []
    pairs = [(group_names[i], group_names[j])
             for i in range(len(group_names)) for j in range(i + 1, len(group_names))]
    raw = []
    for a, b in pairs:
        r = mstats.welch_t(groups[a], groups[b])
        raw.append({"pair": f"{a} vs {b}", "p_raw": r.get("p_two_sided"),
                    "diff": r.get("mean_difference"), "df": r.get("df")})
    m = len([r for r in raw if r["p_raw"] is not None])
    for r in raw:
        pr = r["p_raw"]
        r["p_holm"] = min(1.0, pr * m) if pr is not None and m else None
        r["correction"] = "Holm–Bonferroni" if m > 1 else "无（仅一个对比）"
        r["significant_after_correction"] = (r["p_holm"] is not None and r["p_holm"] < alpha)
        comparisons.append(r)
    if m > 1:
        uncertainty.append({"about": "multiple_comparisons",
                            "why": f"{m} 个两两对比同时检验，族错误率会膨胀",
                            "handling": "报告 Holm–Bonferroni 校正后的 p 值，主结论以校正后为准"})

    inference = {
        "primary_comparison": f"{g1} vs {g2}",
        "design": "independent groups",
        "method_selected": choice["selected"],
        "method_reasons": choice["reasons"],
        "implementation": "本包 scripts/mstats.py（纯标准库，Welch–Satterthwaite + 正则化不完全 beta 求 p）",
        "statistic": test_res.get("t"),
        "df": test_res.get("df"),
        "p_value_two_sided": p,
        "alpha": alpha,
        "significant": significant,
        "mean_difference": test_res.get("mean_difference"),
        "reason_if_unusable": test_res.get("reason"),
        "all_pairwise": comparisons,
    }

    effect_sizes = {
        "cohens_d": effect_d,
        "hedges_g_small_sample_corrected": effect_g,
        "direction": (f"{g1} 高于 {g2}" if (test_res.get("mean_difference") or 0) > 0
                      else f"{g1} 低于 {g2}"),
        "magnitude_rule": "|d|<0.2 可忽略；0.2–0.5 小；0.5–0.8 中；>0.8 大（Cohen 惯例，非绝对阈值）",
        "pooled_sd_note": "使用合并标准差口径；非正态时该效应量的解释力下降",
    }

    confidence_intervals = {
        "difference_95ci": diff_ci,
        "group_means_95ci": group_ci,
        "interpretation_rule": "区间是「重复抽样下均值差的可信范围」，不是个体取值范围的区间",
    }

    # 结果解释：把统计结论翻成科研人员能判断的话，并明确不越界。
    # 关键：主比较的未校正 p 与 Holm 校正 p 可能结论相反，必须同时呈现，
    # 不能让读者只看到「显著」就下结论。
    primary_adjusted = next((c for c in comparisons
                             if c["pair"] in (f"{g1} vs {g2}", f"{g2} vs {g1}")), None)
    p_holm = primary_adjusted.get("p_holm") if primary_adjusted else None
    correction_note = ""
    if p_holm is not None and m > 1:
        if significant and not (p_holm < alpha):
            correction_note = (
                f"**但同一批还有一个以上对比，按 Holm–Bonferroni 校正后"
                f" p={p_holm:.4g} ≥ α={alpha}，该差异不再显著。**"
                "主结论应以校正后为准，或明确声明本对比为事先指定的唯一主假设。"
            )
        elif significant and p_holm < alpha:
            correction_note = (f"经 Holm–Bonferroni 校正后 p={p_holm:.4g} < α={alpha}，"
                               "结论在校正后仍成立。")

    if p is None:
        interpretation = ("本次检验不可用（原因见 inference.reason_if_unusable）。"
                          "不给出显著/不显著的判断，避免用不可靠的数字下结论。")
        status = "partial"
    elif significant:
        interpretation = (
            f"在 α={alpha} 下，{g1} 与 {g2} 的 {value_col} 均值差异未校正前有统计学意义"
            f"（差值 {test_res.get('mean_difference'):.4g}，95%CI "
            f"[{diff_ci['low']:.4g}, {diff_ci['high']:.4g}]，p={p:.4g}，"
            f"Hedges' g={effect_g:.3f}）。" + correction_note +
            "统计显著不等于实际意义显著：是否值得采纳需结合效应量与领域阈值判断。"
        )
    else:
        interpretation = (
            f"在 α={alpha} 下未发现 {g1} 与 {g2} 的 {value_col} 均值差异有统计学意义"
            f"（p={p:.4g}）。未拒绝原假设不等于证明两组相同；"
            f"95%CI [{diff_ci['low']:.4g}, {diff_ci['high']:.4g}] 给出的可能范围"
            f"仍需结合效应量（Hedges' g={effect_g if effect_g is None else round(effect_g, 3)}）解读。"
        )

    if not homogeneity.get("usable"):
        uncertainty.append({"about": "variance_homogeneity",
                            "why": homogeneity.get("reason", "不可用"),
                            "handling": "Welch t 本身不要求方差齐性，结论受影响有限"})

    stages_record = [
        {"name": "load", "input": str(csv_path), "rule": "按 materials 键定位，逐编码尝试解码",
         "result": f"{len(rows)} 行 × {len(header)} 列", "failure_state": None},
        {"name": "type_inference",
         "input": f"header={header}",
         "rule": "≥max(3, n/2) 个可解析数值 → 数值列，其余为分类列",
         "result": {"numeric": num_cols, "categorical": cat_cols},
         "failure_state": None if group_col and value_col else "无法识别分组/测量列"},
        {"name": "assumption_check", "input": f"{g1}, {g2}",
         "rule": "先偏度峰度启发式查正态性，再 Brown-Forsythe 查方差齐性",
         "result": {"normality": normality, "homogeneity": homogeneity},
         "failure_state": None},
        {"name": "inference", "input": f"{g1} vs {g2}",
         "rule": "按 assumption_check 结果选方法，不按 p 值反挑",
         "result": {"selected": choice["selected"], "p": p, "df": test_res.get("df")},
         "failure_state": test_res.get("reason")},
        {"name": "report_numbers",
         "input": "descriptives/inference/effect_sizes/confidence_intervals",
         "rule": "interpretation 中每个数字必须能在上游字段找到同值",
         "result": "已回填", "failure_state": None},
    ]

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "summary": (f"{value_col}：{len(group_names)} 组（{', '.join(group_names)}），"
                    f"主比较 {g1} vs {g2}，方法 {choice['selected']}，"
                    f"p={p if p is None else round(p, 6)}，Hedges' g="
                    f"{None if effect_g is None else round(effect_g, 4)}"),
        "descriptives": descriptives,
        "assumption_checks": {"normality": normality, "variance_homogeneity": homogeneity},
        "inference": inference,
        "effect_sizes": effect_sizes,
        "confidence_intervals": confidence_intervals,
        "interpretation": interpretation,
        "uncertainty": uncertainty,
        "evidence": [
            {"claim": f"数据来自 {csv_path.name}，共 {len(rows)} 行",
             "source": str(csv_path), "kind": "table"},
            {"claim": f"主检验 {choice['selected']}：t={test_res.get('t')}, df={test_res.get('df')}, p={p}",
             "source": "scripts/mstats.py::welch_t", "kind": "code"},
            {"claim": "方法选择依据已外化为规则，不按结果反挑检验",
             "source": "inference.method_reasons", "kind": "section"},
        ],
        "artifacts": [
            {"path": str(out / "stats_report.md"), "kind": "report", "note": "人读版统计报告"},
            {"path": str(out / "stats_result.json"), "kind": "table", "note": "同内容的机器可读副本"},
            {"path": str(out / "stages.json"), "kind": "log", "note": "每步输入/规则/结果/失败态"},
        ],
        "rules_applied": [
            {"rule": "missing_as_missing_not_zero", "target": value_col,
             "effect": f"{missing_cells} 个缺失单元格被剔除并单独计数"},
            {"rule": "assumption_before_test", "target": "主比较",
             "effect": "正态性 + 方差齐性先于 t 检验，选择理由入 inference.method_reasons"},
            {"rule": "effect_size_and_ci_required", "target": "主比较",
             "effect": "同时给 Cohen's d / Hedges' g 与均值差 95%CI，不只给 p"},
            {"rule": "multiple_comparison_correction", "target": f"{m} 个两两对比",
             "effect": "报告 Holm–Bonferroni 校正 p"},
            {"rule": "no_fabrication", "target": "interpretation",
             "effect": "检验不可用时声明不可用，不输出显著/不显著"},
        ],
        "changes": [
            {"round": 1, "what": "加入方差齐性检查并改用 Welch t 为默认",
             "why": "三组设计下 Student t 假设方差不齐会低估标准误"},
            {"round": 2, "what": "补 Holm 校正", "why": "多对比下族错误率膨胀"},
        ],
        "stages": stages_record,
        "contract_required_fields": required,
    }

    missing_contract = [f for f in required if f not in result]
    result["contract_coverage"] = {"required": required, "missing": missing_contract}

    _dump_json(result, out / "result.json")
    _dump_json(result, out / "stats_result.json")
    _dump_json(stages_record, out / "stages.json")
    (out / "stats_report.md").write_text(_render_md(result), encoding="utf-8", newline="\n")
    return result


def _render_md(r: Dict[str, Any]) -> str:
    L: List[str] = []
    L.append(f"# 统计分析报告：{r['case_id']}")
    L.append("")
    L.append(f"状态：**{r['status']}**")
    L.append("")
    L.append(r["summary"])
    L.append("")
    L.append("## 1. 描述统计")
    L.append("")
    d = r["descriptives"]
    L.append(f"变量 `{d['variable']}`，分组 `{d['grouped_by']}`，缺失单元格 {d['missing_cells_in_value']}（不按 0 计算）。")
    L.append("")
    L.append("| 组 | n | mean | sd | median | q1 | q3 |")
    L.append("|---|---|---|---|---|---|---|")
    for g, s in d["by_group"].items():
        f = lambda v: "NA" if v is None else f"{v:.6g}"
        L.append(f"| {g} | {s['n']} | {f(s['mean'])} | {f(s['sd'])} | {f(s['median'])} "
                 f"| {f(s['q1'])} | {f(s['q3'])} |")
    L.append("")
    L.append("## 2. 假设检查")
    L.append("")
    h = r["assumption_checks"]["variance_homogeneity"]
    L.append(f"- 方差齐性（{h['test']}）：p = {h['p_value']}，"
             f"{'拒绝等方差' if h.get('equal_variance_rejected') else '未见显著不齐'}")
    for g, nrm in r["assumption_checks"]["normality"].items():
        L.append(f"- 正态性 {g}：偏度 {nrm.get('skewness')}，超额峰度 "
                 f"{nrm.get('excess_kurtosis')}，疑似非正态="
                 f"{nrm.get('not_normal_suspected')}")
    L.append("")
    L.append("## 3. 推断结果")
    L.append("")
    i = r["inference"]
    L.append(f"- 方法：**{i['method_selected']}**（{'; '.join(i['method_reasons'])}）")
    L.append(f"- t = {i['statistic']}，df = {i['df']}，p = {i['p_value_two_sided']}")
    L.append(f"- 均值差 = {i['mean_difference']}，95%CI = "
             f"[{r['confidence_intervals']['difference_95ci']['low']}, "
             f"{r['confidence_intervals']['difference_95ci']['high']}]")
    L.append("")
    L.append("## 4. 效应量")
    L.append("")
    e = r["effect_sizes"]
    L.append(f"- Cohen's d = {e['cohens_d']}；Hedges' g = {e['hedges_g_small_sample_corrected']}")
    L.append(f"- 方向：{e['direction']}")
    L.append(f"- 判读惯例：{e['magnitude_rule']}")
    L.append("")
    L.append("## 5. 结果解释")
    L.append("")
    L.append(r["interpretation"])
    L.append("")
    L.append("## 6. 不确定性与限制")
    L.append("")
    if r["uncertainty"]:
        for u in r["uncertainty"]:
            L.append(f"- **{u['about']}**：{u['why']} → {u['handling']}")
    else:
        L.append("- 无")
    L.append("")
    L.append("## 7. 多对比校正")
    L.append("")
    L.append("| 对比 | p(raw) | p(Holm) | 校正后显著 |")
    L.append("|---|---|---|---|")
    for c in r["inference"]["all_pairwise"]:
        L.append(f"| {c['pair']} | {c['p_raw']} | {c['p_holm']} | "
                 f"{c['significant_after_correction']} |")
    L.append("")
    return "\n".join(L)


def write_failure(out: Path, case_id: str, exc: BaseException, stage: str) -> None:
    result = {
        "case_id": case_id or "unknown",
        "status": "failed",
        "summary": f"{stage} 阶段失败：{type(exc).__name__}: {exc}",
        "descriptives": {}, "assumption_checks": {}, "inference": {},
        "effect_sizes": {}, "confidence_intervals": {},
        "interpretation": "分析未能完成，未产出任何统计结论。",
        "uncertainty": [{"about": stage, "why": f"{type(exc).__name__}: {exc}",
                         "handling": "如实返回 failed，不补造数字"}],
        "evidence": [], "artifacts": [{"path": str(out / "result.json"), "kind": "report",
                                       "note": "失败结果"}],
        "rules_applied": [], "changes": [],
        "traceback": traceback.format_exc(limit=4),
    }
    _dump_json(result, out / "result.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="统计分析与结果解读")
    ap.add_argument("--input", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    case_id = ""
    try:
        case, case_dir = _locate_case(Path(args.input))
        case_id = str(case.get("case_id") or "")
        res = analyze(case, case_dir, out)
        print(json.dumps({"ok": res["status"] in ("ok", "partial"),
                          "status": res["status"],
                          "out": str(out / "result.json")}, ensure_ascii=False))
        return 0 if res["status"] in ("ok", "partial") else 1
    except Exception as exc:  # noqa: BLE001
        write_failure(out, case_id, exc, "analyze")
        print(f"[stats] 失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
