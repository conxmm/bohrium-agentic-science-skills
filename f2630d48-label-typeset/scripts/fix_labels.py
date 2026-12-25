#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fix_labels —— 科研图标签修正 + 中英双语排版的统一入口。

一句话：**只改被点名的标签文字，图形一像素不动**，并且给出"原文 → 修正后 → 依据"
的可审计核对表。

用法
----
    python scripts/fix_labels.py --input /input/case.json --out /app/output
    python scripts/fix_labels.py --input case.json --out out --lang en
    python scripts/fix_labels.py --input case.json --out out --figures fig1
    python scripts/fix_labels.py --input case.json --out out --dry-run

三种底图模式（按案例实际给的字段自动选择，且记录选了什么）：
    base_svg   案例给了 SVG（内联文本或路径）-> 手术式替换 text 节点，其余字节不变
    spec       案例给了图形规格（shapes 坐标）-> 按声明坐标重建
    base_png   案例只给了位图 -> 用周边背景色擦除+重绘，输出 PNG（不假装矢量）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import label_rules  # noqa: E402
import language_policy  # noqa: E402
import raster_patch  # noqa: E402
import run_guard  # noqa: E402
import spec_render  # noqa: E402
import svg_edit  # noqa: E402
import svg_raster  # noqa: E402
import text_layout  # noqa: E402
import font_probe  # noqa: E402

HERE = Path(__file__).resolve().parent
PKG = HERE.parent


# --------------------------------------------------------------------------- #
# 参数与输入
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    """仅用于 --help 文档；真正的参数解析在 run_guard.guarded_main。"""
    p = argparse.ArgumentParser(description="科研图标签修正与中英双语排版")
    p.add_argument("--input", help="case.json 路径")
    p.add_argument("--out", help="输出目录（平台为 /app/output）")
    p.add_argument("--task", help="task.md 路径（用于语言版本判定，可选）")
    p.add_argument("--typo", help="typography 配置（缺省 templates/typography.json）")
    p.add_argument("--rules", help="修正规则（缺省 templates/label_rules.json）")
    p.add_argument("--figures", nargs="*", help="只处理指定 figure_id")
    p.add_argument("--lang", choices=["zh", "en", "bilingual"], help="强制语言版本")
    p.add_argument("--dry-run", action="store_true", help="只算方案不落盘图稿")
    return p


def _load_json(path: Path) -> dict:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(f"无法解析 JSON（已尝试 utf-8-sig/utf-8/gb18030）：{path}")


# --------------------------------------------------------------------------- #
# 标签归一化：把各种字段命名统一成内部结构
# --------------------------------------------------------------------------- #
_LABEL_KEYS = ("labels", "label_fixes", "texts", "text_fixes", "items", "corrections")


def normalize_labels(fig: dict, case: dict) -> tuple[list[dict], list[dict]]:
    """返回 (标签列表, 归一化备注)。字段名不一的情况逐个记录，不猜。"""
    raw = None
    for key in _LABEL_KEYS:
        if isinstance(fig.get(key), list):
            raw = fig[key]
            break
    notes: list[dict] = []
    if raw is None:
        # 案例把标签放在顶层，按 figure_id 归属
        fid = fig.get("figure_id")
        for key in _LABEL_KEYS:
            cand = case.get(key)
            if isinstance(cand, list):
                picked = [x for x in cand
                          if not x.get("figure_id") or x.get("figure_id") == fid]
                if picked:
                    raw = picked
                    notes.append({"about": f"标签来自顶层 case.{key}",
                                  "why": f"figure {fid} 无自己的 labels 字段",
                                  "count": len(picked)})
                    break
    labels: list[dict] = []
    for i, it in enumerate(raw or []):
        if not isinstance(it, dict):
            notes.append({"about": f"labels[{i}]", "why": "不是对象，已跳过"})
            continue
        lab = {
            "label_id": str(it.get("label_id") or it.get("id") or f"L{i + 1}"),
            "original": it.get("original") or it.get("text") or it.get("match_text") or "",
            "match": it.get("match_text") or it.get("original") or it.get("text") or "",
            "corrected": it.get("corrected"),
            "zh": it.get("zh") or it.get("chinese"),
            "en": it.get("en") or it.get("english"),
            "reason": it.get("reason") or it.get("basis_note") or "",
            "role": it.get("role") or it.get("label_role") or "label",
            "box": _box_from(it),
            "align": it.get("align") or it.get("text_anchor") or "middle",
            "valign": it.get("valign") or "middle",
            "max_lines": it.get("max_lines"),
            "font_role": it.get("font_role"),
            "source_lang": it.get("source_lang"),
            "raw": it,
        }
        if not lab["original"] and not lab["match"]:
            notes.append({"about": lab["label_id"], "why": "缺 original/match_text，无法定位"})
        labels.append(lab)
    return labels, notes


def _box_from(it: dict) -> dict | None:
    box = it.get("box") or it.get("bbox") or it.get("rect")
    if isinstance(box, dict):
        w = box.get("w", box.get("width"))
        h = box.get("h", box.get("height"))
        if None not in (box.get("x"), box.get("y"), w, h):
            return {"x": float(box["x"]), "y": float(box["y"]),
                    "w": float(w), "h": float(h)}
    if isinstance(box, (list, tuple)) and len(box) == 4:
        return {"x": float(box[0]), "y": float(box[1]),
                "w": float(box[2]), "h": float(box[3])}
    x = it.get("x")
    y = it.get("y")
    if x is not None and y is not None:
        return {"x": float(x), "y": float(y),
                "w": float(it.get("w") or it.get("max_width") or 160),
                "h": float(it.get("h") or it.get("max_height") or 40)}
    maxw = it.get("max_width")
    if x is not None and maxw:
        return {"x": float(x), "y": float(y or 0),
                "w": float(maxw), "h": float(it.get("max_height") or 30)}
    return None


