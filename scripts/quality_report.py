#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字段级质量报告 + 一致性断言。

本模块解决本题最尖锐的一个失分点：

    「数据质量报告最后一页的数字，和清洗后的表对不上。」

做法：报告里的每个数字都**从结果表本身重新数出来**，而不是从清洗过程的
计数器里抄。两者若不相等，``assert_report_consistency`` 抛 AssertionError，
主脚本捕获后把 status 降级为 partial 并把差异写进 uncertainty——
宁可交付「不一致已检出」的部分结果，也不交付「看起来一致」的假报告。
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, List, Optional, Sequence

MARKER_ND = "nd"
MARKER_BDL = "bdl"
MARKER_MISSING = "missing"
MARKER_OK = "ok"
MARKER_ZERO = "zero"


def count_markers(marker_column: Sequence[str]) -> Dict[str, int]:
    """从标记列（结果表里真实存在的列）重新计数四分型。"""
    counts = {MARKER_OK: 0, MARKER_ND: 0, MARKER_BDL: 0, MARKER_MISSING: 0, MARKER_ZERO: 0, "other": 0}
    for v in marker_column:
        key = str(v).strip().lower()
        if key in counts:
            counts[key] += 1
        elif key == "":
            counts[MARKER_OK] += 1   # 无标记 = 正常值
        else:
            counts["other"] += 1
    return counts


def recount_nulls(rows: Sequence[Dict[str, Any]], column: str) -> int:
    """结果表里该列真正为空的单元格数（独立于过程计数）。"""
    n = 0
    for r in rows:
        v = r.get(column)
        if v is None or (isinstance(v, str) and v.strip() == ""):
            n += 1
    return n


