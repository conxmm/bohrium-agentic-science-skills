"""整册审计：溢出 / 字号阶梯 / 长标题 / 图表比例 / 一致性 / 引用对账。

所有结论都来自**真实读取 pptx 内容后计算**，不是声明。
每条检查返回 pass/fail + 具体页号 + 复算用的中间量，供他人独立复核。
"""

from __future__ import annotations

import re

from . import metrics

EMU_PER_PT = 12700
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _pt(v) -> float:
    return round(float(v or 0) / EMU_PER_PT, 1)


def _iter_text_shapes(slide):
    for sh in slide.shapes:
        if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
            yield sh


def check_text_overflow(pptx_path, font_env=None) -> dict:
    """逐形状估算文字高度 vs 形状高度，标出溢出形状与溢出量。"""
    from pptx import Presentation

    if font_env is None:
        font_env = metrics.discover_fonts()
    prs = Presentation(str(pptx_path))
    rows, bad = [], []
    for si, slide in enumerate(prs.slides, start=1):
        for sh in _iter_text_shapes(slide):
            tf = sh.text_frame
            paras = []
            for p in tf.paragraphs:
                text = "".join(r.text for r in p.runs) if p.runs else (p.text or "")
                if not text.strip():
                    continue
                size = None
                for r in p.runs:
                    if r.font.size is not None:
                        size = r.font.size.pt
                        break
                if size is None:
                    # 未显式设字号 → 继承母版；按档位中位估（能在 uncertainty 里说明）
                    size = 20.0
                paras.append({"text": text, "size_pt": size,
                              "level": int(p.level or 0), "bullet": False})
            if not paras:
                continue
            avail_w = max(20.0, _pt(sh.width) - 0.2 * 72)
            avail_h = max(12.0, _pt(sh.height) - 0.1 * 72)
            est = metrics.estimate_block_height_pt(paras, avail_w, font_env.cjk_path)
            over = round(est["height_pt"] - avail_h, 1)
            rec = {"slide": si, "shape": sh.name,
                   "box_pt": [_pt(sh.width), _pt(sh.height)],
                   "text_height_pt": round(est["height_pt"], 1),
                   "available_pt": round(avail_h, 1),
                   "over_by_pt": over, "lines": est["line_count"]}
            rows.append(rec)
            if over > 1.0:
                bad.append(rec)
    return {
        "checked_shapes": len(rows),
        "overflow_count": len(bad),
        "pass": len(bad) == 0,
        "overflowing": bad,
        "precision": metrics.estimate_precision(font_env),
    }


def check_font_ladder(pptx_path, ladder: list[float], tolerance_pt: float = 0.6) -> dict:
    """页面上出现的所有字号必须落在阶梯里（容差 0.6pt），否则判为"随意取字号"。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    allowed = [float(x) for x in ladder]
    seen: dict[float, list] = {}
    off = []
    for si, slide in enumerate(prs.slides, start=1):
        for sh in _iter_text_shapes(slide):
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    if r.font.size is None:
                        continue
                    v = round(r.font.size.pt, 1)
                    seen.setdefault(v, [])
                    if len(seen[v]) < 40:
                        seen[v].append(si)
                    if not any(abs(v - a) <= tolerance_pt for a in allowed):
                        off.append({"slide": si, "size_pt": v,
                                    "shape": sh.name, "text": (r.text or "")[:40]})
    return {
        "ladder": allowed,
        "sizes_used": sorted(seen.keys()),
        "violations": off[:60],
        "violation_count": len(off),
        "pass": len(off) == 0,
    }


def check_long_titles(pptx_path, max_chars: int = 46, font_env=None) -> dict:
    """标题占位符：字符数超限 或 需要 >2 行 → 判为"长标题未处理"。"""
    from pptx import Presentation

    if font_env is None:
        font_env = metrics.discover_fonts()
    prs = Presentation(str(pptx_path))
    rows, bad = [], []
    for si, slide in enumerate(prs.slides, start=1):
        for ph in slide.placeholders:
            tname = getattr(ph.placeholder_format.type, "name", "")
            if "TITLE" not in tname:
                continue
            text = ph.text_frame.text.strip()
            if not text:
                continue
            size = 34.0
            for p in ph.text_frame.paragraphs:
                for r in p.runs:
                    if r.font.size is not None:
                        size = r.font.size.pt
                        break
            avail_w = max(20.0, _pt(ph.width) - 0.2 * 72)
            lines = metrics.wrap_lines(text, size, avail_w, font_env.cjk_path)
            rec = {"slide": si, "chars": len(text), "lines": len(lines),
                   "title": text[:70], "font_pt": size}
            rows.append(rec)
            if len(text) > max_chars * 2 or len(lines) > 2:
                bad.append(rec)
    return {"titles": rows, "over_limit": bad, "pass": len(bad) == 0,
            "max_chars_rule": max_chars}


def check_picture_aspect(pptx_path, tolerance: float = 0.02) -> dict:
    """图片是否被拉伸变形：用 shape 宽高比 vs 原图宽高比。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    rows, bad = [], []
    for si, slide in enumerate(prs.slides, start=1):
        for sh in slide.shapes:
            if getattr(sh, "shape_type", None) is None:
                continue
            try:
                if sh.shape_type != 13:  # PICTURE
                    continue
            except Exception:
                continue
            try:
                iw, ih = sh.image.size
            except Exception:
                continue
            if not iw or not ih:
                continue
            box_ar = (sh.width or 1) / (sh.height or 1)
            img_ar = iw / ih
            # 扣掉 crop
            try:
                cw = 1.0 - (sh.crop_left + sh.crop_right)
                chh = 1.0 - (sh.crop_top + sh.crop_bottom)
                img_ar = (iw * cw) / (ih * chh) if chh else img_ar
            except Exception:
                pass
            rel = abs(box_ar - img_ar) / max(1e-6, img_ar)
            rec = {"slide": si, "shape": sh.name, "image_px": [iw, ih],
                   "box_ar": round(box_ar, 4), "image_ar": round(img_ar, 4),
                   "relative_distortion": round(rel, 4),
                   "cropped": bool(getattr(sh, "crop_left", 0) or getattr(sh, "crop_right", 0)
                                   or getattr(sh, "crop_top", 0) or getattr(sh, "crop_bottom", 0))}
            rows.append(rec)
            if rel > tolerance:
                bad.append(rec)
    return {"pictures": rows, "distorted": bad, "pass": len(bad) == 0,
            "tolerance": tolerance}