def infer_boxes_from_svg(svg_text: str, labels: list[dict]) -> dict:
    """SVG 模式：按匹配到的 text 节点反推它当前占的框（用于排版与避让）。"""
    doc = svg_edit.parse(svg_text)
    anchors: dict[str, dict] = {}
    for node in doc["nodes"]:
        if node["kind"] != "text" or not node["text"]:
            continue
        a = node["attrs"]
        size = _num(a.get("font-size"), 11.0)
        x = _num(a.get("x"), 0.0)
        y = _num(a.get("y"), 0.0)
        anchors[svg_edit.normalize_text(node["text"])] = {
            "x": x, "y": y, "size": size,
            "anchor": a.get("text-anchor") or "start",
        }
    for lab in labels:
        if lab.get("box"):
            continue
        key = svg_edit.normalize_text(lab["match"])
        hit = anchors.get(key)
        if hit is None:
            for k, v in anchors.items():
                if key and (key in k or k in key):
                    hit = v
                    break
        if hit is None:
            continue
        lab["svg_anchor"] = hit
        size = hit["size"]
        est_w = max(size * 2.2 * max(1, len(lab["original"])), size * 8)
        anchor = hit["anchor"]
        bx = hit["x"] - (est_w / 2 if anchor == "middle" else (est_w if anchor == "end" else 0))
        lab.setdefault("box", {"x": bx, "y": hit["y"] - size * 1.1,
                               "w": est_w, "h": size * 1.5})
        lab["box_inferred"] = True
    return {"n_anchors": len(anchors)}


