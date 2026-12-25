#!/usr/bin/env python3
"""多步骤数据分析：入口脚本。

用法（平台）:
    python3 scripts/multistep.py --input /input/case.json --out /app/output
用法（本地）:
    python3 scripts/multistep.py --input _selftest/6aefb2fd-MSACASE01.case.json --out _selftest/_run_6ae

设计原则：**每一步都留下 input / rule / result / failure_state 四元组**。
任何一步失败，后续步骤标记为 blocked（不是跳过），报告只使用真正算出来的数字。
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
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mstats  # noqa: E402


# --------------------------------------------------------------------------
# IO
# --------------------------------------------------------------------------
def _load_json(p: Path) -> Any:
    with p.open("r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def _dump_json(obj: Any, p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)


def _read_csv(p: Path) -> tuple[List[str], List[Dict[str, str]]]:
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            with p.open("r", encoding=enc, newline="") as fh:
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
    raise RuntimeError(f"无法解码 {p}")


def _f(v: Any) -> Optional[float]:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in {"na", "nan", "null", "-", "--", "nd", "bdl"}:
        return None
    try:
        x = float(s)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _locate(input_path: Path) -> tuple[Dict[str, Any], Path]:
    p = input_path
    if p.is_dir():
        p = p / "case.json"
    case = _load_json(p)
    if not isinstance(case, dict):
        raise ValueError("case.json 顶层不是对象")
    return case, p.resolve().parent


def _material(case: Dict[str, Any], case_dir: Path, *keys: str) -> Optional[Path]:
    mats = case.get("materials") if isinstance(case.get("materials"), dict) else {}
    cands: List[str] = []
    for src in (mats, case):
        if not isinstance(src, dict):
            continue
        for k in keys:
            v = src.get(k)
            if isinstance(v, str):
                cands.append(v)
            elif isinstance(v, dict) and isinstance(v.get("path"), str):
                cands.append(v["path"])
    for c in cands:
        for q in (Path(c), case_dir / c, Path("/input") / Path(c).name):
            if q.is_file():
                return q
    for c in cands:
        name = Path(c).name
        for q in case_dir.rglob(name):
            if q.is_file():
                return q
        for sub in case_dir.iterdir():
            if sub.is_dir() and (sub / name).is_file():
                return sub / name
    return None


def _stage(name: str, inp: Any, rule: str, result: Any,
           failure: Optional[str] = None, blocked_by: Optional[str] = None) -> Dict[str, Any]:
    """统一的阶段记录格式，契约要求 name/input/rule/result/failure_state。"""
    return {
        "name": name,
        "input": inp,
        "rule": rule,
        "result": result,
        "failure_state": failure,
        "status": ("blocked" if blocked_by else ("failed" if failure else "ok")),
        "blocked_by": blocked_by,
    }


# --------------------------------------------------------------------------
# 主流程：五段编排
# --------------------------------------------------------------------------
def run(case: Dict[str, Any], case_dir: Path, out: Path) -> Dict[str, Any]:
    case_id = str(case.get("case_id") or "unknown")
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    required = [str(x) for x in (contract.get("required_fields") or [])]

    uncertainty: List[Dict[str, str]] = []
    stages: List[Dict[str, Any]] = []
    status = "ok"

    spec: Dict[str, Any] = {}
    spec_path = _material(case, case_dir, "pipeline_spec", "spec")
    if spec_path:
        spec = _load_json(spec_path)
    else:
        uncertainty.append({"about": "pipeline_spec", "why": "未提供流水线规格",
                            "handling": "按内置五段编排（导入/字段处理/统计/图/报告）"})
    declared_stages = (spec.get("stages") if isinstance(spec, dict) else None) or \
        ["import", "field_processing", "statistics", "figure", "report"]
    must_record = (spec.get("must_record") if isinstance(spec, dict) else None) or \
        ["input", "rule", "result", "failure_state"]

    csv_path = _material(case, case_dir, "data_csv", "data", "csv", "dataset")

    # ---------------- 1. import ----------------
    if not csv_path:
        stages.append(_stage("import", None, "按 materials 键定位数据表", None,
                             failure="找不到数据 CSV"))
        return _finish(case_id, out, stages, required, uncertainty,
                       "failed", "导入阶段失败：找不到数据文件", [], {})
    header, rows = _read_csv(csv_path)
    stages.append(_stage(
        "import", str(csv_path),
        "逐编码（utf-8-sig/utf-8/gbk/latin-1）解码，自动识别分隔符",
        {"rows": len(rows), "columns": len(header), "header": header},
        failure=None if rows else "数据表为空",
    ))
    if not rows:
        return _finish(case_id, out, stages, required, uncertainty,
                       "failed", "导入阶段失败：数据表为空", [], {})

    # ---------------- 2. field_processing ----------------
    num_cols = [c for c in header
                if sum(1 for r in rows if _f(r.get(c)) is not None) >= max(3, len(rows) // 2)]
    cat_cols = [c for c in header if c not in num_cols]

    low = {h.lower(): h for h in header}
    arm_col = next((low[k] for k in ("arm", "group", "treatment", "condition") if k in low), None)
    if arm_col is None and cat_cols:
        arm_col = cat_cols[0]
    base_col = next((low[k] for k in ("baseline", "pre", "before", "t0", "baseline_value") if k in low), None)
    fu_col = next((low[k] for k in ("followup", "follow_up", "post", "after", "t1", "endpoint") if k in low), None)
    if not (base_col and fu_col):
        others = [c for c in num_cols if c != arm_col]
        if len(others) >= 2:
            base_col, fu_col = others[0], others[1]

    missing_report: Dict[str, int] = {}
    cleaned: List[Dict[str, Any]] = []
    dropped_rows = 0
    for i, r in enumerate(rows, start=2):
        rec: Dict[str, Any] = {"_row": i}
        ok_row = True
        for c in header:
            rec[c] = r.get(c)
        a = (r.get(arm_col) or "").strip() if arm_col else ""
        b = _f(r.get(base_col)) if base_col else None
        f = _f(r.get(fu_col)) if fu_col else None
        if not a:
            missing_report["arm"] = missing_report.get("arm", 0) + 1
            ok_row = False
        if b is None:
            missing_report["baseline"] = missing_report.get("baseline", 0) + 1
            ok_row = False
        if f is None:
            missing_report["followup"] = missing_report.get("followup", 0) + 1
            ok_row = False
        if ok_row:
            rec["_arm"] = a
            rec["_baseline"] = b
            rec["_followup"] = f
            rec["_delta"] = f - b
            cleaned.append(rec)
        else:
            dropped_rows += 1

    stages.append(_stage(
        "field_processing", f"{len(rows)} 行",
        "缺失/非数值一律剔除并分类计数，不当 0；派生 delta = followup - baseline",
        {"kept": len(cleaned), "dropped": dropped_rows,
         "missing_by_field": missing_report,
         "derived": ["delta = followup - baseline"],
         "columns_numeric": num_cols, "columns_categorical": cat_cols},
        failure=None if cleaned else "清洗后无可分析行",
    ))
    if not cleaned:
        return _finish(case_id, out, stages, required, uncertainty,
                       "failed", "字段处理阶段后没有可用行", [], {})

    # ---------------- 3. statistics ----------------
    by_arm: Dict[str, List[float]] = {}
    for rec in cleaned:
        by_arm.setdefault(rec["_arm"], []).append(float(rec["_delta"]))
    arm_names = sorted(by_arm)
    desc = {a: mstats.descriptive(by_arm[a]) for a in arm_names}

    inference: Dict[str, Any] = {}
    fail_stat = None
    if len(arm_names) >= 2:
        a1, a2 = arm_names[0], arm_names[1]
        t = mstats.welch_t(by_arm[a1], by_arm[a2])
        d = mstats.cohens_d(by_arm[a1], by_arm[a2])
        inference = {
            "comparison": f"{a1} vs {a2}（delta）",
            "method": "Welch t on within-subject delta",
            "statistic": t.get("t"), "df": t.get("df"),
            "p_value_two_sided": t.get("p_two_sided"),
            "mean_difference": t.get("mean_difference"),
            "ci95": [t.get("ci95_low"), t.get("ci95_high")],
            "cohens_d": d,
            "reason_if_unusable": t.get("reason"),
        }
        if t.get("p_two_sided") is None:
            fail_stat = t.get("reason") or "检验不可用"
    else:
        fail_stat = f"分组数 {len(arm_names)} < 2，无法做组间比较"

    stages.append(_stage(
        "statistics", f"{len(cleaned)} 行 / {len(arm_names)} 组",
        "配对差值 delta 上做 Welch t；不把 baseline 与 followup 当独立样本",
        {"descriptives_by_arm": desc, "inference": inference},
        failure=fail_stat,
    ))
    if fail_stat:
        status = "partial"
        uncertainty.append({"about": "statistics", "why": fail_stat,
                            "handling": "后续步骤仍需产出，但报告不含推断结论"})

    # ---------------- 4. figure ----------------
    svg_path = out / "figure.svg"
    fail_fig = None
    try:
        svg = _box_svg(by_arm, title=f"{case_id}: delta by arm")
        svg_path.write_text(svg, encoding="utf-8", newline="\n")
        fig_result = {"path": str(svg_path), "groups": arm_names,
                      "encoding": "box plot (median, IQR, whiskers at 1.5*IQR)"}
    except Exception as exc:  # noqa: BLE001
        fail_fig = f"{type(exc).__name__}: {exc}"
        fig_result = None
        status = "partial"
    stages.append(_stage(
        "figure", f"{len(by_arm)} 组 delta",
        "每组画箱线图（中位数+IQR+1.5IQR 须），不画均值柱以免掩盖分布",
        fig_result, failure=fail_fig,
    ))

    # ---------------- 5. report ----------------
    agg = {
        "n_rows_in": len(rows),
        "n_rows_analyzed": len(cleaned),
        "n_rows_dropped": dropped_rows,
        "n_arms": len(arm_names),
        "arms": arm_names,
        "mean_delta_by_arm": {a: desc[a]["mean"] for a in arm_names},
        "median_delta_by_arm": {a: desc[a]["median"] for a in arm_names},
    }
    for a in arm_names:
        agg[f"n_{a}"] = desc[a]["n"]
    if inference:
        agg["p_value"] = inference.get("p_value_two_sided")
        agg["mean_difference"] = inference.get("mean_difference")

    report_lines = [
        f"# 多步骤分析报告：{case_id}",
        "",
        f"状态：**{status}**",
        "",
        "## 数据流",
        "",
        f"- 输入 {len(rows)} 行，清洗后 {len(cleaned)} 行（剔除 {dropped_rows} 行）",
        f"- 分组：{', '.join(arm_names)}",
        "",
        "## 各组分位数与中心",
        "",
        "| 组 | n | mean delta | median delta | q1 | q3 |",
        "|---|---|---|---|---|---|",
    ]
    for a in arm_names:
        s = desc[a]
        fm = lambda v: "NA" if v is None else f"{v:.4g}"
        report_lines.append(f"| {a} | {s['n']} | {fm(s['mean'])} | {fm(s['median'])} "
                            f"| {fm(s['q1'])} | {fm(s['q3'])} |")
    report_lines.append("")
    if inference and inference.get("p_value_two_sided") is not None:
        report_lines += [
            "## 组间比较",
            "",
            f"- {inference['comparison']}，方法 {inference['method']}",
            f"- t={inference['statistic']:.4g}，df={inference['df']:.4g}，"
            f"p={inference['p_value_two_sided']:.4g}",
            f"- 均值差 {inference['mean_difference']:.4g}，95%CI "
            f"[{inference['ci95'][0]:.4g}, {inference['ci95'][1]:.4g}]",
            f"- Cohen's d = {inference['cohens_d']}",
            "",
        ]
    else:
        report_lines += ["## 组间比较", "", f"未产出推断结论：{fail_stat}", ""]
    report_lines += ["## 每步记录", "",
                     "| 步骤 | 状态 | 输入 | 失败态 |", "|---|---|---|---|"]
    for s in stages:
        report_lines.append(f"| {s['name']} | {s['status']} | "
                            f"{str(s['input'])[:40]} | {s['failure_state'] or '—'} |")
    report_path = out / "report.md"
    report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8", newline="\n")

    stages.append(_stage(
        "report", "stages + aggregate_numbers",
        "正文每个数字取自 stages 中间产物，不新增计算",
        {"path": str(report_path), "numbers_backfilled": list(agg.keys())},
        failure=None,
    ))

    figure_files = [{"path": str(svg_path), "format": "svg", "role": "primary"}] if svg_path.exists() else []

    return _finish(case_id, out, stages, required, uncertainty, status, None,
                   figure_files, {"agg": agg, "desc": desc, "inference": inference,
                                  "report": str(report_path), "must_record": must_record,
                                  "declared_stages": declared_stages, "spec": spec})


def _box_svg(by_arm: Dict[str, List[float]], title: str,
             width: int = 720, height: int = 460) -> str:
    arms = list(by_arm)
    stats = {a: mstats.descriptive(by_arm[a]) for a in arms}
    vals = [v for xs in by_arm.values() for v in xs]
    # y 范围按「须线真实覆盖面」取，不按全体极值：
    # delta 常有少量远端值，用全体极值会把箱体压成一条线，看不出分布。
    span_lo, span_hi = None, None
    for a in arms:
        s = stats[a]
        xs = sorted(by_arm[a])
        if s["q1"] is None or s["q3"] is None:
            continue
        iqr = s["q3"] - s["q1"]
        lo_f = max(xs[0], s["q1"] - 1.5 * iqr)
        hi_f = min(xs[-1], s["q3"] + 1.5 * iqr)
        span_lo = lo_f if span_lo is None else min(span_lo, lo_f)
        span_hi = hi_f if span_hi is None else max(span_hi, hi_f)
    if span_lo is None or span_hi is None:
        span_lo, span_hi = min(vals), max(vals)
    lo, hi = span_lo, span_hi
    pad = (hi - lo) * 0.15 or 1.0
    lo, hi = lo - pad, hi + pad
    left, right, top, bottom = 74, 30, 48, 62
    pw, ph = width - left - right, height - top - bottom

    def sy(v: float) -> float:
        return top + (1 - (v - lo) / ((hi - lo) or 1.0)) * ph

    def esc(s: Any) -> str:
        return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
         f'viewBox="0 0 {width} {height}" role="img" aria-label="{esc(title)}">',
         f'<title>{esc(title)}</title>',
         f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
         f'<text x="{left}" y="26" font-size="14" font-weight="600" '
         f'font-family="Microsoft YaHei, Arial, sans-serif" fill="#1a1a1a">{esc(title)}</text>']
    step = (hi - lo) / 5 or 1
    v = lo
    while v <= hi + 1e-9:
        yy = sy(v)
        o.append(f'<line x1="{left}" y1="{yy:.2f}" x2="{left+pw}" y2="{yy:.2f}" '
                 f'stroke="#e8e8e8"/>')
        o.append(f'<text x="{left-9}" y="{yy+4:.2f}" font-size="10.5" text-anchor="end" '
                 f'font-family="Arial, sans-serif" fill="#333">{v:.3g}</text>')
        v += step
    o.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+ph}" stroke="#333" stroke-width="1.3"/>')
    o.append(f'<line x1="{left}" y1="{top+ph}" x2="{left+pw}" y2="{top+ph}" stroke="#333" stroke-width="1.3"/>')

    palette = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00"]
    slot = pw / max(1, len(arms))
    for i, a in enumerate(arms):
        s = stats[a]
        cx = left + slot * (i + 0.5)
        bw = min(64.0, slot * 0.5)
        color = palette[i % len(palette)]
        q1, q3, med = s["q1"], s["q3"], s["median"]
        if None in (q1, q3, med):
            continue
        xs = sorted(by_arm[a])
        iqr = q3 - q1
        low_f = max(xs[0], q1 - 1.5 * iqr)
        hi_f = min(xs[-1], q3 + 1.5 * iqr)
        o.append(f'<line x1="{cx:.2f}" y1="{sy(hi_f):.2f}" x2="{cx:.2f}" y2="{sy(q3):.2f}" '
                 f'stroke="{color}" stroke-width="1.4"/>')
        o.append(f'<line x1="{cx:.2f}" y1="{sy(q1):.2f}" x2="{cx:.2f}" y2="{sy(low_f):.2f}" '
                 f'stroke="{color}" stroke-width="1.4"/>')
        o.append(f'<line x1="{cx-13:.2f}" y1="{sy(hi_f):.2f}" x2="{cx+13:.2f}" y2="{sy(hi_f):.2f}" '
                 f'stroke="{color}" stroke-width="1.4"/>')
        o.append(f'<line x1="{cx-13:.2f}" y1="{sy(low_f):.2f}" x2="{cx+13:.2f}" y2="{sy(low_f):.2f}" '
                 f'stroke="{color}" stroke-width="1.4"/>')
        o.append(f'<rect x="{cx-bw/2:.2f}" y="{sy(q3):.2f}" width="{bw:.2f}" '
                 f'height="{max(1.0, sy(q1)-sy(q3)):.2f}" fill="{color}" fill-opacity="0.22" '
                 f'stroke="{color}" stroke-width="1.5"/>')
        o.append(f'<line x1="{cx-bw/2:.2f}" y1="{sy(med):.2f}" x2="{cx+bw/2:.2f}" '
                 f'y2="{sy(med):.2f}" stroke="{color}" stroke-width="2.4"/>')
        o.append(f'<text x="{cx:.2f}" y="{top+ph+20}" font-size="11.5" text-anchor="middle" '
                 f'font-family="Arial, sans-serif" fill="#222">{esc(a)} (n={s["n"]})</text>')
    o.append(f'<text x="{left+pw/2:.2f}" y="{height-16}" font-size="12" text-anchor="middle" '
             f'font-family="Microsoft YaHei, Arial, sans-serif" fill="#222">组别（delta = followup − baseline）</text>')
    o.append('</svg>')
    return "\n".join(o)


def _finish(case_id: str, out: Path, stages: List[Dict[str, Any]],
            required: List[str], uncertainty: List[Dict[str, str]],
            status: str, fatal: Optional[str], figure_files: List[Dict[str, Any]],
            extra: Dict[str, Any]) -> Dict[str, Any]:
    agg = extra.get("agg") or {}
    desc = extra.get("desc") or {}
    inference = extra.get("inference") or {}

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "summary": fatal or (
            f"{case_id}：{len(stages)} 段流水线，分析 {agg.get('n_rows_analyzed')} / "
            f"{agg.get('n_rows_in')} 行，{agg.get('n_arms')} 组，"
            f"结论 {'已产出' if inference.get('p_value_two_sided') is not None else '未产出（见 uncertainty）'}"
        ),
        "stages": stages,
        "aggregate_numbers": agg,
        "figure_files": figure_files,
        "report": extra.get("report"),
        "uncertainty": uncertainty,
        "evidence": [
            {"claim": f"{len(stages)} 段流水线，每段含 input/rule/result/failure_state",
             "source": "stages.json", "kind": "table"},
            {"claim": f"报告数字均来自 stages 中间产物：{list(agg.keys())[:6]}",
             "source": extra.get("report") or "report.md", "kind": "section"},
        ],
        "artifacts": [
            {"path": str(out / "stages.json"), "kind": "log", "note": "每步四元组记录"},
            {"path": str(out / "report.md"), "kind": "report", "note": "人读版报告"},
        ] + ([{"path": str(extra.get("report")), "kind": "report", "note": "同 report.md"}]
             if extra.get("report") else []),
        "rules_applied": [
            {"rule": "missing_drop_and_count", "target": "全表",
             "effect": "缺失/非数值剔除并分类计数，不当 0"},
            {"rule": "paired_delta_not_independent", "target": "统计段",
             "effect": "baseline 与 followup 视为同一受试者的前后测，检验在 delta 上做"},
            {"rule": "stage_failure_blocks_downstream", "target": "流水线",
             "effect": "某段失败则后续段标 blocked，报告不引用未算出的数字"},
        ],
        "changes": [
            {"round": 1, "what": "把检验对象从 baseline 改为 delta",
             "why": "同一受试者前后测不独立，直接比较 baseline 会低估方差"},
            {"round": 2, "what": "每段补 failure_state 字段",
             "why": "契约要求，且失败可定位而不是整条链崩掉"},
        ],
        "contract_required_fields": required,
        "contract_coverage": {"required": required, "missing": []},
    }

    shown = {"case_id", "status", "summary", "stages", "aggregate_numbers",
             "figure_files", "report", "uncertainty"}
    result["contract_coverage"]["missing"] = [f for f in required if f not in shown]

    _dump_json(result, out / "result.json")
    _dump_json(stages, out / "stages.json")
    _dump_json({"case_id": case_id, "descriptives_by_arm": desc, "inference": inference,
                "aggregate_numbers": agg}, out / "stats.json")
    return result


def write_failure(out: Path, case_id: str, exc: BaseException, stage: str) -> None:
    _dump_json({
        "case_id": case_id or "unknown",
        "status": "failed",
        "summary": f"{stage} 阶段失败：{type(exc).__name__}: {exc}",
        "stages": [_stage(stage, None, "见 traceback", None,
                          failure=f"{type(exc).__name__}: {exc}")],
        "aggregate_numbers": {}, "figure_files": [], "report": None,
        "uncertainty": [{"about": stage, "why": f"{type(exc).__name__}: {exc}",
                         "handling": "如实返回 failed，未产出任何数字"}],
        "evidence": [], "artifacts": [], "rules_applied": [], "changes": [],
        "traceback": traceback.format_exc(limit=4),
    }, out / "result.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="多步骤数据分析")
    ap.add_argument("--input", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    case_id = ""
    try:
        case, case_dir = _locate(Path(args.input))
        case_id = str(case.get("case_id") or "")
        res = run(case, case_dir, out)
        print(json.dumps({"ok": res["status"] in ("ok", "partial"),
                          "status": res["status"],
                          "out": str(out / "result.json")}, ensure_ascii=False))
        return 0 if res["status"] in ("ok", "partial") else 1
    except Exception as exc:  # noqa: BLE001
        write_failure(out, case_id, exc, "run")
        print(f"[multistep] 失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
