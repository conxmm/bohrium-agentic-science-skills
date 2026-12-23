#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""unify_series —— 系列图素材与风格统一的入口脚本。

    python scripts/unify_series.py --input /input/case.json --out /app/output

可选：
    --style  <path>   覆盖 style config（默认 templates/style_config.json）
    --assets <path>   覆盖 asset mapping（默认 templates/assets_mapping.json）
    --icons  <path>   覆盖 icon library（默认 templates/icons/library.json）
    --figures fig1 fig3   增量渲染：只重渲指定 figure_id，未列出的复用已有产物
    --task   <path>   /input/task.md 文本，用于交叉核对语言/朝向要求
    --dry-run         只解析与审计，不写图

产出（均写 /app/output，绝不写进提交包）：
    result.json           平台结果元数据
    figures/<id>.svg      可编辑矢量图稿（主产物）
    figures/<id>.png      同源预览
    style_resolved.json   固化后的样式决议（含字体实际解析路径）
    asset_stage_map.json  素材—阶段对应关系（可复用）
    audit_report.json     风格一致性/保真度的可复算指标
    render_manifest.json  增量渲染清单（图 id → 文件 sha256）
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import font_probe            # noqa: E402
import png_preview           # noqa: E402
import run_guard             # noqa: E402
import series_audit          # noqa: E402
import svg_to_png            # noqa: E402
from figure_render import Measurer, Styler, render_figure, _infer_kind  # noqa: E402

PKG_ROOT = HERE.parent
DEFAULT_STYLE = PKG_ROOT / "templates" / "style_config.json"
DEFAULT_ASSETS = PKG_ROOT / "templates" / "assets_mapping.json"
DEFAULT_ICONS = PKG_ROOT / "templates" / "icons" / "library.json"


# --------------------------------------------------------------------------
def _load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _pick(case: dict, *keys):
    for k in keys:
        if k in case and case[k] is not None:
            return case[k]
    return None


def normalize_case(case: dict) -> dict:
    """把各种可能的 case 结构收敛成内部统一形状。

    平台 case.json 的字段名不固定（figures / items / panels / stages …），
    所以这里做**显式适配**：认得的结构直接映射，不认识的结构尽量搬进 stages，
    并在 notes 里记录"我按什么理解了这个字段"，绝不猜测科学内容。
    """
    notes: list[str] = []
    fig_list = _pick(case, "figures", "items", "panels", "slides", "plots")
    if fig_list is None:
        fig_list = []
        notes.append("case 中未找到 figures/items/panels 等图稿列表字段，已按空列表处理")
    if isinstance(fig_list, dict):
        fig_list = [dict(v, figure_id=v.get("figure_id") or k) for k, v in fig_list.items()]
        notes.append("figures 是 dict，已按键名转成列表")

    figures = []
    for i, raw in enumerate(fig_list):
        if not isinstance(raw, dict):
            notes.append(f"figures[{i}] 不是对象，已跳过")
            continue
        fig = dict(raw)
        fig.setdefault("figure_id", f"fig{i + 1}")
        if "stages" not in fig and "nodes" in fig:
            fig["stages"] = [{
                "stage_id": "s1",
                "label": fig.get("stage_label") or "",
                "orientation": fig.get("orientation") or "left_to_right",
                "nodes": fig["nodes"],
            }]
            notes.append(f"{fig['figure_id']}: nodes 提升为单 stage")
        elif "stages" not in fig and "panels" in fig:
            fig["stages"] = [{
                "stage_id": f"s{j + 1}",
                "label": p.get("label") or p.get("title") or "",
                "orientation": p.get("orientation") or "left_to_right",
                "nodes": p.get("nodes") or p.get("items") or [],
            } for j, p in enumerate(fig["panels"])]
            notes.append(f"{fig['figure_id']}: panels 映射为 stages")
        figs_stages = fig.get("stages") or []
        fixed = []
        for j, st in enumerate(figs_stages):
            if not isinstance(st, dict):
                notes.append(f"{fig['figure_id']}: stages[{j}] 非对象，已跳过")
                continue
            st = dict(st)
            st.setdefault("stage_id", f"s{j + 1}")
            st["nodes"] = [n for n in (st.get("nodes") or []) if isinstance(n, dict)]
            for k, nd in enumerate(st["nodes"]):
                nd.setdefault("node_id", f"{st['stage_id']}_n{k + 1}")
                nd.setdefault("label", nd.get("text") or nd.get("name") or nd["node_id"])
            fixed.append(st)
        fig["stages"] = fixed
        if "bars" in fig and isinstance(fig["bars"], list):
            fig["bars"] = [b for b in fig["bars"] if isinstance(b, dict)]
        fig.setdefault("kind", _infer_kind(fig))
        figures.append(fig)

    return {"figures": figures, "notes": notes,
            "contract": case.get("output_contract") or {},
            "case_id": case.get("case_id")}