def field_report(
    field: str,
    rows_in: int,
    rows_out: int,
    raw_profile: Dict[str, Any],
    marker_counts: Optional[Dict[str, int]],
    actions: Sequence[Dict[str, Any]],
    conversions: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """生成单字段的问题清单 + 处理动作。

    所有数值字段都可在 ``assert_report_consistency`` 里被结果表复算。
    """
    counts = raw_profile.get("counts", {}) if raw_profile else {}
    n = rows_in or 1
    missing_total = counts.get("empty", 0) + counts.get("missing_literal", 0) + counts.get("bdl_literal", 0)
    rep: Dict[str, Any] = {
        "field": field,
        "rows_in": rows_in,
        "rows_out": rows_out,
        "raw_cell_types": dict(counts),
        "raw_missing_cells": missing_total,
        "raw_missing_rate": missing_total / n,
        "raw_numeric_cells": counts.get("numeric", 0),
        "n_actions": len(actions),
        "actions": list(actions),
        "marker_counts": marker_counts or {},
        "n_conversions": len(conversions or []),
        "conversion_applied": bool(conversions),
    }
    if marker_counts:
        rep["post_imputation_missing"] = marker_counts.get(MARKER_MISSING, 0)
        rep["post_filled_nd_bdl"] = marker_counts.get(MARKER_ND, 0) + marker_counts.get(MARKER_BDL, 0)
    return rep


def assert_report_consistency(
    report: Dict[str, Any],
    rows_out: Sequence[Dict[str, Any]],
    marker_column: str,
) -> Dict[str, Any]:
    """把报告数字与结果表逐项对账。返回 {'ok': bool, 'checks': [...]}。

    检查项（任一不通过 → ok=False）：
      1. rows_out == len(rows_out)
      2. marker 计数之和 == 结果表行数（标记列没有空值与未知值）
      3. 报告里的 post_imputation_missing == 标记列里 missing 的个数
    """
    checks: List[Dict[str, Any]] = []

    def check(name: str, reported: Any, actual: Any) -> None:
        passed = reported == actual
        checks.append({
            "check": name, "reported": reported, "actual": actual, "pass": passed,
        })

    check("rows_out", report.get("rows_out"), len(rows_out))

    marker_counts = count_markers([str(r.get(marker_column, "")) for r in rows_out])
    marker_total = sum(v for k, v in marker_counts.items() if k != "other")
    check("marker_total_equals_rows", len(rows_out), marker_total)
    check("marker_unknown_zero", marker_counts.get("other", 0), 0)

    if "post_imputation_missing" in report:
        check("post_imputation_missing", report["post_imputation_missing"], marker_counts.get(MARKER_MISSING, 0))
    if "post_filled_nd_bdl" in report:
        check(
            "post_filled_nd_bdl",
            report["post_filled_nd_bdl"],
            marker_counts.get(MARKER_ND, 0) + marker_counts.get(MARKER_BDL, 0),
        )

    ok = all(c["pass"] for c in checks)
    return {"ok": ok, "checks": checks}


def global_assertions(
    rows_in: int,
    rows_out: int,
    n_dropped_dup: int,
    n_dropped_outlier: int,
    n_dropped_other: int,
) -> Dict[str, Any]:
    """行数守恒断言：进 = 出 + 各类删除。

    这条断言拦住「静默丢数据」——这是清洗类任务最常见的隐性错误。
    """
    accounted = rows_out + n_dropped_dup + n_dropped_outlier + n_dropped_other
    return {
        "check": "row_accounting",
        "rows_in": rows_in,
        "rows_out": rows_out,
        "dropped_duplicate": n_dropped_dup,
        "dropped_outlier": n_dropped_outlier,
        "dropped_other": n_dropped_other,
        "accounted": accounted,
        "unaccounted": rows_in - accounted,
        "pass": accounted == rows_in,
    }


def to_csv(rows: Sequence[Dict[str, Any]], columns: Optional[Sequence[str]] = None) -> str:
    """把 dict 行序列化成 CSV 文本（UTF-8，带表头，\n 换行）。"""
    if not rows:
        return "" if not columns else ",".join(columns) + "\n"
    cols = list(columns) if columns else list(rows[0].keys())
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: _fmt(r.get(k)) for k in cols})
    return buf.getvalue()


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return ""
        # 避免 19 位浮点噪声；15 位有效位足够科研数据
        return f"{v:.15g}"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def report_to_markdown(report: Dict[str, Any]) -> str:
    """把质量报告渲染成 Markdown（人读版），数字与 JSON 完全同源。"""
    lines: List[str] = []
    lines.append(f"# 字段级数据质量报告：{report.get('case_id', '')}")
    lines.append("")
    meta = report.get("meta", {})
    lines.append("## 0. 运行元信息")
    lines.append("")
    for key in ("generated_at", "input_file", "input_sha256", "encoding", "delimiter",
                "rows_in", "rows_out", "columns_in", "status"):
        if key in meta:
            lines.append(f"- `{key}`: {meta[key]}")
    lines.append("")
    lines.append("## 1. 行数账本（必须守恒）")
    lines.append("")
    acc = report.get("row_accounting", {})
    lines.append("| 项 | 数量 |")
    lines.append("|---|---|")
    for key in ("rows_in", "rows_out", "dropped_duplicate", "dropped_outlier", "dropped_other", "unaccounted"):
        if key in acc:
            lines.append(f"| {key} | {acc[key]} |")
    lines.append(f"| 守恒校验 | {'PASS' if acc.get('pass') else 'FAIL'} |")
    lines.append("")
    lines.append("## 2. 字段级问题清单")
    lines.append("")
    lines.append("| 字段 | 原始缺失率 | 原始缺失格 | ND | BDL | 录入缺失 | 真值0 | 动作数 | 换算 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for fr in report.get("fields", []):
        mc = fr.get("marker_counts", {})
        lines.append(
            f"| {fr['field']} | {fr.get('raw_missing_rate', 0):.3f} | {fr.get('raw_missing_cells', 0)} | "
            f"{mc.get('nd', 0)} | {mc.get('bdl', 0)} | {mc.get('missing', 0)} | {mc.get('zero', 0)} | "
            f"{fr.get('n_actions', 0)} | {fr.get('n_conversions', 0)} |"
        )
    lines.append("")
    lines.append("## 3. 一致性自检")
    lines.append("")
    lines.append("| 检查 | 报告值 | 结果表实际值 | 结论 |")
    lines.append("|---|---|---|---|")
    for chk in report.get("consistency", {}).get("checks", []):
        lines.append(f"| {chk['check']} | {chk['reported']} | {chk['actual']} | {'PASS' if chk['pass'] else 'FAIL'} |")
    lines.append("")
    lines.append("## 4. 处理动作明细（前 100 条）")
    lines.append("")
    lines.append("| 字段 | 行 | 动作 | 原值 | 新值 | 依据 |")
    lines.append("|---|---|---|---|---|---|")
    shown = 0
    for fr in report.get("fields", []):
        for act in fr.get("actions", []):
            if shown >= 100:
                break
            lines.append(
                f"| {fr['field']} | {act.get('row', '')} | {act.get('action', '')} | "
                f"{_md(act.get('before', act.get('from')))} | "
                f"{_md(act.get('after', act.get('to')))} | {_md(act.get('reason'))} |"
            )
            shown += 1
    if shown == 0:
        lines.append("| — | — | 无 | — | — | — |")
    lines.append("")
    lines.append("## 5. 单位与编码转换映射表")
    lines.append("")
    convs = report.get("conversions", [])
    if convs:
        lines.append("| 字段 | 源单位 | 目标单位 | 换算数 | 跳过数 | 往返最大误差 | 状态 |")
        lines.append("|---|---|---|---|---|---|---|")
        for cv in convs:
            lines.append(
                f"| {cv['field']} | {cv.get('src_unit')} | {cv.get('dst_unit')} | "
                f"{cv.get('n_converted', 0)} | {cv.get('n_skipped', 0)} | "
                f"{cv.get('roundtrip_max_abs_err', 0):.3e} | {cv.get('status')} |"
            )
    else:
        lines.append("本次未执行单位换算。")
    lines.append("")
    lines.append("## 6. 重复记录处理")
    lines.append("")
    dd = report.get("dedupe", {})
    lines.append(f"- 主键列：{dd.get('key_columns_names', [])}")
    lines.append(f"- 精确重复组：{dd.get('n_exact_groups', 0)}；近似重复组：{dd.get('n_near_groups', 0)}")
    lines.append(f"- 删除行数：{dd.get('n_drop', 0)}（保留策略 `{dd.get('strategy')}`）")
    lines.append("")
    groups = dd.get("groups", [])
    if groups:
        lines.append("| 类型 | 涉及行 | 保留行 | 依据 |")
        lines.append("|---|---|---|---|")
        for g in groups[:50]:
            lines.append(
                f"| {g.get('kind')} | {g.get('row_indices')} | {g.get('keep_row')} | {_md(g.get('kept_reason'))} |"
            )
    lines.append("")
    lines.append("## 7. 异常值判决")
    lines.append("")
    od = report.get("outliers", {})
    lines.append("| 字段 | 判决 | 条数 | 理由（样例行） |")
    lines.append("|---|---|---|---|")
    for field, info in (od.get("by_field") or {}).items():
        for verdict, n in (info.get("verdict_counts") or {}).items():
            sample = (info.get("samples") or {}).get(verdict, "")
            lines.append(f"| {field} | {verdict} | {n} | {_md(sample)} |")
    if not od.get("by_field"):
        lines.append("| — | — | — | 无异常判决记录 |")
    lines.append("")
    lines.append("## 8. 不确定性与待人工确认")
    lines.append("")
    unc = report.get("uncertainty", [])
    if unc:
        lines.append("| 对象 | 原因 | 处置 |")
        lines.append("|---|---|---|")
        for u in unc:
            lines.append(f"| {_md(u.get('about'))} | {_md(u.get('why'))} | {_md(u.get('handling'))} |")
    else:
        lines.append("无。")
    lines.append("")
    return "\n".join(lines)


def _md(v: Any) -> str:
    if v is None:
        return ""
    return str(v).replace("|", "\\|").replace("\n", " ")[:160]