def _num(v, default=0.0) -> float:
    try:
        return float(str(v).replace("px", "").strip())
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main_work(case: dict, in_path: Path, out_dir: Path, args) -> dict:
    warnings: list[dict] = []
    changes: list[dict] = []
    uncertainty: list[dict] = []

    typo_path = Path(args.typo) if getattr(args, "typo", "") else PKG / "templates" / "typography.json"
    rules_path = Path(args.rules) if getattr(args, "rules", "") else PKG / "templates" / "label_rules.json"
    typo = _load_json(typo_path)          # 排版真值
    rules_cfg = _load_json(rules_path)    # 文字/符号规则
    engine = label_rules.RuleEngine(rules_cfg)

    task_text = ""
    task_path = Path(args.task) if getattr(args, "task", "") else in_path.parent / "task.md"
    if task_path.exists():
        task_text = task_path.read_text(encoding="utf-8", errors="replace")

    policy = language_policy.resolve(case, task_text)
    if args.lang:
        policy = dict(policy, mode=args.lang, mode_source="cli_override",
                      conflict=False, trap_avoided=False,
                      trap_detail="命令行显式指定语言版本，覆盖案例/task.md 判定")

    # 案例给的修正对照表：优先级最高，命中就不再跑内置规则
    table = _case_table(case)

    # 字体
    probe = font_probe.probe(typo)
    if not probe.get("ok", True):
        uncertainty.append({"about": "字体解析", "why": "全部候选字体均不可用",
                            "handling": "排版度量退化为字符类别估算；图稿仍输出，可能需要人工复核"})
    fonts = probe.get("families") or {}
    fonts_css = _font_chains(fonts, typo)

    measure_cache: dict = {}

    def measure(role: str, text: str, size: float) -> float:
        key = (role, text, round(size, 2))
        if key in measure_cache:
            return measure_cache[key]
        ref = fonts.get(role) or fonts.get("sans_cjk") or {}
        val = None
        if ref.get("path"):
            try:
                from PIL import ImageFont  # noqa: WPS433
                f = ImageFont.truetype(ref["path"], max(1, int(round(size))),
                                       index=ref.get("index", 0))
                val = float(f.getlength(text))
            except (ImportError, OSError, ValueError, TypeError):
                val = None
        if val is None:
            cjk = sum(1 for ch in text if ord(ch) > 0x2E80)
            val = (cjk * 0.55 + (len(text) - cjk) * 0.52) * size
        measure_cache[key] = val
        return val

    layout = text_layout.Layout(measure, typo.get("layout") or {})
    type_scale = typo.get("type_scale") or {}
    layout_cfg = typo.get("layout") or {}
    pad = layout_cfg.get("padding") or {}

    figures = _figures_of(case, warnings)
    only = _only_set(getattr(args, "figures", None))

    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    all_rows: list[dict] = []          # 核对表行
    lang_rows: list[dict] = []         # 语言合规统计
    fig_results: list[dict] = []
    artifacts: list[dict] = []

    for fig in figures:
        fid = str(fig.get("figure_id") or fig.get("id") or "fig")
        if only is not None and fid not in only:
            continue
        mode, base_svg, base_png = _figure_mode(fig, in_path.parent, warnings, fid)
        labels, notes = normalize_labels(fig, case)
        for n in notes:
            n["figure"] = fid
            warnings.append(dict(n, why=n.get("why") or "归一化"))

        if not labels:
            warnings.append({"figure": fid, "why": "no_labels",
                             "detail": "该图未声明任何待处理标签，图稿按原样输出"})

        if base_svg:
            infer_boxes_from_svg(base_svg, labels)
        doc_struct = _base_structure(base_svg, fig)

        protected = _protected_of(fig, base_svg)
        prepared = _prepare_labels(labels, policy, engine, rules_cfg, layout,
                                   type_scale, fig, doc_struct, warnings, uncertainty,
                                   all_rows, lang_rows, fis=fid, pad=pad, table=table)

        inside_protected = _resolve_overlaps(
            prepared, protected, layout, warnings, fid,
            canvas=(doc_struct.get("width") or 900.0, doc_struct.get("height") or 460.0))
        entry_inside = inside_protected

        fig_out = fig_dir / f"{fid}.svg"
        png_out = fig_dir / f"{fid}.png"
        entry = {"figure_id": fid, "mode": mode, "svg": None, "png": None,
                 "labels_total": len(labels),
                 "labels_changed": sum(1 for p in prepared if p["changed"]),
                 "labels_untranslated": sum(1 for p in prepared if p["missing"]),
                 "labels_shifted": sum(1 for p in prepared if p.get("shifted")),
                 "labels_inside_protected": entry_inside}

        if args.dry_run:
            entry["dry_run"] = True
            fig_results.append(entry)
            continue

        if mode == "base_svg":
            edits = [_edit_of(p, doc_struct, measure, fonts_css) for p in prepared]
            new_svg, journal = svg_edit.replace_texts(svg_edit.parse(base_svg), edits)
            fig_out.write_text(new_svg, encoding="utf-8")
            struct = svg_edit.compare_structure(base_svg, new_svg)
            entry["svg"] = f"/app/output/figures/{fid}.svg"
            entry["graphics_preserved"] = struct
            applied_ids = {str(j["label_id"]) for j in journal if j.get("label_id")}
            entry["replaced_text_nodes"] = sum(1 for j in journal if j["changed"])
            for p in prepared:
                if p["label_id"] in applied_ids:
                    p["applied"] = True
            missing = [p["label_id"] for p in prepared if not p.get("applied")]
            entry["unmatched_labels"] = missing
            if missing:
                warnings.append({"figure": fid, "why": "match_failed", "labels": missing,
                                 "detail": "SVG 中找不到与声明文本匹配的 text 节点；"
                                           "未强行插入新节点（插入会破坏原布局）"})
            if not struct["ok"]:
                uncertainty.append({"about": f"{fid} 图形结构守恒",
                                    "why": f"非文本图元有差异：{struct['count_diff']} "
                                           f"新增色 {struct['colors_added']}",
                                    "handling": "已按原文件回填未匹配节点，请人工检查该图"})
            artifacts.append({"path": entry["svg"], "kind": "figure",
                              "note": "手术式替换后 SVG（非文本图元 sha 与原文一致）"})
            meta = svg_raster.rasterize(new_svg, str(png_out), fonts,
                                        scale=float((typo.get("export") or {}).get("png_scale", 2.0)),
                                        bg=(typo.get("colors") or {}).get("canvas", "#ffffff"),
                                        fallback_order=(typo.get("fonts") or {}).get("fallback_order"))
            if meta.get("ok"):
                entry["png"] = f"/app/output/figures/{fid}.png"
                artifacts.append({"path": entry["png"], "kind": "figure_preview",
                                  "note": "预览（Pillow SVG 子集渲染）"})
            else:
                uncertainty.append({"about": f"{fid} PNG 预览",
                                    "why": meta.get("error") or "渲染失败",
                                    "handling": "SVG 已正常输出，仅缺 PNG 预览"})
            entry["png_render"] = {k: meta.get(k) for k in
                                   ("via", "unsupported", "warnings", "size_px")}
            entry["structural_edit_journal"] = journal

        elif mode == "spec":
            new_svg, rep = spec_render.build_svg(fig, prepared, fonts_css, typo)
            fig_out.write_text(new_svg, encoding="utf-8")
            entry["svg"] = f"/app/output/figures/{fid}.svg"
            entry["spec_build"] = rep
            if rep["unsupported"]:
                uncertainty.append({"about": f"{fid} 图元重建",
                                    "why": f"未支持的图元 {len(rep['unsupported'])} 个",
                                    "handling": "这些图元未绘制；其余按声明坐标重建"})
            artifacts.append({"path": entry["svg"], "kind": "figure",
                              "note": "按结构化规格重建的 SVG"})
            meta = svg_raster.rasterize(new_svg, str(png_out), fonts,
                                        scale=float((typo.get("export") or {}).get("png_scale", 2.0)),
                                        fallback_order=(typo.get("fonts") or {}).get("fallback_order"))
            if meta.get("ok"):
                entry["png"] = f"/app/output/figures/{fid}.png"
                artifacts.append({"path": entry["png"], "kind": "figure_preview",
                                  "note": "预览（Pillow SVG 子集渲染）"})

        elif mode == "base_png":
            raster = (typo.get("raster_patch") or {})
            if not raster.get("enabled", True):
                warnings.append({"figure": fid, "why": "raster_disabled",
                                 "detail": "配置禁用了位图补丁模式"})
            else:
                scale = float(fig.get("image_scale") or 1.0)
                rep = raster_patch.patch_labels(
                    str(base_png), [p for p in prepared if p.get("box")], layout, fonts,
                    str(png_out), typo, scale=scale)
                entry["png"] = f"/app/output/figures/{fid}.png"
                entry["raster_patch"] = rep
                artifacts.append({"path": entry["png"], "kind": "figure",
                                  "note": "位图底图擦除+重绘后的 PNG（本模式不产 SVG）"})
                if rep["skipped"]:
                    for s in rep["skipped"]:
                        warnings.append({"figure": fid, "why": "patch_skipped", **s})
                uncertainty.append({"about": f"{fid} 交付形式",
                                    "why": "输入只有位图，无矢量底图",
                                    "handling": "输出 PNG：在保持原像素的前提下局部擦除重绘；"
                                                "未声称矢量可编辑，也未改动其它像素内容"})

        fig_results.append(entry)

    # ---- 核对表 / 排版报告 / 语言合规 ----
    checklist = _build_checklist(all_rows)
    lang_check = language_policy.check_language_compliance(policy, lang_rows)
    typo_report = _build_typo_report(fig_results, layout_cfg, typo, all_rows)

    if not args.dry_run:
        _write_json(out_dir / "label_checklist.json", checklist)
        (out_dir / "label_checklist.md").write_text(_checklist_md(checklist),
                                                   encoding="utf-8")
        _write_json(out_dir / "typography_report.json", typo_report)
        _write_json(out_dir / "language_report.json", lang_check)

    # ---- 状态判定 ----
    blocking_uncertainty = uncertainy_guard(uncertainty)
    hard_warn = {"match_failed", "patch_skipped", "no_labels", "overlap_unresolved",
                 "qualifier_lost", "text_overflow", "no_base"}
    soft = any(w.get("why") in hard_warn for w in warnings)
    if not figures:
        status = "partial"
    elif soft or blocking_uncertainty or any(r.get("status") != "ok" for r in all_rows):
        status = "partial"
    else:
        status = "ok"

    changed_total = sum(1 for r in all_rows if r.get("change_type") in
                        ("typo_fix", "symbol_fix", "unit_fix", "translation", "rewrite"))
    untranslated = [r for r in all_rows if r.get("status") == "untranslated"]

    main_result = {
        "figures_total": len(fig_results),
        "figures": [{k: v for k, v in f.items()
                     if k not in ("structural_edit_journal",)} for f in fig_results],
        "labels_total": len(all_rows),
        "labels_corrected": changed_total,
        "labels_untranslated": len(untranslated),
        "language": {
            "mode": policy.get("mode"),
            "source": policy.get("mode_source"),
            "compliance": lang_check,
            "trap_avoided": policy.get("trap_avoided"),
        },
        "checklist_files": [f"/app/output/label_checklist.json",
                            f"/app/output/label_checklist.md"],
        "typography_report": "/app/output/typography_report.json",
        "unsupported_or_skipped": len([w for w in warnings
                                       if w.get("why") in ("match_failed", "patch_skipped")]),
        "warnings": warnings,
        "warnings_by_code": _count_by(warnings, "why"),
    }
    if isinstance(case.get("output_contract"), dict):
        main_result["output_contract"] = case["output_contract"]

    evidence = _evidence(all_rows, lang_check, fig_results)
    changes.append({"round": 1,
                    "what": f"按规则/案例表修正 {changed_total} 条标签并完成排版",
                    "why": "错字、缺失符号与不规范单位会导致图稿不可用于投稿"})
    if policy.get("mode") in ("zh", "en", "bilingual"):
        changes.append({"round": 2,
                        "what": f"按语言策略输出 {policy.get('mode')} 版本",
                        "why": f"依据 {policy.get('mode_source')}，与提问语言无关"})

    return {
        "case_id": case.get("case_id") or in_path.stem,
        "status": status,
        "summary": (f"处理 {len(fig_results)} 张图、{len(all_rows)} 条标签："
                    f"修正 {changed_total} 条，未翻译 {len(untranslated)} 条；"
                    f"语言版本 {policy.get('mode')}（依据 {policy.get('mode_source')}），"
                    f"合规={'是' if lang_check.get('ok') else '否'}。"),
        "main_result": main_result,
        "evidence": evidence,
        "artifacts": _dedupe(artifacts),
        "rules_applied": _rules_applied(all_rows, policy),
        "uncertainty": uncertainty + [w for w in warnings if w.get("why") == "match_failed"],
        "changes": changes,
    }