def lane_labels_from(case: dict, task_text: str) -> dict:
    """阶段名的可读标签：优先 case.style_rules.lane_labels，其次 case 内声明。"""
    rules = case.get("style_rules") or {}
    out = {}
    for src in (rules.get("lane_labels"), case.get("lane_labels"),
                case.get("stage_labels")):
        if isinstance(src, dict):
            out.update({str(k): str(v) for k, v in src.items()})
    if not out and task_text:
        # 不自行编造阶段名：只记录"任务文本里没有映射"，由 audit 暴露
        pass
    return out


def node_expectation(fig: dict, case: dict) -> dict:
    """节点数守恒的期望值：显式声明优先，否则用输入自身的数量。

    期望的直方图按**图元角色**统计（node = 节点卡，bar = 数值条），这样和 SVG 里
    data-role 的统计口径一致，不会出现"输入按素材分组、输出按角色分组"的假 mismatch。
    """
    declared = None
    for src in (fig.get("preserve"), fig.get("node_count"),
                (case.get("style_rules") or {}).get("preserve")):
        if isinstance(src, dict) and src.get("node_count") is not None:
            declared = int(src["node_count"])
    n_nodes = sum(len(st.get("nodes") or []) for st in (fig.get("stages") or []))
    n_bars = len(fig.get("bars") or [])
    hist: dict[str, int] = {}
    if n_nodes:
        hist["node"] = n_nodes
    if n_bars:
        hist["bar"] = n_bars
    annotated = declared if declared is not None else n_nodes + n_bars
    return {"total": annotated, "role_histogram": hist, "declared_in_input": declared}


def expected_texts(fig: dict) -> list[dict]:
    """输入里声明的文本节点——用于文本保真核对（金标准来自输入，不是渲染结果）。"""
    out = []
    if fig.get("title"):
        out.append({"id": "title", "svg_text": fig["title"], "x": None, "y": None})
    for st in fig.get("stages") or []:
        for nd in st.get("nodes") or []:
            if nd.get("label"):
                out.append({"id": f"label:{nd['node_id']}", "svg_text": nd["label"],
                            "x": None, "y": None})
    for b in fig.get("bars") or []:
        if b.get("label"):
            out.append({"id": f"barlabel:{b.get('node_id')}", "svg_text": b["label"],
                        "x": None, "y": None})
    return out


def position_tolerant_fidelity(svg_text: str, expects: list[dict]) -> dict:
    """文本保真：只核对"文本内容是否原样出现且数量对得上"。

    位置容差由 §audit.text_position_tolerance_px 管；当输入未给坐标时（绝大多数
    测试 case），位置不做判定——**没声明的不判，不把"未声明"当"通过"**。
    """
    els = series_audit.extract_elements(svg_text)
    all_text = [e.get("text_all", "") for e in els["text"]]
    joined = "\n".join(all_text)
    missing = [e for e in expects if e["svg_text"] not in joined]
    # 坐标可比对时（输入真的给了 x/y）才做位移判定
    coord_cases = [e for e in expects if e.get("x") is not None]
    shifted = []
    if coord_cases:
        res = series_audit.textual_fidelity(coord_cases, els)
        shifted = res["position_shifted"]
    total = len(expects) or 1
    return {
        "metric": "textual_fidelity",
        "value": round((len(expects) - len(missing)) / total, 4),
        "expected": len(expects),
        "matched": len(expects) - len(missing),
        "missing": [m["id"] for m in missing],
        "position_checked": bool(coord_cases),
        "position_shifted": shifted,
        "note": ("输入未给坐标，位置未判定（不视为通过）" if not coord_cases
                 else "输入给了坐标，已按容差判定位移"),
    }


