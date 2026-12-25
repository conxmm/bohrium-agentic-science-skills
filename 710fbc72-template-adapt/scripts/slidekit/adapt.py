"""把任意演示稿适配到本模板：换母版、换版式、收敛字号阶梯、统一字体。

这个技能的核心主张是"模板适配**不改内容语义**"：只动结构与格式，
文字一字不改、数字一个不动、图一像素不重画。所以本模块的每条规则都围绕
"哪些是允许改的"来设计：

允许改（结构 / 格式）：
  - 页面所挂的 layout（映射到本模板 9 个版式之一）
  - 占位符归属与几何（按版式的靶框重排）
  - 字号（收进阶梯）、字体（换成模板主题字体）、颜色（套模板 palette）
  - 页脚与页码的位置

禁止改（内容语义）：
  - 正文文字、标题文字、数字、单位、图注、引用
  - 图片内容（只允许等比缩放，绝不拉伸/裁切/重绘）

因此每个被适配的页面都产出一条 `change_record`，明确写出"动了什么、
没动什么"，并且适配结束后用 `verify_semantics()` 逐页比对文本指纹：
文字只要变了，就以 `content_preserved=False` 报出来。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Pt

EMU_PER_PT = 12700


# =====================================================================
# 内容指纹：判断"有没有改到语义"
# =====================================================================

def text_fingerprint(slide) -> dict:
    """抽取一页的"语义指纹"：全部文字 + 数字 + 图像摘要。

    允许改变的是排版，所以这里只收**内容**，不收位置/字号/颜色。
    数字单独抽一份，便于"结构变了但数字走样"这种情况能被单独发现。
    """
    import re

    texts, numbers, images = [], [], []
    for sh in slide.shapes:
        if getattr(sh, "has_text_frame", False):
            for p in sh.text_frame.paragraphs:
                t = p.text
                if t.strip():
                    texts.append(t.strip())
        try:
            if sh.image is not None:
                images.append(hashlib.sha256(sh.image.blob).hexdigest()[:16])
        except Exception:
            continue
    joined = "\n".join(texts)
    numbers = sorted(set(re.findall(
        r"[-+]?\d[\d,]*\.?\d*\s*(?:%|ms|s|min|h|MB|GB|KB|jobs/min|x|×)?", joined)))
    return {
        "text_count": len(texts),
        "text_chars": sum(len(t) for t in texts),
        "text_sha": hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16],
        "numbers": numbers,
        "image_hashes": images,
        "texts": texts,
    }


def verify_semantics(before: list[dict], after: list[dict]) -> dict:
    """逐页比对语义指纹：文字集合必须完全一致，图片必须一致。"""
    rows = []
    all_ok = True
    for i in range(max(len(before), len(after))):
        b = before[i] if i < len(before) else None
        a = after[i] if i < len(after) else None
        if b is None or a is None:
            rows.append({"slide": i + 1, "ok": False,
                         "why": "页数不一致（适配过程中增删了页）"})
            all_ok = False
            continue
        same_text = (b["text_sha"] == a["text_sha"])
        same_nums = (b["numbers"] == a["numbers"])
        same_imgs = (sorted(b["image_hashes"]) == sorted(a["image_hashes"]))
        ok = same_text and same_nums and same_imgs
        all_ok = all_ok and ok
        rows.append({
            "slide": i + 1, "ok": ok,
            "text_unchanged": same_text,
            "numbers_unchanged": same_nums,
            "images_unchanged": same_imgs,
            "text_chars": [b["text_chars"], a["text_chars"]],
            "numbers_only_before": [n for n in b["numbers"] if n not in a["numbers"]],
            "numbers_only_after": [n for n in a["numbers"] if n not in b["numbers"]],
        })
    return {"all_content_preserved": all_ok, "slides": rows}


# =====================================================================
# 角色判定：这一页是什么类型的页
# =====================================================================

def classify_slide(slide, index: int, total: int) -> dict:
    """判定一页的内容角色，用来决定它该套哪个版式。

    判定依据只看**内容形态**（有没有图、有几栏、是不是首末页），
    不做语义猜测 —— 猜错版式比套错版式更容易毁掉一页。
    """
    texts, n_images, n_tables = [], 0, 0
    for sh in slide.shapes:
        if getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip():
            texts.append(sh.text_frame.text.strip())
        try:
            if sh.image is not None:
                n_images += 1
        except Exception:
            pass
        if getattr(sh, "has_table", False):
            n_tables += 1

    title = ""
    try:
        if slide.shapes.title is not None:
            title = slide.shapes.title.text_frame.text.strip()
    except Exception:
        pass
    # 源稿常常把标题画成裸文本框（不在占位符里）——只看占位符会得到空标题，
    # 于是封面/论点页搬过去就只剩正文。这里补一条启发式：
    # 字号最大的那个文字块，若足够短，就当作标题。
    if not title and texts:
        best, best_size = "", -1.0
        for sh in slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            txt = sh.text_frame.text.strip()
            if not txt:
                continue
            sizes = [r.font.size.pt for p in sh.text_frame.paragraphs
                     for r in p.runs if r.font.size is not None]
            mx = max(sizes) if sizes else 0.0
            if mx > best_size and len(txt) <= 120:
                best, best_size = txt, mx
        if best and best_size >= 20:
            title = best

    body_shapes = max(0, len(texts) - (1 if title else 0))
    if index == 1:
        role, why = "cover", "第 1 页按封面处理"
    elif index == total:
        role, why = "takeaway", "最后一页按结论处理"
    elif n_tables:
        role, why = "table", f"页内有 {n_tables} 个表格"
    elif n_images and body_shapes <= 1:
        role, why = "full_figure", f"页内有 {n_images} 张图且文字块 ≤1，图应占满版心"
    elif n_images:
        role, why = "claim_figure", f"页内有 {n_images} 张图且另有文字块"
    elif body_shapes >= 3:
        role, why = "two_column", f"有 {body_shapes} 个并列文字块，按分栏处理"
    else:
        role, why = "claim", f"单一论点页（文字块 {body_shapes}）"
    return {"slide": index, "role": role, "why": why,
            "title": title, "text_blocks": len(texts),
            "images": n_images, "tables": n_tables}


#: 内容角色 → 本模板版式
ROLE_TO_LAYOUT = {
    "cover": "Cover",
    "claim": "Claim",
    "two_column": "TwoColumn",
    "full_figure": "FullFigure",
    "claim_figure": "ClaimFigure",
    "table": "Table",
    "takeaway": "Takeaway",
    "section": "Section",
}


# =====================================================================
# 字号收敛
# =====================================================================

def snap_to_ladder(sizes_in_use: list[float], ladder: list[float]) -> dict:
    """把一组字号映射到最近的阶梯档，返回映射表与"改动量"。

    为什么必须做：换模板后最刺眼的不是颜色，是字号不齐 ——
    同一层级的标题在不同页上是 27pt / 28pt / 30pt，一眼看出是拼出来的。
    """
    ladder = sorted({float(x) for x in ladder})
    mapping = {}
    total_delta = 0.0
    for s in sorted(set(float(x) for x in sizes_in_use)):
        best = min(ladder, key=lambda x: (abs(x - s), x))
        mapping[s] = best
        total_delta += abs(best - s)
    return {"mapping": {str(k): v for k, v in mapping.items()},
            "ladder": ladder,
            "distinct_before": len(mapping),
            "total_delta_pt": round(total_delta, 1),
            "note": "只改字号，不改文字；同一档位在整册内保持一致"}


def apply_ladder(prs, ladder: list[float]) -> dict:
    """就地收敛所有 run 的字号到阶梯。"""
    mapping = snap_to_ladder(
        [r.font.size.pt for s in prs.slides for sh in s.shapes
         if getattr(sh, "has_text_frame", False)
         for p in sh.text_frame.paragraphs for r in p.runs
         if r.font.size is not None], ladder)
    m = {float(k): v for k, v in mapping["mapping"].items()}
    changed = 0
    for slide in prs.slides:
        for sh in slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    if r.font.size is None:
                        continue
                    new = m.get(round(r.font.size.pt, 2))
                    if new is not None and abs(new - r.font.size.pt) > 0.05:
                        r.font.size = Pt(new)
                        changed += 1
    mapping["runs_changed"] = changed
    return mapping


def unify_theme_fonts(prs, spec) -> dict:
    """把每处显式字体名换成本模板的主题字体（正文 minor / 标题 major）。

    注意：`is_title` 判断不能只比 `slide.shapes.title` —— 搬运后的页面上
    既有占位符标题、也有裸文本框，漏判会让字体换不干净。
    """
    latin_minor = spec.FONT_PAIR.get("latin_minor") or "Calibri"
    latin_major = spec.FONT_PAIR.get("latin_major") or latin_minor
    cjk = spec.FONT_PAIR.get("cjk_minor") or "Microsoft YaHei"
    distinct = (frozenset((latin_major, latin_minor, cjk)))

    def is_title_ph(sh) -> bool:
        try:
            tname = getattr(sh.placeholder_format.type, "name", "")
            if "TITLE" in tname:
                return True
        except Exception:
            pass
        return False

    changed, seen = 0, {}
    for slide in prs.slides:
        for sh in slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            want = latin_major if is_title_ph(sh) else latin_minor
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    prev = r.font.name
                    if prev is None or prev in distinct:
                        continue
                    seen[prev] = seen.get(prev, 0) + 1
                    r.font.name = want
                    changed += 1
    return {"runs_refonted": changed,
            "old_fonts_seen": seen,
            "target": {"latin_major": latin_major, "latin_minor": latin_minor,
                       "cjk": cjk}}


def unify_ink_colors(prs, spec) -> dict:
    """把"看起来是深灰但其实每页不一样"的正文色统一成模板 ink 色。"""
    ink = (spec.PALETTE.get("ink") or "#16213A").lstrip("#").upper()
    changed = 0
    tints = {}
    for slide in prs.slides:
        for sh in slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    try:
                        rgb = r.font.color.rgb
                    except Exception:
                        continue
                    if rgb is None:
                        continue
                    hexv = str(rgb).upper()
                    if hexv == ink:
                        continue
                    # 只统一"接近黑色但不等"的正文色，保留强调色/配角
                    try:
                        rv, gv, bv = (int(hexv[i:i + 2], 16) for i in (0, 2, 4))
                        if max(rv, gv, bv) <= 100:
                            tints[hexv] = tints.get(hexv, 0) + 1
                            r.font.color.rgb = RGBColor.from_string(ink)
                            changed += 1
                    except Exception:
                        continue
    return {"runs_recolored": changed, "old_dark_tints": tints, "ink": "#" + ink}


# =====================================================================
# 主流程
# =====================================================================

@dataclass
class AdaptResult:
    slides: list = field(default_factory=list)
    layout_map: dict = field(default_factory=dict)
    fonts: dict = field(default_factory=dict)
    ladder: dict = field(default_factory=dict)
    colors: dict = field(default_factory=dict)
    footers: dict = field(default_factory=dict)
    source_formatting: dict = field(default_factory=dict)
    semantics: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)


def adapt_deck(src_pptx, dst_pptx, spec, template_pptx=None, *,
               do_fonts: bool = True, do_ladder: bool = True,
               do_colors: bool = True, deck_title: str = "") -> AdaptResult:
    """把 src_pptx 适配到本模板并写到 dst_pptx。

    实现方式（诚实说明）：以"自己生成的模板 pptx"为起点重建，
    逐页把源稿的内容**搬运**到目标版式的占位符里 —— 而不是在原文件上
    改 layout 引用（python-pptx 不支持把已有 slide 换到另一个 layout，
    硬改 XML 关系容易产出打不开的文件）。
    搬运只搬内容，不搬格式；版式与几何一律来自模板。
    """
    from pptx.util import Emu

    from . import deckbuild, master

    src = Presentation(str(src_pptx))
    res = AdaptResult()

    # 基线指纹（搬运前）
    before = [text_fingerprint(s) for s in src.slides]
    # 源稿"写死的格式"有多少 —— 适配效果的分母
    res.source_formatting = audit_explicit_formatting(
        src, [float(x) for x in spec.FONT_LADDER["size_pt"]])
    plans = [classify_slide(s, i + 1, len(src.slides))
             for i, s in enumerate(src.slides)]

    # 模板副本作为输出基座
    import deck_spec as _spec_mod  # noqa: F401  (类型提示用)

    tpl = master.build_master_deck(spec)
    layout_index = master.index_template(tpl)
    by_name = {l["name"]: l for l in layout_index["layouts"]}

    # 搬完后把模板自带的空 slide 全摘掉，只留搬运出来的页
    base_slide_ids = [s.slide_id for s in tpl.slides]

    for i, plan in enumerate(plans):
        s_slide = src.slides[i]
        want_layout = ROLE_TO_LAYOUT.get(plan["role"], "Claim")
        cand = by_name.get(want_layout) or by_name.get("Claim")
        new_slide = tpl.slides.add_slide(
            tpl.slide_masters[0].slide_layouts[cand["index"]])

        moved = []
        # 标题 → 版式标题占位符
        title_text = plan["title"]
        spilled = []
        # 副标题（封面/章节页的说明行）需要在循环前声明，供下面搬移使用
        body_ph_idx = next((p["idx"] for p in cand["placeholders"]
                            if p["role"] == "body"), None)
        sub_ph_idx = next((p["idx"] for p in cand["placeholders"]
                           if p["role"] == "subtitle"), None)
        body_lines, sub_lines = [], []
        if title_text:
            tp = new_slide.shapes.title
            if tp is not None:
                tp.text_frame.text = title_text
                _downgrade_title(tp, spec)
                moved.append({"to": "title", "chars": len(title_text)})
                res.warnings.append(
                    f"第 {i+1} 页标题取自裸文本框（源稿未用标题占位符），"
                    f"已搬入模板标题槽")

        # 正文文字块 → 正文占位符
        for sh in s_slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            t = sh.text_frame.text.strip()
            if not t or t == title_text:
                continue
            # 封面/章节页：副标题槽存在、且这页没有正文槽时，
            # 除标题外的文字都进副标题槽（源稿的说明行常是裸文本框，
            # 不能靠 placeholder_format.type 判断）。
            use_sub = (sub_ph_idx is not None
                       and body_ph_idx is None
                       and plan["role"] in ("cover", "section", "takeaway"))
            target = sub_lines if use_sub else body_lines
            for p in sh.text_frame.paragraphs:
                if p.text.strip():
                    target.append(p.text.strip())

        if sub_lines and sub_ph_idx is not None:
            ph = new_slide.placeholders[sub_ph_idx]
            ph.text_frame.text = " / ".join(sub_lines)
            for p in ph.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(spec.FONT_LADDER["size_pt"][3])
            moved.append({"to": "subtitle", "paras": len(sub_lines)})

        # 没有任何正文槽位可用时，仍要把文字搬到页面上（不能静默丢内容）。
        # 注意：这里必须真的画出来 —— 早先版本只把文字记进 spilled_text
        # 却不出现在 pptx 里，等于悄悄丢掉内容（语义校验当场抓到）。
        if body_lines:
            ph = new_slide.placeholders[body_ph_idx] if body_ph_idx is not None else None
            if ph is not None:
                deckbuild.fill_text_frame(
                    ph.text_frame,
                    [{"text": t, "level": 0, "bullet": True} for t in body_lines],
                    spec.FONT_LADDER["size_pt"], _font_env())
                moved.append({"to": "body", "paragraphs": len(body_lines)})
            else:
                _spill_text(new_slide, body_lines, spec, cand)
                spilled = body_lines
                moved.append({"to": "body (textbox fallback)",
                              "paragraphs": len(body_lines)})
                res.warnings.append(
                    f"第 {i+1} 页版式 {cand['name']} 无正文槽位，"
                    f"{len(body_lines)} 段文字以版心文本框承载（内容未丢）")

        # 图片 → 图槽（等比缩放，绝不拉伸）
        fig_ph_idx = next((p["idx"] for p in cand["placeholders"]
                           if p["role"] == "figure"), None)
        import io

        for sh in s_slide.shapes:
            try:
                blob = sh.image.blob
                iw, ih = sh.image.size
            except Exception:
                continue
            if fig_ph_idx is not None:
                ph = new_slide.placeholders[fig_ph_idx]
                # 关键：先把槽位几何抄下来 —— insert_picture 之后该占位符会
                # 变成图片形状，`ph.width/height/left/top` 会取不到值
                # （pptx 的 _InheritsDimensions 在 spPr 无 xfrm 时报 None）。
                box = {"left": ph.left, "top": ph.top,
                       "width": ph.width, "height": ph.height}
                if any(v is None for v in box.values()):
                    # 版式未显式给出尺寸时，退回 spec 里的靶框
                    spec_box = next((p["box"] for p in cand["placeholders"]
                                     if p["idx"] == fig_ph_idx), None)
                    if spec_box:
                        box = {
                            "left": int(spec_box["x"] * EMU_PER_PT),
                            "top": int(spec_box["y"] * EMU_PER_PT),
                            "width": int(spec_box["w"] * EMU_PER_PT),
                            "height": int(spec_box["h"] * EMU_PER_PT),
                        }
                pic = ph.insert_picture(io.BytesIO(blob))
                s = min(box["width"] / iw, box["height"] / ih)
                pic.width, pic.height = int(iw * s), int(ih * s)
                pic.left = int(box["left"] + (box["width"] - pic.width) / 2)
                pic.top = int(box["top"] + (box["height"] - pic.height) / 2)
                moved.append({"to": "figure", "placeholder": fig_ph_idx,
                              "px": [iw, ih], "aspect_preserved": True})
            else:
                # 版式无图槽：按版心等比放置并记录降级
                avail_w = int((spec.CANVAS["width_pt"] - 2 * spec.MARGINS["left_pt"])
                              * EMU_PER_PT)
                avail_h = int((spec.CANVAS["height_pt"] - 200) * EMU_PER_PT)
                s = min(avail_w / iw, avail_h / ih)
                w, h = int(iw * s), int(ih * s)
                new_slide.shapes.add_picture(
                    io.BytesIO(blob),
                    int((spec.CANVAS["width_pt"] * EMU_PER_PT - w) / 2),
                    int(110 * EMU_PER_PT), w, h)
                moved.append({"to": "figure (no slot; placed at content area)",
                              "px": [iw, ih], "aspect_preserved": True})
                res.warnings.append(
                    f"第 {i+1} 页版式 {want_layout} 无图片槽位，图片按版心等比放置")

        res.slides.append({
            "slide": i + 1,
            "from_layout": s_slide.slide_layout.name,
            "to_layout": cand["name"],
            "role": plan["role"],
            "role_reason": plan["why"],
            "moved": moved,
            "spilled_text": spilled,
        })
        res.layout_map[s_slide.slide_layout.name] = cand["name"]

    # 摘掉模板自带的空白页
    sldIdLst = tpl.part._element.find(
        "{http://schemas.openxmlformats.org/presentationml/2006/main}sldIdLst")
    rids = []
    if sldIdLst is not None:
        for el in list(sldIdLst):
            if el.get("id") in [str(x) for x in base_slide_ids]:
                rids.append(el.get(
                    "{http://schemas.openxmlformats.org/officeDocument/2006/"
                    "relationships}id"))
                sldIdLst.remove(el)
    for rid in rids:
        if rid:
            try:
                tpl.part.drop_rel(rid)
            except Exception:
                pass

    # 格式统一（只动格式）
    if do_fonts:
        res.fonts = unify_theme_fonts(tpl, spec)
    if do_colors:
        res.colors = unify_ink_colors(tpl, spec)
    if do_ladder:
        res.ladder = apply_ladder(tpl, spec.FONT_LADDER["size_pt"])

    # 页脚/页码归位 + 清空占位符（模板适配必须做：否则放映时是
    # "Click to add text" 和空页码条，看起来像没做完的稿子）
    res.footers = _apply_footers_and_clean(tpl, spec, deck_title)

    tpl.save(str(dst_pptx))

    # 语义校验：搬运后的内容必须与源稿一致
    after = [text_fingerprint(s) for s in Presentation(str(dst_pptx)).slides]
    res.semantics = verify_semantics(before, after)
    return res


def _apply_footers_and_clean(prs, spec, deck_title: str = "") -> dict:
    """填页脚与页码，并清掉"这一页用不到"的空占位符。

    规则：占位符是空的，且不是页脚/页码/日期 —— 就删掉。
    理由：空占位符在放映时显示 "Click to add text"，是最显眼的"没做完"。
    标题占位符例外：它承载版式结构，且本适配流程保证每页标题非空。
    删除只影响这一页的实例，不动版式本身，后续仍可从版式插入。

    删完必须复查：不允许把"唯一正文槽"删掉而让内容无处可去 ——
    内容在搬运阶段已经落位，这里删的都是确实没用到的槽。
    """
    from . import deckbuild

    total = len(prs.slides)
    dropped, filled = [], 0
    KEEP_ALWAYS = {"SLIDE_NUMBER", "FOOTER", "DATE"}
    for i, slide in enumerate(prs.slides, start=1):
        deckbuild._fill_global_placeholders(slide, (deck_title or "")[:60],
                                            i, total, spec)
        filled += 1
        for ph in list(slide.placeholders):
            tname = getattr(ph.placeholder_format.type, "name", "")
            if tname in KEEP_ALWAYS:
                continue
            # 先看有没有实际内容（图片/表格/非空文字）——有就一律不删。
            # 顺序很重要：插过图的占位符仍留在 slide.placeholders 里，
            # 但它的 text_frame 是空的；先判文字会把它误删（图片随之消失）。
            if _placeholder_has_content(ph):
                continue
            if getattr(ph, "has_text_frame", False) and ph.text_frame.text.strip():
                continue
            try:
                ph._element.getparent().remove(ph._element)
                dropped.append({"slide": i, "type": tname,
                                "idx": ph.placeholder_format.idx})
            except Exception:
                pass
    return {"slides_with_footer": filled,
            "empty_placeholders_removed": dropped}


def _placeholder_has_content(ph) -> bool:
    """占位符里是否已经有图片/表格/图表（用于判断能不能删）。

    插过图的占位符：`has_text_frame` 仍可能为 True 但文本为空，
    必须看 XML 子元素，否则会被当成空槽删掉（图片一起消失）。
    """
    try:
        if getattr(ph, "has_table", False):
            return True
        if getattr(ph, "has_chart", False):
            return True
    except Exception:
        pass
    try:
        if ph.image is not None:
            return True
    except Exception:
        pass
    for child in ph._element.iterchildren():
        tag = str(child.tag).rsplit("}", 1)[-1]
        if tag in ("pic", "tbl", "graphic", "graphicFrame"):
            return True
    return False


def audit_explicit_formatting(prs, ladder: list[float]) -> dict:
    """适配前先统计源稿"写死的格式"有多少，作为适配效果的分母。

    为什么单独查一遍：搬运时文字是新写进模板槽位的，写进去时就没带
    源稿的字号/字体，所以事后 `unify_theme_fonts` 自然是 0 处改动。
    这不等于"源稿没问题" —— 必须把源稿里本来有多少处越界格式查出来，
    否则报告会让人以为"什么都没改就通过了"。
    """
    sizes, fonts, dark = {}, {}, {}
    for slide in prs.slides:
        for sh in slide.shapes:
            if not getattr(sh, "has_text_frame", False):
                continue
            for p in sh.text_frame.paragraphs:
                for r in p.runs:
                    if r.font.size is not None:
                        sz = round(r.font.size.pt, 1)
                        sizes[sz] = sizes.get(sz, 0) + 1
                    if r.font.name:
                        fonts[r.font.name] = fonts.get(r.font.name, 0) + 1
                    try:
                        if r.font.color and r.font.color.rgb is not None:
                            hx = str(r.font.color.rgb).upper()
                            dark[hx] = dark.get(hx, 0) + 1
                    except Exception:
                        pass
    off = [s for s in sizes if not any(abs(s - float(l)) <= 0.6 for l in ladder)]
    return {
        "explicit_sizes": dict(sorted(sizes.items())),
        "sizes_off_ladder": sorted(off),
        "distinct_sizes": len(sizes),
        "explicit_fonts": fonts,
        "distinct_fonts": len(fonts),
        "dark_inks": dark,
        "distinct_dark_inks": len([h for h in dark
                                   if max(int(h[i:i + 2], 16)
                                          for i in (0, 2, 4)) <= 100]),
        "note": "适配时内容重写到模板槽位，源稿这些写死的格式不会被带入；"
                "此表是「原来有多乱」的证据",
    }


def _spill_text(slide, lines, spec, layout_info) -> None:
    """版式没有正文槽位时，把文字放进版心的文本框（内容优先，格式其次）。"""
    from pptx.util import Pt

    left = spec.MARGINS["left"]
    top = spec.MARGINS["top"] + 44
    width = spec.CANVAS["width_pt"] - left - spec.MARGINS["right"]
    height = spec.FOOTER["band_top_pt"] - top - 8
    tb = slide.shapes.add_textbox(
        int(left * EMU_PER_PT), int(top * EMU_PER_PT),
        int(width * EMU_PER_PT), int(height * EMU_PER_PT))
    tf = tb.text_frame
    tf.word_wrap = True
    for i, ln in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        r = p.add_run()
        r.text = ln
        r.font.size = Pt(spec.FONT_LADDER["size_pt"][3])


def _downgrade_title(title_ph, spec) -> None:
    """标题超长时按阶梯降一档，避免换模板后标题压到正文上。"""
    try:
        text = title_ph.text_frame.text
        size = spec.FONT_LADDER["size_pt"][1]
        if len(text) > spec.CAPACITY.get("max_title_chars", 46):
            size = spec.FONT_LADDER["size_pt"][2]
        for p in title_ph.text_frame.paragraphs:
            for r in p.runs:
                r.font.size = Pt(size)
    except Exception:
        pass


_FONT_ENV = None


def _font_env():
    global _FONT_ENV
    if _FONT_ENV is None:
        from . import metrics

        _FONT_ENV = metrics.discover_fonts()
    return _FONT_ENV