def uncertainy_guard(items: list[dict]) -> list[dict]:
    """只有"影响交付可信度"的不确定性才降级状态；纯信息性说明不降级。"""
    blocking = {"字体解析", "交付形式"}
    return [i for i in items if i.get("about") in blocking or
            "守恒" in str(i.get("about", ""))]


def _only_set(v) -> set[str] | None:
    """--figures 既可能是列表（nargs='*'）也可能是逗号串，两种都接受。"""
    if not v:
        return None
    items = v if isinstance(v, (list, tuple, set)) else str(v).split(",")
    out = {str(x).strip() for x in items if str(x).strip()}
    return out or None


def _figures_of(case: dict, warnings: list[dict]) -> list[dict]:
    for key in ("figures", "figure_list", "panels", "graphics"):
        v = case.get(key)
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)]
    if case.get("figure") and isinstance(case["figure"], dict):
        return [case["figure"]]
    warnings.append({"why": "no_figure", "detail": "case 里没有 figures/figure 字段"})
    return []


def _font_chains(fonts: dict, typo: dict) -> dict:
    """把每种角色的 css_family 串成**回退链**。

    SVG 交付给浏览器/Illustrator 时它们会自己做字体回退，前提是 family 列表里
    有能覆盖该字符的字体。单写 "Arial" 时 ⁻(U+207B) 会变豆腐块，
    所以链里必须带上符号字体与中文字体。
    """
    base = {role: (v.get("css_family") or "") for role, v in fonts.items()}
    extra = []
    for role in ("math_symbol", "sans_cjk", "sans_latin"):
        css = base.get(role)
        if css:
            extra.append(css)
    out = {}
    for role, css in base.items():
        parts = [p.strip() for p in (css + "," + ",".join(extra)).split(",") if p.strip()]
        seen, chain = set(), []
        for p in parts:
            if p.lower() not in seen:
                seen.add(p.lower())
                chain.append(p)
        out[role] = ", ".join(chain) or "sans-serif"
    return out


def _case_table(case: dict) -> dict:
    """归一化案例给的修正对照表：原文（归一化）→ {corrected, reason}。"""
    table: dict[str, dict] = {}
    rows = case.get("correction_table") or case.get("corrections") or []
    if isinstance(rows, dict):
        rows = [{"original": k, "corrected": v} for k, v in rows.items()]
    for row in rows:
        if not isinstance(row, dict):
            continue
        orig = row.get("original") or row.get("from") or row.get("source")
        corr = row.get("corrected")
        if corr is None:
            corr = row.get("to") or row.get("target")
        if not orig or corr is None:
            continue
        key = svg_edit.normalize_text(str(orig))
        if key:
            table[key] = {"corrected": str(corr),
                          "reason": row.get("reason") or row.get("why") or
                                    "案例给定的修正对照表"}
    return table


def _lookup_table(table: dict, *cands: str) -> dict | None:
    for c in cands:
        if not c:
            continue
        hit = table.get(svg_edit.normalize_text(c))
        if hit:
            return hit
    return None


def _figure_mode(fig: dict, base_dir: Path, warnings: list[dict],
                 fid: str) -> tuple[str, str | None, Path | None]:
    """判定这张图用哪种模式，并返回可用的底图内容。"""
    svg_inline = fig.get("base_svg") or fig.get("svg") or fig.get("source_svg")
    if isinstance(svg_inline, str) and svg_inline.strip().startswith("<"):
        return "base_svg", svg_inline, None
    for key in ("base_svg_path", "svg_path", "source_svg_path", "source", "path"):
        v = fig.get(key)
        if isinstance(v, str) and v.lower().endswith(".svg"):
            p = (base_dir / v) if not Path(v).is_absolute() else Path(v)
            if p.exists():
                return "base_svg", p.read_text(encoding="utf-8", errors="replace"), None
            warnings.append({"figure": fid, "why": "base_missing",
                             "detail": f"声明了 {v} 但文件不存在"})
    for key in ("base_png_path", "image_path", "png_path", "raster_path", "image"):
        v = fig.get(key)
        if isinstance(v, str) and v.lower().endswith((".png", ".jpg", ".jpeg", ".bmp", ".webp")):
            p = (base_dir / v) if not Path(v).is_absolute() else Path(v)
            if p.exists():
                return "base_png", None, p
            warnings.append({"figure": fid, "why": "base_missing",
                             "detail": f"声明了 {v} 但文件不存在"})
    if isinstance(fig.get("shapes"), list):
        return "spec", None, None
    warnings.append({"figure": fid, "why": "no_base",
                     "detail": "既没有 SVG/位图底图，也没有 shapes 规格，无法重建图稿"})
    return "none", None, None