# --------------------------------------------------------------------------
def load_style(args) -> tuple[dict, str]:
    path = Path(args.style) if args.style else DEFAULT_STYLE
    cfg = _load(path)
    return cfg, str(path)


def load_assets(args) -> tuple[dict, str]:
    path = Path(args.assets) if args.assets else DEFAULT_ASSETS
    return _load(path), str(path)


def load_icons(args) -> tuple[dict, str]:
    path = Path(args.icons) if args.icons else DEFAULT_ICONS
    return _load(path), str(path)


def build_style_resolved(tokens: dict, fonts: dict, style_path: str,
                         tokens_sha: str) -> dict:
    """固化样式决议：把它写成独立文件，后续新增图稿直接读这份 + 原始 config。"""
    pal = (tokens.get("palette") or {}).get("roles") or {}
    return {
        "config_version": tokens.get("config_version"),
        "config_id": tokens.get("config_id"),
        "config_source": style_path,
        "config_sha256_16": tokens_sha,
        "resolved_palette": pal,
        "resolved_stroke_widths": tokens.get("stroke_widths") or {},
        "resolved_type_scale": {k: v for k, v in (tokens.get("type_scale") or {}).items()
                                if isinstance(v, (int, float))},
        "resolved_radii": tokens.get("radii") or {},
        "resolved_fonts": {
            role: {
                "family_label": f.get("family_label"),
                "css_family": f.get("css_family"),
                "resolved_path": f.get("path"),
                "resolved_index": f.get("index"),
                "selection_source": f.get("source"),
                "status": f.get("status"),
                "glyph_groups_ok": (f.get("coverage") or {}).get("ok_groups", []),
            } for role, f in (fonts.get("families") or {}).items()
        },
        "font_probe_path": fonts.get("path_taken"),
        "font_probe_ok": fonts.get("ok"),
        "object_styles": tokens.get("objects") or {},
        "icon_library_ref": (tokens.get("icons") or {}).get("library"),
        "reuse_policy": {
            "how_to_add_figure": (
                "在 case 里追加一个 figures[] 项，字段照抄同系列已有图"
                "（stages/connectors/bars + assets 引用），然后执行 "
                "`python scripts/unify_series.py --input case.json --out out "
                "--figures <新图id>`；渲染器会自动沿用本文件里的全部 tokens。"
            ),
            "forbidden": list((tokens.get("forbidden") or {}).keys()),
            "audit_guards": tokens.get("audit") or {},
        },
    }


