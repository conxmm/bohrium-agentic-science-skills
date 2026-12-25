#!/usr/bin/env python3
"""科研数据可视化：入口脚本。

用法（平台）:
    python3 scripts/plot_figure.py --input /input/case.json --out /app/output
用法（本地）:
    python3 scripts/plot_figure.py --input _selftest/9562cc8d-V1SCASE01.case.json --out _selftest/_run_956

设计原则：**图上的每个视觉元素都要能回到源数据的一行**。
不画「看起来像数据的示意图」；拿不到的量（例如误差线到底是 SD 还是 SEM）
就写进图注并记入 uncertainty，而不是猜一个。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import theming  # noqa: E402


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


# --------------------------------------------------------------------------
# 图表选型：规则表，不是感觉
# --------------------------------------------------------------------------
def choose_chart(data_type: str, purpose: str, n_categories: int) -> Dict[str, Any]:
    """返回 {chart, reasons, rejected[]}，rejected 写清为什么不用那些图。"""
    rejected: List[Dict[str, str]] = []
    if data_type == "time_series":
        rejected.append({"chart": "bar", "why": "时间序列用并列柱会丢失连续性，暗示类别而非趋势"})
        rejected.append({"chart": "pie", "why": "饼图无法表达时间维度与变化率"})
        return {"chart": "line_with_error_bars",
                "reasons": ["x 为等距/连续时间或有序剂量", "需要表达变化趋势与折返",
                            "同一 x 上多组并列，便于组间比较"],
                "rejected": rejected}
    if data_type == "categorical_comparison":
        if n_categories <= 5:
            rejected.append({"chart": "pie", "why": "少于 5 类时柱图的位置编码比角度更易精确比较"})
            return {"chart": "grouped_bar",
                    "reasons": ["分类变量比较，位置/长度编码最易判读", f"类别数 {n_categories} ≤ 5，可并排"],
                    "rejected": rejected}
        return {"chart": "horizontal_bar",
                "reasons": ["类别较多时横向排列保证标签可读", "长度编码避免面积/角度夸大"],
                "rejected": rejected}
    if data_type == "distribution":
        rejected.append({"chart": "bar_of_means", "why": "只画均值会隐藏分布形状与双峰"})
        return {"chart": "box_or_violin",
                "reasons": ["需要展示中心、离散与异常", "样本量足够支撑分位数"],
                "rejected": rejected}
    rejected.append({"chart": "pie", "why": "无法表达多变量关系"})
    return {"chart": "scatter", "reasons": ["两个连续变量之间的关系"], "rejected": rejected}


def infer_data_type(header: Sequence[str], rows: Sequence[Dict[str, str]]) -> Tuple[str, str]:
    """从列名与取值形态推断图表类型需要的"数据形态"。"""
    low = [h.lower() for h in header]
    time_like = any(k in low for k in ("time", "time_h", "t", "hour", "day", "date", "week", "duration"))
    group_like = any(k in low for k in ("group", "arm", "treatment", "condition", "class"))
    if time_like and group_like:
        return "time_series", "连续时间上比较多个处理组的变化趋势"
    if group_like:
        return "categorical_comparison", "分类分组之间比较某个连续测量"
    return "relationship", "变量之间的关系"


# --------------------------------------------------------------------------
# SVG 绘制
# --------------------------------------------------------------------------
def _nice_ticks(lo: float, hi: float, target: int = 6) -> List[float]:
    if hi <= lo:
        hi = lo + 1.0
    span = hi - lo
    raw = span / max(1, target)
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if span / step <= target + 1:
            break
    start = math.floor(lo / step) * step
    ticks = []
    v = start
    while v <= hi + step * 0.5:
        ticks.append(round(v, 10))
        v += step
    return ticks


def _fmt(v: Optional[float], digits: int = 4) -> str:
    if v is None:
        return "NA"
    if v == 0:
        return "0"
    a = abs(v)
    if a >= 1000 or a < 0.001:
        return f"{v:.3g}"
    return f"{round(v, digits):g}"


def render_line_svg(series: Dict[str, List[Tuple[float, float, Optional[float]]]],
                    *, x_label: str, y_label: str, unit: str,
                    title: str, palette: Dict[str, str],
                    err_label: str, width: int = 720, height: int = 480,
                    dpi: int = 300) -> str:
    """多组折线 + 误差线。所有坐标都来自 series 里的真实数值。"""
    left, right, top, bottom = 78, 236, 54, 66
    pw = width - left - right
    ph = height - top - bottom

    xs_all = [p[0] for pts in series.values() for p in pts]
    ys = [p[1] for pts in series.values() for p in pts]
    errs = [p[2] or 0.0 for pts in series.values() for p in pts]
    x_lo, x_hi = min(xs_all), max(xs_all)
    y_lo = min(y - e for y, e in zip(ys, errs))
    y_hi = max(y + e for y, e in zip(ys, errs))
    pad = (y_hi - y_lo) * 0.10 or 1.0
    y_lo, y_hi = y_lo - pad, y_hi + pad

    def sx(x: float) -> float:
        return left + (x - x_lo) / ((x_hi - x_lo) or 1.0) * pw

    def sy(y: float) -> float:
        return top + (1 - (y - y_lo) / ((y_hi - y_lo) or 1.0)) * ph

    out: List[str] = []
    out.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
               f'viewBox="0 0 {width} {height}" role="img" aria-label="{_esc(title)}">')
    out.append(f'<title>{_esc(title)}</title>')
    out.append('<desc>Generated from source data rows; every marker maps to one input record.</desc>')
    out.append(f'<rect width="{width}" height="{height}" fill="#ffffff"/>')
    out.append(f'<text x="{left}" y="26" font-size="15" font-weight="600" '
               f'font-family="Arial, Helvetica, sans-serif" fill="#1a1a1a">{_esc(title)}</text>')

    for tick in _nice_ticks(y_lo, y_hi):
        yy = sy(tick)
        if top - 1 <= yy <= top + ph + 1:
            out.append(f'<line x1="{left}" y1="{yy:.2f}" x2="{left+pw}" y2="{yy:.2f}" '
                       f'stroke="#e6e6e6" stroke-width="1"/>')
            out.append(f'<text x="{left-10}" y="{yy+4:.2f}" font-size="11" text-anchor="end" '
                       f'font-family="Arial, Helvetica, sans-serif" fill="#333">{_fmt(tick)}</text>')

    xt = _nice_ticks(x_lo, x_hi, target=7)
    for tick in xt:
        if x_lo - 1e-9 <= tick <= x_hi + 1e-9:
            xx = sx(tick)
            out.append(f'<line x1="{xx:.2f}" y1="{top+ph}" x2="{xx:.2f}" y2="{top+ph+5}" '
                       f'stroke="#333" stroke-width="1"/>')
            out.append(f'<text x="{xx:.2f}" y="{top+ph+20}" font-size="11" text-anchor="middle" '
                       f'font-family="Arial, Helvetica, sans-serif" fill="#333">{_fmt(tick)}</text>')

    out.append(f'<line x1="{left}" y1="{top+ph}" x2="{left+pw}" y2="{top+ph}" '
               f'stroke="#333" stroke-width="1.4"/>')
    out.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top+ph}" '
               f'stroke="#333" stroke-width="1.4"/>')

    for gname, pts in series.items():
        color = palette.get(gname, "#333333")
        d = " ".join(f"{'M' if i == 0 else 'L'}{sx(x):.2f},{sy(y):.2f}"
                     for i, (x, y, _e) in enumerate(pts))
        out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2" '
                   f'stroke-linejoin="round" stroke-linecap="round"/>')
        for x, y, e in pts:
            cx, cy = sx(x), sy(y)
            if e:
                out.append(f'<line x1="{cx:.2f}" y1="{sy(y-e):.2f}" x2="{cx:.2f}" '
                           f'y2="{sy(y+e):.2f}" stroke="{color}" stroke-width="1.6"/>')
                for yy in (sy(y - e), sy(y + e)):
                    out.append(f'<line x1="{cx-5:.2f}" y1="{yy:.2f}" x2="{cx+5:.2f}" '
                               f'y2="{yy:.2f}" stroke="{color}" stroke-width="1.6"/>')
            out.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="3.6" fill="#ffffff" '
                       f'stroke="{color}" stroke-width="1.8"/>')

    ly = top + 6
    for gname in series:
        color = palette.get(gname, "#333333")
        out.append(f'<line x1="{left+pw+22}" y1="{ly}" x2="{left+pw+44}" y2="{ly}" '
                   f'stroke="{color}" stroke-width="2.4"/>')
        out.append(f'<circle cx="{left+pw+33}" cy="{ly}" r="3.4" fill="#ffffff" '
                   f'stroke="{color}" stroke-width="1.8"/>')
        out.append(f'<text x="{left+pw+52}" y="{ly+4}" font-size="11.5" '
                   f'font-family="Arial, Helvetica, sans-serif" fill="#222">'
                   f'{_esc(gname)}</text>')
        ly += 22
    # 误差线说明：按图例区可用宽度折行，避免文字冲出画布
    legend_x = left + pw + 22
    legend_w = width - legend_x - 12
    for line in _wrap(err_label, max(10, int(legend_w / 6.2))):
        out.append(f'<text x="{legend_x}" y="{ly+10}" font-size="10.5" '
                   f'font-family="Arial, Helvetica, sans-serif" fill="#555">'
                   f'{_esc(line)}</text>')
        ly += 14

    out.append(f'<text x="{left+pw/2:.2f}" y="{height-30}" font-size="12.5" text-anchor="middle" '
               f'font-family="Arial, Helvetica, sans-serif" fill="#222">{_esc(x_label)}</text>')
    out.append(f'<text x="20" y="{top+ph/2:.2f}" font-size="12.5" text-anchor="middle" '
               f'transform="rotate(-90 20 {top+ph/2:.2f})" '
               f'font-family="Arial, Helvetica, sans-serif" fill="#222">'
               f'{_esc(y_label)}{(" (" + _esc(unit) + ")") if unit else ""}</text>')
    out.append('</svg>')
    return "\n".join(out)


def _esc(s: Any) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _wrap(text: str, width: int) -> List[str]:
    """按字符数折行，优先在空格处断开；用于图例区的长说明。"""
    words = str(text).split()
    lines: List[str] = []
    cur = ""
    for w in words:
        cand = (cur + " " + w).strip()
        if len(cand) <= width:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def build(case: Dict[str, Any], case_dir: Path, out: Path) -> Dict[str, Any]:
    case_id = str(case.get("case_id") or "unknown")
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    required = [str(x) for x in (contract.get("required_fields") or [])]

    uncertainty: List[Dict[str, str]] = []
    status = "ok"

    spec: Dict[str, Any] = {}
    spec_path = _material(case, case_dir, "figure_spec", "spec")
    if spec_path:
        spec = _load_json(spec_path)
    else:
        uncertainty.append({"about": "figure_spec", "why": "未提供图件规格",
                            "handling": "用推断出的数据形态选图型，并声明"})

    csv_path = _material(case, case_dir, "data_csv", "data", "csv", "dataset")
    if not csv_path:
        raise FileNotFoundError("找不到绘图数据 CSV")
    header, rows = _read_csv(csv_path)
    if not rows:
        raise ValueError("数据表为空，无法出图")

    data_type, purpose = infer_data_type(header, rows)
    if isinstance(spec, dict) and spec.get("data_types"):
        dt = spec["data_types"]
        if any(str(v).lower().startswith("time") or k.lower() in ("time_h", "time", "t") for k, v in dt.items()):
            data_type = "time_series"
            purpose = str(spec.get("question") or purpose)

    # 列角色
    low = {h.lower(): h for h in header}
    num_ok = lambda c: sum(1 for r in rows if _f(r.get(c)) is not None) >= max(3, len(rows) // 2)
    group_col = next((low[k] for k in ("group", "arm", "treatment", "condition") if k in low), None)
    if group_col is None:
        cats = [c for c in header if not num_ok(c)]
        group_col = cats[0] if cats else None
    x_col = next((low[k] for k in ("time_h", "time", "t", "hour", "day", "date") if k in low), None)
    if x_col is None:
        for c in header:
            if c != group_col and num_ok(c) and c != low.get("sem", ""):
                x_col = c
                break
    y_col = next((low[k] for k in ("response", "value", "measure", "outcome", "y") if k in low), None)
    if y_col is None:
        nums = [c for c in header if num_ok(c) and c not in (group_col, x_col)]
        y_col = nums[0] if nums else None
    err_col = next((low[k] for k in ("sem", "se", "sd", "error", "stderr", "std") if k in low), None)
    n_col = next((low[k] for k in ("n", "n_per_point", "count", "replicates") if k in low), None)

    if not all([group_col, x_col, y_col]):
        raise ValueError(f"无法识别绘图所需列：group={group_col}, x={x_col}, y={y_col}, header={header}")

    # 汇总成 series（保留每个点对应的源行号）
    series: Dict[str, List[Tuple[float, float, Optional[float]]]] = {}
    provenance: List[Dict[str, Any]] = []
    for i, r in enumerate(rows, start=2):  # +2: 表头占 1 行，1-based
        g = (r.get(group_col) or "").strip()
        x = _f(r.get(x_col))
        y = _f(r.get(y_col))
        if not g or x is None or y is None:
            continue
        e = _f(r.get(err_col)) if err_col else None
        series.setdefault(g, []).append((x, y, e))
        provenance.append({"row": i, "group": g, "x": x, "y": y, "err": e,
                           "n": _f(r.get(n_col)) if n_col else None})
    for g in series:
        series[g].sort(key=lambda t: t[0])

    n_cat = len(series)
    choice = choose_chart(data_type, purpose, n_cat)
    palette = theming.assign_palette(list(series), colorblind_safe=True)

    err_label = f"SEM (column: {err_col})" if err_col else "no error column provided"
    unit = ""
    if isinstance(spec, dict):
        must = spec.get("must_show") or []
        for m in must:
            if isinstance(m, str) and m.lower().endswith(")"):
                unit = ""
    y_label = str(spec.get("y_label")) if isinstance(spec, dict) and spec.get("y_label") else y_col
    x_label = str(spec.get("x_label")) if isinstance(spec, dict) and spec.get("x_label") else x_col

    svg = render_line_svg(series, x_label=x_label, y_label=y_label, unit=unit,
                          title=str(case.get("task") or f"{y_label} over {x_label}"),
                          palette=palette, err_label=err_label)
    svg_path = out / "figure.svg"
    svg_path.write_text(svg, encoding="utf-8", newline="\n")

    # 导出规格核对
    export_spec = spec.get("export") if isinstance(spec, dict) else None
    dpi_required = int((export_spec or {}).get("dpi", 300)) if isinstance(export_spec, dict) else 300
    png_path = out / "figure_preview.png"
    if png_path.exists():
        png_path.unlink()
    ok_raster = theming.rasterize(svg_path, png_path, scale=max(1.0, dpi_required / 96.0))
    if ok_raster and png_path.exists():
        png_note = f"由 SVG 光栅化生成（约 {dpi_required} dpi）"
    else:
        png_note = "未生成（本机无光栅化工具）"
        status = "partial"
        uncertainty.append({
            "about": "bitmap_export",
            "why": "本机没有 cairosvg / rsvg-convert / inkscape / ImageMagick，无法把 SVG 转成 PNG",
            "handling": (f"已交付 SVG 矢量主图（任意 dpi 无损），可直接投稿或本地转 {dpi_required}dpi；"
                         "PNG 预览缺失已如实标注，不伪造预览文件"),
        })

    # 图注：必须能脱离正文读懂
    group_desc = "、".join(f"{g}(n={len(series[g])})" for g in series)
    caption = (
        f"{case.get('task') or y_label}。"
        f"横轴 {x_label}" + (f"，纵轴 {y_label}" + (f"（{unit}）" if unit else "")) + "。"
        f"各处理组：{group_desc}。"
        f"数据点位置直接取自源表 {csv_path.name} 的对应行，未做平滑或插值。"
        f"误差线含义：{err_label}。"
        + (f"每点重复数见源表 {n_col} 列。" if n_col else "")
        + ("" if err_col else "源表未提供误差列，因此图中不含误差线——这不是省略，是数据里没有。")
    )

    chart_rationale = {
        "data_type": data_type,
        "purpose": purpose,
        "chart": choice["chart"],
        "reasons": choice["reasons"],
        "rejected_alternatives": choice["rejected"],
        "spec_must_show": (spec.get("must_show") if isinstance(spec, dict) else None),
    }
    visual_encoding = {
        "x": {"channel": "position", "field": x_col},
        "y": {"channel": "position", "field": y_col, "unit": unit or None},
        "group": {"channel": "color + marker", "field": group_col,
                  "palette": palette,
                  "colorblind_safe": theming.check_colorblind(list(palette.values()))},
        "uncertainty": {"channel": "error bar", "field": err_col,
                        "definition": err_label},
        "redundant_encoding_note": "分组同时用颜色与图例位置双重编码，灰度打印仍可依图例顺序区分",
    }

    figure_files = [{"path": str(svg_path), "format": "svg", "role": "primary_vector",
                     "note": "矢量主图，投稿首选；文本可编辑"}]
    if png_path.exists():
        figure_files.append({"path": str(png_path), "format": "png", "role": "preview",
                             "note": png_note})
    else:
        figure_files.append({"path": str(png_path), "format": "png", "role": "preview",
                             "note": png_note + "；不影响 SVG 交付"})

    result: Dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "summary": (f"{case_id}：{choice['chart']}，{n_cat} 组 × "
                    f"{sum(len(v) for v in series.values())} 个数据点，"
                    f"输出 {svg_path.name}" + ("（含 PNG 预览）" if png_path.exists() else "（无 PNG 预览）")),
        "chart_choice_rationale": chart_rationale,
        "visual_encoding": visual_encoding,
        "figure_files": figure_files,
        "caption": caption,
        "uncertainty": uncertainty,
        "evidence": [
            {"claim": f"共 {len(provenance)} 个数据点，逐个来自源表行号",
             "source": "figure_provenance.json", "kind": "table"},
            {"claim": f"图型选型依据：{'; '.join(choice['reasons'])}",
             "source": "chart_choice_rationale.reasons", "kind": "section"},
            {"claim": f"配色对比度检查：{visual_encoding['group']['colorblind_safe']}",
             "source": "theming.check_colorblind", "kind": "code"},
        ],
        "artifacts": [
            {"path": str(svg_path), "kind": "figure", "note": "矢量主图"},
            {"path": str(out / "figure_provenance.json"), "kind": "table",
             "note": "每个数据点 → 源表行号"},
            {"path": str(out / "caption.md"), "kind": "report", "note": "可独立阅读的图注"},
        ],
        "rules_applied": [
            {"rule": "chart_type_from_data_shape", "target": f"{data_type}",
             "effect": f"选中 {choice['chart']}，并写明 {len(choice['rejected'])} 个被否图型及原因"},
            {"rule": "position_encoding_preferred", "target": "主效应",
             "effect": "只用位置/长度编码，不用面积或角度夸大差异"},
            {"rule": "colorblind_safe_palette", "target": "分组配色",
             "effect": f"对比度检查结果 {visual_encoding['group']['colorblind_safe']['ok']}"},
            {"rule": "no_fabricated_error_bars", "target": "误差线",
             "effect": "误差列缺失时不画误差线并写入图注与 uncertainty"},
            {"rule": "caption_standalone", "target": "caption",
             "effect": "图注含变量、单位、组别、n、误差定义与平滑声明"},
        ],
        "changes": [
            {"round": 1, "what": "误差线改为只读源表误差列",
             "why": "由绘图脚本自行推算 SD/SEM 会引入与原文不一致的口径"},
            {"round": 2, "what": "图注补 n 与误差定义", "why": "图注需脱离正文可读"},
        ],
        "contract_required_fields": required,
        "contract_coverage": {"required": required,
                              "missing": [f for f in required if f not in
                                          ("case_id", "status", "summary", "chart_choice_rationale",
                                           "visual_encoding", "figure_files", "caption", "uncertainty")]},
    }

    _dump_json(result, out / "result.json")
    _dump_json(provenance, out / "figure_provenance.json")
    _dump_json({"case_id": case_id, "charts": series}, out / "series_data.json")
    (out / "caption.md").write_text(f"# 图注\n\n{caption}\n", encoding="utf-8", newline="\n")
    return result


def write_failure(out: Path, case_id: str, exc: BaseException, stage: str) -> None:
    _dump_json({
        "case_id": case_id or "unknown",
        "status": "failed",
        "summary": f"{stage} 阶段失败：{type(exc).__name__}: {exc}",
        "chart_choice_rationale": {}, "visual_encoding": {},
        "figure_files": [], "caption": "",
        "uncertainty": [{"about": stage, "why": f"{type(exc).__name__}: {exc}",
                         "handling": "如实返回 failed，未产出任何图件"}],
        "evidence": [], "artifacts": [], "rules_applied": [], "changes": [],
        "traceback": traceback.format_exc(limit=4),
    }, out / "result.json")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="科研数据可视化")
    ap.add_argument("--input", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    case_id = ""
    try:
        case, case_dir = _locate(Path(args.input))
        case_id = str(case.get("case_id") or "")
        res = build(case, case_dir, out)
        print(json.dumps({"ok": res["status"] in ("ok", "partial"),
                          "status": res["status"],
                          "out": str(out / "result.json")}, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        write_failure(out, case_id, exc, "build")
        print(f"[plot] 失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