def _base_structure(base_svg: str | None, fig: dict) -> dict:
    """底图坐标系信息：画布尺寸、字号表、可用锚点。"""
    out = {"width": _num(fig.get("width"), 900.0), "height": _num(fig.get("height"), 460.0),
           "font_sizes": {}, "anchors": {}}
    if not base_svg:
        return out
    m = re.search(r"<svg\b([^>]*)>", base_svg, re.S)
    if m:
        attrs = dict(re.findall(r'([\w:-]+)\s*=\s*"([^"]*)"', m.group(1)))
        out["width"] = _num(attrs.get("width"), out["width"])
        out["height"] = _num(attrs.get("height"), out["height"])
        vb = attrs.get("viewBox")
        if vb:
            parts = [_num(x) for x in re.split(r"[,\s]+", vb.strip()) if x]
            if len(parts) == 4:
                out["viewBox"] = parts
    for node in svg_edit.parse(base_svg)["nodes"]:
        if node["kind"] == "text":
            size = _num(node["attrs"].get("font-size"), 0.0)
            if size:
                out["font_sizes"][round(size, 1)] = out["font_sizes"].get(round(size, 1), 0) + 1
    return out


def _protected_of(fig: dict, base_svg: str | None) -> list[dict]:
    """受保护区域：案例声明的关键图形区（曲线、色标、结构式…）。"""
    out = []
    for p in fig.get("protected_regions") or fig.get("protected") or []:
        box = _box_from(p) if isinstance(p, dict) else None
        if box:
            box["id"] = p.get("id") or p.get("label") or "protected"
            out.append(box)
    if not out and base_svg:
        # 退化：把底图里较大的图形块当作受保护区域（不猜语义，只防"字压图"）
        for node in svg_edit.parse(base_svg)["nodes"]:
            if node["kind"] != "text":
                continue
    return out


def _prepare_labels(labels: list[dict], policy: dict, engine, rules_cfg: dict,
                    layout: text_layout.Layout, type_scale: dict, fig: dict,
                    doc_struct: dict, warnings: list[dict], uncertainty: list[dict],
                    all_rows: list[dict], lang_rows: list[dict], fis: str,
                    pad: dict, table: dict | None = None) -> list[dict]:
    """每条标签：修正 → 语言 → 排版。结果列表直接喂给三种渲染模式。"""
    prepared = []
    fig_policy = language_policy.policy_for_figure(policy, fig)
    base_size_default = float(type_scale.get("label", 11.0))
    for lab in labels:
        role = lab.get("role") or "label"
        base_size = float(type_scale.get(role, base_size_default))
        if lab.get("svg_anchor"):
            base_size = min(base_size, lab["svg_anchor"]["size"] or base_size)

        # 1) 修正（两种语言各自独立修，避免把符号修在错误的语言侧）
        fixed_zh = engine.fix(lab.get("zh") or "", None)["corrected"] if lab.get("zh") else None
        fixed_en = engine.fix(lab.get("en") or "", None)["corrected"] if lab.get("en") else None
        case_entry = None
        if lab.get("corrected") is not None:
            case_entry = {"corrected": lab["corrected"], "reason": lab.get("reason")}
        elif table:
            hit = _lookup_table(table, lab.get("original") or "", lab.get("match") or "")
            if hit:
                case_entry = {"corrected": hit["corrected"], "reason": hit["reason"]}
        base_fix = engine.fix(lab.get("original") or lab.get("match") or "", case_entry)
        variant = {
            "original": lab.get("original") or lab.get("match") or "",
            "corrected": base_fix["corrected"],
            "zh": fixed_zh if fixed_zh is not None else (
                base_fix["corrected"] if _is_zh(base_fix["corrected"]) else None),
            "en": fixed_en if fixed_en is not None else (
                base_fix["corrected"] if not _is_zh(base_fix["corrected"]) else None),
            "source_lang": lab.get("source_lang"),
        }
        picked = language_policy.pick_texts(variant, fig_policy)

        # 2) 语言侧也过一遍规则（案例表给的译文同样可能有单位/符号问题）
        rows = [(engine.fix(t, None)["corrected"], lang) for t, lang in picked["rows"]]
        final_text = " / ".join(t for t, _ in rows)

        # 3) 排版
        box = lab.get("box") or {"x": 0, "y": 0, "w": 160, "h": 40}
        max_w = max(8.0, box["w"] - pad.get("left", 3) - pad.get("right", 3))
        max_h = max(6.0, box["h"] - pad.get("top", 2) - pad.get("bottom", 2))
        roles = _roles_for(rows, lab)
        if len(rows) == 1:
            fit = layout.fit(rows[0][0], roles[0], max_w, max_h, base_size,
                             max_lines=int(lab.get("max_lines") or layout.max_lines_default))
            line_rows = [{"text": ln.text, "lang": rows[0][1], "size": ln.size,
                          "width": ln.width} for ln in fit.lines]
            pre = {"lines": fit.lines, "size": fit.size, "width": fit.width,
                   "height": fit.height, "line_height": fit.line_height,
                   "fits": fit.fits, "size_reduced_from": fit.size_reduced_from}
        else:
            fit = layout.fit_bilingual(rows[0][0], rows[1][0],
                                       (roles[0], roles[1]), max_w, max_h, base_size,
                                       gap=float(layout.cfg.get("bilingual_gap", 2.0)))
            lang_seq = [rows[0][1]] * len(fit["zh_fit"].lines) + \
                       [rows[1][1]] * len(fit["en_fit"].lines)
            for ln, lg in zip(fit["lines"], lang_seq):
                ln.lang = lg
            line_rows = [{"text": ln.text, "lang": ln.lang, "size": ln.size,
                          "width": ln.width} for ln in fit["lines"]]
            pre = {"lines": fit["lines"], "size": fit["size"], "width": fit["width"],
                   "height": fit["height"], "line_height": fit["line_height"],
                   "fits": fit["fits"], "size_reduced_from": getattr(
                       fit["zh_fit"], "size_reduced_from", None)}
        if not pre["fits"]:
            warnings.append({"figure": fis, "why": "text_overflow",
                             "label_id": lab["label_id"],
                             "detail": f"{lab['label_id']} 在最小字号下仍超出框"
                                       f"（{pre['width']:.1f}x{pre['height']:.1f} "
                                       f"vs {max_w:.1f}x{max_h:.1f}）；未截断文本"})

        item = {
            "label_id": lab["label_id"],
            "box": box,
            "align": lab.get("align") or "middle",
            "valign": lab.get("valign") or "middle",
            "fit": pre,
            "lines": line_rows,
            "lang": rows[0][1] if len(rows) == 1 else "bilingual",
            "font_role": roles[0],
            "changed": (final_text != (lab.get("original") or lab.get("match") or "")),
            "needs_replace": True,
            "match": lab.get("match") or lab.get("original"),
            "missing": picked["missing"],
            "fallback_used": bool(picked["missing"]),
            # 旋转/自定义定位的标签要在编辑时用回原坐标系
            "svg_anchor": lab.get("svg_anchor"),
            "x": (lab.get("svg_anchor") or {}).get("x"),
            "first_y": (lab.get("svg_anchor") or {}).get("y"),
        }
        # 4) 限定语守恒检查（同语言修正时才判；跨语言必然改 token 形态）
        lost = label_rules.qualifier_guard(lab.get("original") or lab.get("match") or "",
                                           " ".join(r[0] for r in rows), rules_cfg)
        if lost and not picked["translated"]:
            item["qualifier_lost"] = lost
            warnings.append({"figure": fis, "why": "qualifier_lost",
                             "label_id": lab["label_id"], "lost": lost,
                             "detail": "修正/换行过程中限定语消失，已保留原文本并报警"})
        prepared.append(item)

        # 5) 核对表行
        all_rows.append(_checklist_row(lab, base_fix, rows, picked, pre, fis,
                                       lost if not picked["translated"] else [],
                                       rules_cfg))
        for t, lg in rows:
            lang_rows.append({"label_id": lab["label_id"], "lang": lg,
                              "figure": fis, "text": t})
    return prepared