def main_work(case: dict, in_path: Path, out_dir: Path, args) -> dict:
    out_dir = Path(out_dir)
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    uncertainty: list[dict] = []
    changes: list[dict] = []
    evidence: list[dict] = []
    artifacts: list[dict] = []

    tokens, style_path = load_style(args)
    tokens_sha = _sha256(json.dumps(tokens, sort_keys=True, ensure_ascii=False))
    assets, assets_path = load_assets(args)
    icons, icons_path = load_icons(args)

    contract = case.get("output_contract") or {}
    norm = normalize_case(case)
    figures = norm["figures"]
    task_text = ""
    if args.task and Path(args.task).exists():
        task_text = Path(args.task).read_text(encoding="utf-8", errors="replace")
    elif (in_path.parent / "task.md").exists():
        task_text = (in_path.parent / "task.md").read_text(encoding="utf-8", errors="replace")

    # ---- 字体探测 ----
    font_res = font_probe.probe(tokens)
    if not font_res.get("ok"):
        for d in font_res.get("degraded") or []:
            uncertainty.append({
                "about": f"字体角色 {d.get('role')}",
                "why": d.get("why"),
                "handling": f"降级使用 {d.get('fallback_used')}，已写入 style_resolved.json；"
                            f"排版度量随之改变，换行与框宽可能与设计稿有偏差",
            })

    styler = Styler(tokens, icons, assets, font_res.get("families") or {})
    measure_note: list[dict] = []
    measurer = Measurer(styler, measure_note)
    lane_labels = lane_labels_from(case, task_text)

    renderers = png_preview.detect_renderers()
    if renderers["chosen_path"].startswith("renderer:"):
        uncertainty.append({
            "about": "PNG 预览生成路径",
            "why": f"运行时探测到 {renderers['chosen_path']}",
            "handling": "优先尝试原生 SVG 光栅化；失败则退回 Pillow 同源重绘",
        })

    # ---- 空图稿列表：不是崩溃，是 partial ----
    if not figures:
        return {
            "case_id": case.get("case_id") or in_path.stem,
            "status": "failed" if not case.get("case_id") else "partial",
            "summary": "case 中没有可渲染的图稿列表；已写出空结果与诊断，未伪造图稿",
            "main_result": {"figures_rendered": 0, "requested": 0,
                            "output_contract": contract},
            "evidence": [],
            "artifacts": [],
            "rules_applied": [{"rule": "empty_figure_list_is_partial", "target": "case",
                               "effect": "status=partial 而非崩溃"}],
            "uncertainty": uncertainty + [
                {"about": "图稿列表", "why": "输入未提供任何 figure/stage/node",
                 "handling": "输出 0 张图 + partial 状态，等待输入补全"}
            ] + [{"about": "字段适配", "why": n, "handling": "记录理解方式，未做猜测"}
                 for n in norm["notes"]],
            "changes": [{"round": 0, "what": "初始化", "why": "空输入诊断"}],
        }

    # ---- 渲染 ----
    only = set(args.figures) if getattr(args, "figures", None) else None
    manifest_path = out_dir / "render_manifest.json"
    old_manifest = {}
    if manifest_path.exists():
        try:
            old_manifest = _load(manifest_path)
        except (json.JSONDecodeError, OSError):
            old_manifest = {}

    audit_figures = []
    svg_texts: list[str] = []
    incremental_reused: list[str] = []
    rendered_ids: list[str] = []
    warnings: list[dict] = []

    for fig in figures:
        fid = fig["figure_id"]
        if only is not None and fid not in only:
            svg_path = fig_dir / f"{fid}.svg"
            if svg_path.exists() and fid in (old_manifest.get("figures") or {}):
                reused_text = svg_path.read_text(encoding="utf-8")
                svg_texts.append(reused_text)
                incremental_reused.append(fid)
                audit_figures.append({
                    "figure_id": fid,
                    "kind": fig.get("kind"),
                    "svg_path": f"/app/output/figures/{fid}.svg",
                    "reused": True,
                    "node_count": series_audit.node_count_check(
                        reused_text, node_expectation(fig, case)),
                    "textual_fidelity": position_tolerant_fidelity(
                        reused_text, expected_texts(fig)),
                    "property_conformance": series_audit.property_conformance(
                        series_audit.extract_elements(reused_text), tokens),
                    "contrast": series_audit.contrast_report(
                        series_audit.extract_elements(reused_text),
                        styler.color("canvas")),
                    "svg_bytes": len(reused_text.encode("utf-8")),
                    "svg_sha256_16": _sha256(reused_text),
                    "png": {"path": f"/app/output/figures/{fid}.png",
                            "via": "reused"} if (fig_dir / f"{fid}.png").exists() else None,
                    "size_px": None,
                })
                artifacts.append({"path": f"/app/output/figures/{fid}.svg",
                                  "kind": "figure", "note": "增量渲染复用（未重渲）"})
                if (fig_dir / f"{fid}.png").exists():
                    artifacts.append({"path": f"/app/output/figures/{fid}.png",
                                      "kind": "figure_preview", "note": "增量渲染复用"})
                continue
            warnings.append({"figure": fid,
                             "why": "incremental_target_missing",
                             "detail": "指定增量渲染但产物不存在，已回退为全量渲染该图"})

        layout = render_figure(fig, styler, measurer, lane_labels, warnings)
        svg_path = fig_dir / f"{fid}.svg"
        svg_path.write_text(layout["svg_text"], encoding="utf-8")
        svg_texts.append(layout["svg_text"])
        rendered_ids.append(fid)

        png_info = None
        png_path = fig_dir / f"{fid}.png"
        if not args.dry_run:
            native = png_preview.try_native_svg_raster(str(svg_path), str(png_path), 1640)
            if native:
                png_info = {"path": str(png_path), "via": native["tool"]}
            else:
                png_info = svg_to_png.draw_preview(
                    png_preview, fig, layout, styler, measurer, str(png_path),
                    (tokens.get("export") or {}).get("png") or {})
                png_info["via"] = "pillow_same_source"

        f_audit = {
            "figure_id": fid,
            "kind": fig.get("kind"),
            "svg_path": f"/app/output/figures/{fid}.svg",
            "node_count": series_audit.node_count_check(layout["svg_text"],
                                                        node_expectation(fig, case)),
            "textual_fidelity": position_tolerant_fidelity(layout["svg_text"],
                                                           expected_texts(fig)),
            "property_conformance": series_audit.property_conformance(
                layout["elements"], tokens),
            "contrast": series_audit.contrast_report(
                layout["elements"], styler.color("canvas")),
            "svg_bytes": len(layout["svg_text"].encode("utf-8")),
            "svg_sha256_16": _sha256(layout["svg_text"]),
            "png": png_info,
            "size_px": [round(layout["width"], 1), round(layout["height"], 1)],
        }
        audit_figures.append(f_audit)

    # ---- 跨图风格一致性 ----
    tokens_flat = series_audit  # alias for readability
    cardinality = tokens_flat.palette_cardinality(svg_texts, tokens)
    fonts_used = set()
    for t in svg_texts:
        import re
        for m in re.finditer(r'font-family="([^"]+)"', t):
            fonts_used.add(m.group(1))
    declared_families = {
        (tokens.get("fonts") or {}).get("roles", {}).get(r, {}).get("css_family")
        for r in ("sans_cjk", "sans_cjk_bold", "heiti_alt", "math_symbol")
    }
    declared_families.discard(None)

    consistency = {
        "metric": "series_consistency",
        "figures": len(audit_figures),
        "distinct_colors": cardinality["distinct_colors"],
        "max_distinct_colors": (tokens.get("audit") or {}).get("max_distinct_colors", 18),
        "colors_outside_palette": cardinality["outside_palette"],
        "fonts_used": sorted(fonts_used),
        "fonts_declared": sorted(declared_families),
        "fonts_outside_config": sorted(fonts_used - declared_families),
        "stroke_widths": sorted({sw for sw in (tokens.get("stroke_widths") or {}).values()}),
        "type_scale": sorted(v for v in (tokens.get("type_scale") or {}).values()
                             if isinstance(v, (int, float))),
        "icon_library": icons.get("library_id"),
        "icons_used": sorted(styler.used_icons),
        "unresolved_assets": styler.unresolved_assets,
        "verdict": "ok",
    }
    if consistency["fonts_outside_config"] or consistency["colors_outside_palette"]:
        consistency["verdict"] = "violation"
    if cardinality["distinct_colors"] > consistency["max_distinct_colors"]:
        consistency["verdict"] = "violation"

    for u in styler.unresolved_assets:
        uncertainty.append({
            "about": f"素材 {u.get('asset') or u.get('label')}",
            "why": "asset mapping 与 icon library 均未登记该对象名",
            "handling": f"使用兜底图标 {u.get('fallback_icon')}，并在 asset_stage_map.json 标记 unresolved",
        })
    uncertainty.extend(measure_note)

    # ---- 复用产物：style_resolved / asset_stage_map / audit ----
    style_resolved = build_style_resolved(tokens, font_res, style_path, tokens_sha)
    style_resolved["renderers"] = renderers
    (out_dir / "style_resolved.json").write_text(
        json.dumps(style_resolved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    asset_map = build_asset_stage_map(figures, styler, assets, icons, assets_path,
                                      icons_path, case)
    (out_dir / "asset_stage_map.json").write_text(
        json.dumps(asset_map, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    audit_report = {
        "case_id": case.get("case_id") or in_path.stem,
        "figures": audit_figures,
        "cross_figure_consistency": consistency,
        "render_warnings": warnings,
        "method": {
            "textual_fidelity": "输入声明的文本逐条在 SVG 文本节点中检索；未给坐标则位置不判",
            "node_count": "统计携带 data-role 的节点图元，与输入自身声明的数量比对",
            "property_conformance": "直接解析 SVG 属性，比对 style config 允许取值域",
            "contrast": "WCAG 2.x 相对亮度对比度，正文 4.5 / 大字 3.0",
            "series_consistency": "跨图去重颜色数、字体族集合、线宽集合是否都在 config 内",
        },
    }
    (out_dir / "audit_report.json").write_text(
        json.dumps(audit_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    new_manifest = {
        "case_id": case.get("case_id") or in_path.stem,
        "style_config_sha256_16": tokens_sha,
        "style_config_path": style_path,
        "figures": {},
        "reused": incremental_reused,
        "rendered": rendered_ids,
        "incremental_command": (
            "python scripts/unify_series.py --input case.json --out out "
            "--figures <figure_id> ..."),
    }
    for f in audit_figures:
        new_manifest["figures"][f["figure_id"]] = f["svg_sha256_16"]
    # 复用的图沿用上一次清单里的哈希，保证"未变化"这件事在清单里可核对
    for fid in incremental_reused:
        prev = (old_manifest.get("figures") or {}).get(fid)
        if prev and fid not in new_manifest["figures"]:
            new_manifest["figures"][fid] = prev
    new_manifest["unchanged_check"] = {
        fid: (new_manifest["figures"].get(fid) == (old_manifest.get("figures") or {}).get(fid))
        for fid in incremental_reused
    }
    (out_dir / "render_manifest.json").write_text(
        json.dumps(new_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for f in audit_figures:
        fid = f["figure_id"]
        size_txt = ("{0}x{1} px".format(*f["size_px"]) if f.get("size_px")
                    else "复用既有产物")
        artifacts.append({"path": f"/app/output/figures/{fid}.svg", "kind": "figure",
                          "note": f"可编辑 SVG，{size_txt}"})
        if f.get("png"):
            artifacts.append({"path": f"/app/output/figures/{fid}.png",
                              "kind": "figure_preview",
                              "note": f"预览，来源 {f['png'].get('via')}"})
    artifacts.append({"path": "/app/output/style_resolved.json", "kind": "config",
                      "note": "固化后的样式决议，可直接被新增图稿复用"})
    artifacts.append({"path": "/app/output/asset_stage_map.json", "kind": "mapping",
                      "note": "素材—阶段对应关系"})
    artifacts.append({"path": "/app/output/audit_report.json", "kind": "audit",
                      "note": "一致性/保真度指标"})
    artifacts.append({"path": "/app/output/render_manifest.json", "kind": "manifest",
                      "note": "增量渲染清单"})

    # ---- evidence：只写真实跑出来的数字 ----
    n_fig = len(audit_figures)
    all_props = [f["property_conformance"]["value"] for f in audit_figures]
    all_txt = [f["textual_fidelity"]["value"] for f in audit_figures]
    all_con = [f["contrast"]["value"] for f in audit_figures]
    node_verdicts = [f["node_count"]["verdict"] for f in audit_figures]
    evidence.append({
        "claim": f"渲染 {n_fig} 张系列图，文本保真度最低 {min(all_txt) if all_txt else 0:.2%}",
        "source": "audit_report.json#figures[].textual_fidelity", "kind": "figure"})
    evidence.append({
        "claim": f"属性合规度最低 {min(all_props) if all_props else 0:.2%}"
                 f"（颜色/线宽/字号全部来自 style config 取值域）",
        "source": "audit_report.json#figures[].property_conformance", "kind": "figure"})
    evidence.append({
        "claim": f"节点数守恒判定：{node_verdicts.count('ok')}/{n_fig} 为 ok",
        "source": "audit_report.json#figures[].node_count", "kind": "table"})
    evidence.append({
        "claim": f"跨图去重颜色 {cardinality['distinct_colors']} 个，"
                 f"越出 palette {len(cardinality['outside_palette'])} 个；"
                 f"字体族 {len(fonts_used)} 个，越出 config {len(consistency['fonts_outside_config'])} 个",
        "source": "audit_report.json#cross_figure_consistency", "kind": "table"})
    evidence.append({
        "claim": f"WCAG 对比度全部达标：{all(f['contrast']['failures'] == [] for f in audit_figures)}",
        "source": "audit_report.json#figures[].contrast", "kind": "table"})
    evidence.append({
        "claim": f"字体探测路径 {font_res.get('path_taken')}，"
                 f"四类字族全部解析成功={font_res.get('ok')}",
        "source": "style_resolved.json#font_probe_path", "kind": "section"})

    status = "ok"
    if warnings or styler.unresolved_assets:
        status = "partial"
    if not font_res.get("ok"):
        status = "partial"

    main_result = {
        "figures_requested": len(figures),
        "figures_total": n_fig,
        "figures_rendered": len(rendered_ids),
        "figures_reused": len(incremental_reused),
        "figure_files": [{"figure_id": f["figure_id"],
                          "svg": f"/app/output/figures/{f['figure_id']}.svg",
                          "png": f"/app/output/figures/{f['figure_id']}.png"
                          if f.get("png") else None,
                          "reused": bool(f.get("reused"))}
                         for f in audit_figures],
        "style_config": "/app/output/style_resolved.json",
        "asset_stage_map": "/app/output/asset_stage_map.json",
        "consistency": {
            "distinct_colors": cardinality["distinct_colors"],
            "fonts_used": consistency["fonts_used"],
            "icons_used": consistency["icons_used"],
            "verdict": consistency["verdict"],
        },
        "fidelity": {
            "textual_fidelity_min": round(min(all_txt), 4) if all_txt else None,
            "property_conformance_min": round(min(all_props), 4) if all_props else None,
            "node_count_ok_figures": node_verdicts.count("ok"),
        },
        "output_contract": contract,
        "incremental_render": {
            "supported": True,
            "reused": incremental_reused,
            "rendered": rendered_ids,
            "command": new_manifest["incremental_command"],
        },
    }

    changes.append({"round": 1, "what": f"用统一 renderer + tokens 渲染 {n_fig} 张图",
                    "why": "同一系列必须共用同一套对象画法/图标/配色/字体"})
    if incremental_reused:
        changes.append({"round": 2,
                        "what": f"增量渲染复用 {len(incremental_reused)} 张未变化的图",
                        "why": "只重渲变化的图，其余保持字节级一致"})

    return {
        "case_id": case.get("case_id") or in_path.stem,
        "status": status,
        "summary": (f"已用统一 tokens 渲染 {n_fig} 张系列图（可编辑 SVG + 同源 PNG），"
                    f"并输出可复用的样式配置与素材对应关系；"
                    f"文本保真最低 {min(all_txt) if all_txt else 0:.0%}，"
                    f"属性合规最低 {min(all_props) if all_props else 0:.0%}。"),
        "main_result": main_result,
        "evidence": evidence,
        "artifacts": _dedupe_artifacts(artifacts),
        "rules_applied": [
            {"rule": "single_renderer_single_token_set", "target": "全部图稿",
             "effect": f"{n_fig} 张图共用 style_config {tokens_sha}"},
            {"rule": "preserve_node_count_and_orientation", "target": "每张图",
             "effect": f"节点数守恒 {node_verdicts.count('ok')}/{n_fig}"},
            {"rule": "asset_resolution_order", "target": "全部素材引用",
             "effect": f"未解析素材 {len(styler.unresolved_assets)} 个（兜底并留痕）"},
            {"rule": "font_discovery_no_silent_replace", "target": "排版字体",
             "effect": f"探测路径 {font_res.get('path_taken')}，降级 {len(font_res.get('degraded') or [])} 次"},
            {"rule": "config_first_reuse", "target": "新增图稿",
             "effect": "新增图读同一份 style_resolved.json + style_config.json，无需重定义样式"},
        ],
        "uncertainty": uncertainty,
        "changes": changes,
    }


def build_asset_stage_map(figures, styler, assets, icons, assets_path, icons_path,
                          case) -> dict:
    """素材—阶段对应关系：新增图稿时照这份表引用，不再重新发明画法。"""
    rows = []
    for fig in figures:
        for st in fig.get("stages") or []:
            for nd in st.get("nodes") or []:
                a = styler.resolve_asset(nd.get("asset"), nd.get("label", ""))
                rows.append({
                    "figure_id": fig["figure_id"],
                    "stage_id": st.get("stage_id"),
                    "node_id": nd.get("node_id"),
                    "label": nd.get("label"),
                    "declared_asset": nd.get("asset"),
                    "resolved_asset_id": a.get("asset_id"),
                    "icon": a.get("icon"),
                    "icon_source": a.get("icon_source"),
                    "shape": a.get("shape") or "node_tinted",
                    "semantic_color": a.get("semantic"),
                    "resolved_fill": styler.sem_color(a.get("semantic"), soft=True),
                    "resolved_stroke": styler.sem_color(a.get("semantic")),
                    "role": a.get("role"),
                })
        for b in fig.get("bars") or []:
            rows.append({
                "figure_id": fig["figure_id"], "stage_id": "bars",
                "node_id": b.get("node_id"), "label": b.get("label"),
                "declared_asset": b.get("asset"),
                "resolved_asset_id": b.get("asset") or "_bar",
                "icon": None, "icon_source": "not_applicable",
                "shape": "comparison_bar",
                "semantic_color": b.get("semantic") or "accent",
                "role": "comparison",
            })
    unresolved = [r for r in rows if r["icon_source"] == "fallback:generic_marker"]
    return {
        "mapping_version": "1.0.0",
        "case_id": case.get("case_id"),
        "sources": {"style_config": "templates/style_config.json",
                    "asset_mapping": assets_path,
                    "icon_library": icons_path},
        "icon_library_id": icons.get("library_id"),
        "defaults": assets.get("defaults"),
        "resolution_order": assets.get("resolution_order"),
        "rows": rows,
        "coverage": {
            "total_nodes": len(rows),
            "resolved": len(rows) - len(unresolved),
            "unresolved": unresolved,
            "ratio": round((len(rows) - len(unresolved)) / len(rows), 4) if rows else 1.0,
        },
        "reuse_contract": {
            "new_figure_must": [
                "复用本表 resolved_asset_id / shape / semantic_color，不得新造对象画法",
                "节点数、朝向、连接方向按输入保留，不得为对齐好看而重排",
                "标签沿用相同字号档（node_label），不因文字长短临时改字号",
            ],
            "add_asset": "若输入出现未登记素材，先在此文件 assets 段登记（id+icon+semantic），"
                         "再渲染；未登记时走 keyword_hints → generic_marker 并记 unresolved。",
        },
    }


def _dedupe_artifacts(items: list[dict]) -> list[dict]:
    """同一路径只保留一条 artifact，避免增量渲染时重复登记。"""
    seen: dict[str, dict] = {}
    for it in items:
        p = it.get("path")
        if p and p not in seen:
            seen[p] = it
    return list(seen.values())


def main() -> int:
    return run_guard.guarded_main(main_work)


if __name__ == "__main__":
    raise SystemExit(main())