def check_layout_consistency(pptx_path) -> dict:
    """跨页一致：标题占位符位置是否全册一致；正文字号是否只有少数档位。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    title_boxes: dict[tuple, list] = {}
    layout_used: dict[str, int] = {}
    for si, slide in enumerate(prs.slides, start=1):
        layout_used[slide.slide_layout.name] = layout_used.get(slide.slide_layout.name, 0) + 1
        for ph in slide.placeholders:
            tname = getattr(ph.placeholder_format.type, "name", "")
            if "TITLE" in tname:
                key = (_pt(ph.left), _pt(ph.top), _pt(ph.width), _pt(ph.height))
                title_boxes.setdefault(key, []).append(si)
                break
    # 允许两类标题位置（封面/章节页居中 + 内容页左上），超过 3 类判为不一致
    return {
        "distinct_title_boxes": len(title_boxes),
        "title_boxes": [{"box": list(k), "slides": v} for k, v in title_boxes.items()],
        "layouts_used": layout_used,
        "distinct_layouts": len(layout_used),
        "pass": len(title_boxes) <= 3,
    }


def check_citation_refs(pptx_path, known_labels: list[str]) -> dict:
    """页面里出现的图/表编号必须都在论文里真实存在（防"引用不存在的图"）。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    known = {re.sub(r"[^0-9a-z]", "", l.lower()) for l in known_labels if l}
    found = {}
    for si, slide in enumerate(prs.slides, start=1):
        texts = []
        for sh in slide.shapes:
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                texts.append(sh.text_frame.text)
        blob = " ".join(texts)
        for m in re.finditer(r"(Fig(?:ure)?\.?|图|Table|表)\s*([0-9]+[a-zA-Z]?)", blob):
            label = re.sub(r"[^0-9a-z]", "", (m.group(1) + m.group(2)).lower())
            num = re.sub(r"[^0-9a-z]", "", m.group(2).lower())
            found.setdefault(label, {"slides": set(), "raw": m.group(0)})
            found[label]["slides"].add(si)
    unexplained = []
    for label, rec in found.items():
        num = re.sub(r"[^0-9a-z]", "", rec["raw"].lower().replace("figure", "").replace("fig", "")
                     .replace("table", "").replace("图", "").replace("表", ""))
        if not any(num == k or k.endswith(num) for k in known):
            unexplained.append({"label": rec["raw"], "slides": sorted(rec["slides"])})
    return {
        "citations_found": [{"label": r["raw"], "slides": sorted(r["slides"])}
                            for r in found.values()],
        "known_source_labels": sorted(known_labels),
        "unresolved": unexplained,
        "pass": len(unexplained) == 0,
    }


def check_slide_count(pptx_path, budget: int | None) -> dict:
    from pptx import Presentation

    n = len(Presentation(str(pptx_path)).slides)
    ok = True if budget is None else n <= budget
    return {"slides": n, "budget": budget, "pass": ok,
            "over_by": 0 if ok or budget is None else n - budget}


def check_empty_text(pptx_path) -> dict:
    """空文本占位符（!= 空页面）会被渲染成一堆 "Click to add text"，判为不合格。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    empties = []
    for si, slide in enumerate(prs.slides, start=1):
        for ph in slide.placeholders:
            tname = getattr(ph.placeholder_format.type, "name", "")
            if tname in ("SLIDE_NUMBER", "FOOTER", "DATE"):
                continue
            if not ph.has_text_frame:
                continue
            if not ph.text_frame.text.strip():
                empties.append({"slide": si, "idx": ph.placeholder_format.idx, "type": tname})
    return {"empty_placeholders": empties, "count": len(empties), "pass": len(empties) == 0}


def run_all(pptx_path, *, spec, known_labels: list[str] | None = None,
            slide_budget: int | None = None, font_env=None) -> dict:
    """跑全部检查，返回可直接进 result.json 的审计块。"""
    if font_env is None:
        font_env = metrics.discover_fonts()
    ladder = spec.FONT_LADDER["size_pt"]
    out = {
        "text_overflow": check_text_overflow(pptx_path, font_env),
        "font_ladder": check_font_ladder(pptx_path, ladder),
        "long_titles": check_long_titles(pptx_path,
                                         spec.CAPACITY["max_title_chars"], font_env),
        "picture_aspect": check_picture_aspect(pptx_path),
        "layout_consistency": check_layout_consistency(pptx_path),
        "empty_text": check_empty_text(pptx_path),
        "slide_count": check_slide_count(pptx_path, slide_budget),
    }
    if known_labels:
        out["citation_refs"] = check_citation_refs(pptx_path, known_labels)
    out["summary"] = {
        "checks": len([k for k in out if k != "summary"]),
        "failed_checks": [k for k, v in out.items()
                          if isinstance(v, dict) and v.get("pass") is False],
    }
    out["summary"]["all_pass"] = not out["summary"]["failed_checks"]
    return out