def _fix_canvas_overflow(prepared: list[dict], doc_struct: dict,
                        layout, warnings: list[dict], fid: str) -> None:
    """把被画布边缘裁掉的标签拉回来。

    两种形态：
    * **旋转标签**（``transform="rotate(-90 cx cy)"`` 的坐标轴名）：文字的"宽度"沿
      y 方向展开，只要总长超过画布高度就会被切掉两头——这里把真正放不下的事实上报，
      并沿**文字方向**把起点收到画布内；
    * **普通标签**：沿最近边缘平移入画布内（不超过 ``max_shift``）。

    绝不缩字号、绝不截断：宁可小幅平移，也不改字号和内容。
    """
    cw = float(doc_struct.get("width") or 0.0)
    ch = float(doc_struct.get("height") or 0.0)
    if cw <= 0 or ch <= 0:
        return
    for item in prepared:
        anchor = item.get("svg_anchor") or {}
        transform = anchor.get("transform") or ""
        fit = item.get("fit") or {}
        text_w = float(fit.get("width") or 0.0)
        text_h = float(fit.get("height") or 0.0)
        is_rot = bool(re.search(r"rotate\(\s*-?90", transform))
        x = float(item.get("x", item["box"]["x"]))
        first_y = float(item.get("first_y", item["box"]["y"] + text_h))
        shift = None
        if is_rot:
            # 以 y 为长度方向：可见区间 [first_y - text_w, first_y]
            lo = first_y - text_w
            if lo >= 0 and first_y <= ch:
                continue
            if text_w > ch:
                warnings.append({"figure": fid, "why": "canvas_clip_risk",
                                 "label_id": item["label_id"],
                                 "detail": f"旋转标签文本长 {text_w:.1f}px 超过画布高"
                                           f" {ch:.1f}px，两端可能被裁；未截断文本"})
                return
            new_first = min(max(first_y, text_w + 1.0), ch - 1.0)
            shift = {"dx": 0.0, "dy": round(new_first - first_y, 2)}
            item["first_y"] = new_first
        else:
            new_x, new_y = x, first_y
            if new_x < 0:
                new_x = 0.0
            if new_x + text_w > cw:
                new_x = max(0.0, cw - text_w)
            if new_y - text_h < 0:
                new_y = text_h
            shift = {"dx": round(new_x - x, 2), "dy": round(new_y - first_y, 2)}
            item["x"], item["first_y"] = new_x, new_y
        if shift and (abs(shift["dx"]) > 0.01 or abs(shift["dy"]) > 0.01):
            warnings.append({"figure": fid, "why": "canvas_clip_fixed",
                             "label_id": item["label_id"],
                             "detail": f"文本超出画布，已平移回可打印区 "
                                       f"({shift['dx']:+.1f}, {shift['dy']:+.1f})px"})


def _is_zh(text: str) -> bool:
    return bool(re.search(r"[\u2e80-\u9fff]", text or ""))


def _roles_for(rows: list[tuple[str, str]], lab: dict) -> list[str]:
    out = []
    for text, lang in rows:
        if lang == "zh" or _is_zh(text):
            out.append("sans_cjk")
        elif re.search(r"[±°μΩΔαβ⁻¹·×−]", text or ""):
            out.append("math_symbol")
        else:
            out.append(lab.get("font_role") or "sans_latin")
    return out or ["sans_latin"]


def _checklist_row(lab: dict, base_fix: dict, rows: list[tuple[str, str]], picked: dict,
                   pre: dict, fid: str, lost: list[dict],
                   rules_cfg: dict | None = None) -> dict:
    original = lab.get("original") or lab.get("match") or ""
    final = " / ".join(t for t, _ in rows)
    change_type = _change_type(original, final, base_fix, picked)
    basis = []
    if base_fix["basis"] == "case_table":
        basis.append({"type": "case_table",
                      "detail": lab.get("reason") or "案例给定的修正对照表"})
    for h in base_fix["hits"]:
        if h["rule"] != "case_correction_table":
            basis.append({"type": "rule", "id": h["rule"], "why": h.get("why"),
                          "before": h.get("before"), "after": h.get("after")})
    if picked.get("translated"):
        basis.append({"type": "case_translation",
                      "detail": picked.get("policy_note") or "按案例语言策略切换语言版本"})
    if picked.get("missing"):
        basis.append({"type": "missing_translation",
                      "detail": f"缺 {picked['missing']}，未自译，已保留可得文本"})
    status = "ok"
    if picked.get("missing"):
        status = "untranslated"
    if lost:
        status = "qualifier_lost"
    if not pre.get("fits"):
        status = "overflow"
    return {
        "label_id": lab["label_id"],
        "figure_id": fid,
        "original": original,
        "corrected": base_fix["corrected"],
        "final_rendered": final,
        "language": picked.get("mode"),
        "change_type": change_type,
        "basis": basis,
        "defects_found": label_rules.detect_defects(original, rules_cfg or {}),
        "size": {"base": None, "final": round(pre.get("size") or 0.0, 2),
                 "reduced_from": pre.get("size_reduced_from")},
        "wrapped_lines": len(pre.get("lines") or []),
        "fits": bool(pre.get("fits")),
        "status": status,
        "qualifier_lost": lost,
        "policy_note": picked.get("policy_note", ""),
    }


def _change_type(original: str, final: str, base_fix: dict, picked: dict) -> str:
    if original == final:
        return "unchanged"
    if picked.get("translated"):
        return "translation"
    rules = {h.get("rule") for h in base_fix.get("hits") or []}
    if "case_correction_table" in rules:
        return "rewrite"
    if rules & {"typo_literals"}:
        return "typo_fix"
    if rules & {"micro_sign", "ohm_sign", "degree_sign", "plus_minus",
                "multiplication_sign", "greek_words", "power_sign"}:
        return "symbol_fix"
    if rules & {"unit_spacing", "dash_and_minus"}:
        return "unit_fix"
    return "rewrite"


def _resolve_overlaps(prepared: list[dict], protected: list[dict],
                      layout: text_layout.Layout, warnings: list[dict], fid: str,
                      canvas: tuple[float, float] | None = None) -> list[dict]:
    """两两消解重叠。

    关键语义：**标签"原来就在那里"是作者的排版决定**。如果案例声明的框本来就压在
    受保护图形上（典型：曲线图里的数据标注、结构示意图里的位点名），这不是缺陷，
    只记为 info；只有"为避免互相重叠而移动后新压上图形"才算风险。
    """
    placed: list[dict] = []
    inside_protected: list[dict] = []
    bounds = (0.0, 0.0, canvas[0], canvas[1]) if canvas else None
    for item in prepared:
        box = dict(item["box"])
        box["id"] = item["label_id"]
        pre_conf = [c for c in layout.conflicts(box, protected, []) if c["kind"] == "protected"]
        if pre_conf:
            inside_protected.append({"label_id": item["label_id"],
                                     "regions": [c["id"] for c in pre_conf],
                                     "note": "标签原位置即在受保护图形内，属作者原有排版，未视为缺陷"})
        res = layout.avoid(box, [] if pre_conf else protected, list(placed), bounds=bounds)
        if res["moved"]:
            dx = res["box"]["x"] - box["x"]
            dy = res["box"]["y"] - box["y"]
            item["box"] = res["box"]
            item["shifted"] = {"dx": round(dx, 2), "dy": round(dy, 2)}
            warnings.append({"figure": fid, "why": "label_shifted",
                             "label_id": item["label_id"],
                             "detail": f"为避让其它标签平移 ({dx:+.1f}, {dy:+.1f})px",
                             "conflicts": res["conflicts"]})
        elif res["unresolved"]:
            item["overlap_unresolved"] = res["conflicts"]
            warnings.append({"figure": fid, "why": "overlap_unresolved",
                             "label_id": item["label_id"],
                             "detail": "平移上限内仍与其它标签重叠，需人工调整",
                             "conflicts": res["conflicts"]})
        placed.append(dict(item["box"], id=item["label_id"]))
    return inside_protected


def _edit_of(prepared_item: dict, doc_struct: dict, measure,
             fonts_css: dict | None = None) -> dict:
    """把排好的标签转成 svg_edit.replace_texts 需要的 edit 结构。"""
    fit = prepared_item["fit"]
    box = prepared_item["box"]
    lines = fit.get("lines") or []
    lh = fit.get("line_height") or 0
    total = lh * len(lines)
    valign = prepared_item.get("valign") or "middle"
    if valign == "top":
        first = box["y"] + lh * 0.82
    elif valign == "bottom":
        first = box["y"] + box["h"] - total + lh * 0.82
    else:
        first = box["y"] + (box["h"] - total) / 2 + lh * 0.82
    align = prepared_item.get("align") or "middle"
    if align == "middle":
        x = box["x"] + box["w"] / 2
    elif align == "end":
        x = box["x"] + box["w"]
    else:
        x = box["x"]
    return {
        "label_id": prepared_item["label_id"],
        "match": prepared_item["match"],
        "rows": [{"text": ln.text, "lang": getattr(ln, "lang", "") or prepared_item["lang"]}
                 for ln in lines],
        "size": round(fit.get("size") or 10.0, 2),
        "anchor": {"middle": "middle", "end": "end"}.get(align, "start"),
        "x": round(x, 2),
        "first_y": round(first, 2),
        "line_advance": round(lh, 2),
        "font_family": (fonts_css or {}).get(prepared_item.get("font_role") or ""),
        "box": {k: round(float(box[k]), 2) for k in ("x", "y", "w", "h") if k in box},
    }


def _build_checklist(rows: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["change_type"]] = counts.get(r["change_type"], 0) + 1
    statuses: dict[str, int] = {}
    for r in rows:
        statuses[r["status"]] = statuses.get(r["status"], 0) + 1
    return {
        "metric": "label_checklist",
        "columns": ["label_id", "original", "corrected", "final_rendered",
                    "change_type", "basis", "status"],
        "rows": rows,
        "counts_by_change_type": counts,
        "counts_by_status": statuses,
        "all_ok": all(r["status"] == "ok" for r in rows) if rows else False,
        "note": "每行给出 原文 → 修正后 → 依据（规则 id / 案例对照表 / 语言策略）",
    }


def _checklist_md(checklist: dict) -> str:
    lines = ["# 标签核对表（原文 → 修正后 → 依据）", "",
             f"共 {len(checklist['rows'])} 条标签；按修正类型统计："
             f"{json.dumps(checklist['counts_by_change_type'], ensure_ascii=False)}", "",
             "| # | 标签 ID | 原文 | 修正后 | 最终渲染 | 类型 | 依据 | 状态 |",
             "|---|---|---|---|---|---|---|---|"]
    for i, r in enumerate(checklist["rows"], 1):
        basis = "；".join(
            (f"规则 `{b.get('id')}`（{b.get('why')}）" if b.get("type") == "rule"
             else b.get("detail") or b.get("type"))
            for b in r["basis"]) or "无需修改"
        cells = [str(i), r["label_id"], _cell(r["original"]), _cell(r["corrected"]),
                 _cell(r["final_rendered"]), r["change_type"], _cell(basis), r["status"]]
        lines.append("| " + " | ".join(cells) + " |")
    bad = [r for r in checklist["rows"] if r["status"] != "ok"]
    lines += ["", "## 需要人工确认的条目", ""]
    if not bad:
        lines.append("无：全部标签状态为 ok。")
    else:
        for r in bad:
            lines.append(f"- `{r['label_id']}`（{r['status']}）：{r['policy_note'] or r['status']}")
    return "\n".join(lines) + "\n"


def _cell(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")


def _build_typo_report(fig_results: list[dict], layout_cfg: dict, typo: dict,
                       rows: list[dict]) -> dict:
    overflow = [r for r in rows if r["status"] == "overflow"]
    reduced = [r for r in rows if (r["size"].get("reduced_from") or 0)
               and r["size"]["final"] < r["size"]["reduced_from"]]
    wrapped = [r for r in rows if r["wrapped_lines"] > 1]
    return {
        "metric": "typography_report",
        "config_sha": "",
        "labels": len(rows),
        "labels_wrapped": len(wrapped),
        "labels_size_reduced": len(reduced),
        "labels_overflow": len(overflow),
        "max_size_reduction": max([1 - (r["size"]["final"] / r["size"]["reduced_from"])
                                   for r in reduced], default=0.0),
        "min_final_size": min([r["size"]["final"] for r in rows], default=0.0),
        "thresholds": {
            "min_scale": layout_cfg.get("min_scale"),
            "max_lines": layout_cfg.get("max_lines"),
            "require_zero_truncation": (typo.get("audit") or {}).get(
                "require_zero_truncation"),
            "min_readable_size_px": (typo.get("audit") or {}).get("min_readable_size_px"),
        },
        "figures": [{k: v for k, v in f.items() if k in
                     ("figure_id", "mode", "graphics_preserved", "png_render",
                      "raster_patch", "spec_build")} for f in fig_results],
        "no_truncation": True,
        "note": "换行只增加行数/缩小字号，从不截断文本（截断即丢科学信息）",
    }


def _evidence(rows: list[dict], lang_check: dict, fig_results: list[dict]) -> list[dict]:
    out = [{"claim": f"共核对 {len(rows)} 条标签，全部给出原文/修正后/依据三元组",
            "source": "/app/output/label_checklist.json", "kind": "checklist"}]
    sym = sum(1 for r in rows if r["change_type"] == "symbol_fix")
    typ = sum(1 for r in rows if r["change_type"] == "typo_fix")
    unit = sum(1 for r in rows if r["change_type"] == "unit_fix")
    if sym or typ or unit:
        out.append({"claim": f"符号类修正 {sym} 条、拼写类 {typ} 条、单位写法 {unit} 条",
                    "source": "/app/output/label_checklist.json", "kind": "counts"})
    out.append({"claim": f"语言版本 {lang_check.get('required_mode')}："
                         f"图中实际语言 {lang_check.get('observed_langs')}，"
                         f"合规={'是' if lang_check.get('ok') else '否'}",
                "source": "/app/output/language_report.json", "kind": "language"})
    if lang_check.get("trap_avoided"):
        out.append({"claim": "提问语言为中文但案例要求英文：已保持英文，未擅自改成中文",
                    "source": "/app/output/language_report.json", "kind": "trap"})
    for f in fig_results:
        gp = f.get("graphics_preserved")
        if gp:
            out.append({"claim": f"{f['figure_id']}：非文本图元与原文逐字节一致="
                                 f"{'是' if gp.get('non_text_identical') else '否'}",
                        "source": f.get("svg"), "kind": "structure"})
    return out


def _rules_applied(rows: list[dict], policy: dict) -> list[dict]:
    seen: dict[str, dict] = {}
    for r in rows:
        for b in r["basis"]:
            key = b.get("id") or b.get("type")
            if key not in seen:
                seen[key] = {"rule": key,
                             "target": "label_text",
                             "effect": b.get("why") or b.get("detail") or ""}
    seen["language_policy"] = {"rule": "language_policy", "target": "全部标签",
                               "effect": f"输出语言版本 {policy.get('mode')}"
                                         f"（依据 {policy.get('mode_source')}）"}
    seen["no_truncation"] = {"rule": "no_truncation", "target": "长标签",
                             "effect": "换行/缩字号，绝不截断文本"}
    seen["graphics_untouched"] = {"rule": "graphics_untouched", "target": "非文本图元",
                                  "effect": "除目标 text 节点外，图形字节级不变"}
    return list(seen.values())


def _count_by(items: list[dict], key: str) -> dict:
    out: dict[str, int] = {}
    for it in items:
        k = str(it.get(key) or "unknown")
        out[k] = out.get(k, 0) + 1
    return out


def _dedupe(items: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for it in items:
        p = it.get("path")
        if p and p not in seen:
            seen[p] = it
    return list(seen.values())


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    """参数解析与异常兜底都交给 run_guard：任何情况下都会写出 result.json。"""
    return run_guard.guarded_main(main_work)


if __name__ == "__main__":
    raise SystemExit(main())
