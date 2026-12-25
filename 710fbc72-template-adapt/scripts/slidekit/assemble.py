"""把页面计划装配成 pptx：真实占位符填充 + 字号阶梯 + 备注 + 页级证据。

装配流程（每页）：
  1. `plan_layout()` 选 layout 与槽位 idx（缺槽 → 明确替代方案并记录）；
  2. `add_slide(layout)` —— slide 的 part 里生成指向该 layout 的关系；
  3. 标题/正文写进 `slide.placeholders[idx]`（不新建浮动文本框）；
  4. 图/表：有 PICTURE/TABLE 占位符就 insert_picture/insert_table；没有就退回
     显式行业形状并记 `fallback_used`；
  5. 页脚 + 页码写进母版继承来的占位符；
  6. 备注写进 notesSlide；
  7. 收集页级证据映射行。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from lxml import etree
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Pt

from . import deckbuild, figures, footers, master, metrics, notes

EMU_PER_PT = 12700
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


@dataclass
class AssembledDeck:
    prs: object
    slides: list = field(default_factory=list)          # [SlideBuild-like dict]
    evidence_map: list = field(default_factory=list)    # 页级证据
    font_decisions: list = field(default_factory=list)
    fallbacks: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"slide_count": len(self.slides), "slides": self.slides,
                "fallbacks": self.fallbacks, "warnings": self.warnings}


# ------------------------------------------------------------------ 细节

def _clear_ph(ph):
    if getattr(ph, "has_text_frame", False) and ph.has_text_frame:
        ph.text_frame.clear()


def _set_anchor(ph, anchor=MSO_ANCHOR.TOP):
    try:
        ph.text_frame.vertical_anchor = anchor
    except Exception:
        pass


def _style_title(ph, spec, level_idx: int = 1, font_env=None) -> dict:
    """标题：按阶梯取 slide_claim 档，并做长标题检查（超 2 行则降一档，再不行报错）。"""
    ladder = spec.FONT_LADDER["size_pt"]
    text = ph.text_frame.text.strip()
    if not text:
        return {"font_pt": None, "lines": 0, "overflow": False}
    avail_w = max(20.0, deckbuild._pt(ph.width) - 0.2 * 72)
    avail_h = max(12.0, deckbuild._pt(ph.height) - 0.1 * 72)
    chosen = ladder[level_idx]
    lines = metrics.wrap_lines(text, chosen, avail_w,
                               (font_env.cjk_path if font_env else None))
    decided = "R6 长标题：首档即可排下"
    if len(lines) > 2 and level_idx + 1 < len(ladder):
        chosen = ladder[level_idx + 1]
        lines = metrics.wrap_lines(text, chosen, avail_w,
                                   (font_env.cjk_path if font_env else None))
        decided = f"R6 长标题：超过 2 行，降一档到 {chosen}pt"
    est = metrics.estimate_block_height_pt([{"text": text, "size_pt": chosen}],
                                           avail_w, font_env.cjk_path if font_env else None)
    overflow = est["height_pt"] > avail_h
    for p in ph.text_frame.paragraphs:
        for r in p.runs:
            r.font.size = Pt(chosen)
            r.font.bold = True
            r.font.color.rgb = RGBColor.from_string(spec.PALETTE["ink"].lstrip("#").upper())
    return {"font_pt": chosen, "lines": len(lines), "overflow": overflow,
            "decision": decided}


def _fill_body(ph, bullets: list[dict], spec, font_env, role_offset: int = 0) -> dict:
    paras = []
    for b in bullets:
        paras.append({"text": b.get("text", ""), "level": int(b.get("level", 0)),
                      "role_offset": role_offset, "bullet": True})
    return deckbuild.fill_text_frame(ph.text_frame, paras, spec.FONT_LADDER["size_pt"],
                                     font_env, line_spacing=1.0)


def _fill_source(ph, text: str, spec) -> dict:
    """来源行/图注：脚注档，小字，灰色。"""
    if not text:
        return {"font_pt": None}
    size = spec.FONT_LADDER["size_pt"][-2]
    tf = ph.text_frame
    tf.clear()
    tf.word_wrap = True
    p = tf.paragraphs[0]
    r = p.add_run()
    r.text = text
    r.font.size = Pt(size)
    r.font.color.rgb = RGBColor.from_string(spec.PALETTE["muted"].lstrip("#").upper())
    return {"font_pt": size}


def _add_table_into_placeholder(ph, header: list, rows: list, spec) -> dict:
    """把真实数据表写进 TABLE 占位符；行数超限时截断并记录。"""
    max_rows = 7 if len(header) >= 4 else 9
    use_rows = list(rows)
    truncated = 0
    if len(use_rows) + 1 > max_rows:
        truncated = len(use_rows) + 1 - max_rows
        use_rows = use_rows[:max_rows - 1]
    gf = ph.insert_table(rows=len(use_rows) + 1, cols=len(header))
    tbl = gf.table
    # 表头/内容字号按阶梯取 body/sub
    hsize = spec.FONT_LADDER["size_pt"][4]
    bsize = spec.FONT_LADDER["size_pt"][4]
    for ci, h in enumerate(header):
        cell = tbl.cell(0, ci)
        cell.text = str(h)
        for p in cell.text_frame.paragraphs:
            for r in p.runs:
                r.font.size = Pt(hsize)
                r.font.bold = True
    for ri, row in enumerate(use_rows, start=1):
        for ci in range(len(header)):
            cell = tbl.cell(ri, ci)
            cell.text = str(row[ci]) if ci < len(row) else ""
            for p in cell.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(bsize)
    return {"rows_written": len(use_rows) + 1, "cols": len(header),
            "truncated_rows": truncated, "font_pt": bsize}


# ------------------------------------------------------------------ 主装配

def assemble(prs, plan_items: list, layout_index: dict, spec, font_env,
             *, deck_title: str = "", language: str = "zh") -> AssembledDeck:
    """按计划逐页装配。plan_items 为 narrative.SlidePlanItem 列表。"""
    out = AssembledDeck(prs=prs)
    total = len(plan_items)

    for i, item in enumerate(plan_items, start=1):
        role = getattr(item, "role", "claim")
        pref = spec.ROLE_TO_LAYOUT.get(role, {"layout": "Claim", "fallback": ["Blank"]})
        preferred = [pref["layout"]] + list(pref["fallback"])
        slot_plan = master.plan_layout(role, layout_index, preferred)

        layout = None
        for lay in prs.slide_masters[0].slide_layouts:
            if lay.name == slot_plan.layout_name:
                layout = lay
                break
        if layout is None:
            layout = prs.slide_masters[0].slide_layouts[0]
            slot_plan.resolved = False
            slot_plan.note += "；按名字未找到 layout，退到第 1 个 layout"

        slide = prs.slides.add_slide(layout)
        rec = {"index": i, "role": role, "layout": layout.name,
               "title": getattr(item, "title", "")[:120],
               "planned_layout": (pref["layout"] if isinstance(pref, dict) else str(pref)),
               "slots": [], "fallback_used": slot_plan.fallback_used,
               "missing_slots": list(slot_plan.missing),
               "layout_note": slot_plan.note,
               "notes_written": False, "note_chars": 0, "warnings": []}
        if slot_plan.fallback_used or slot_plan.missing:
            out.fallbacks.append({"slide": i, "role": role,
                                  "layout": layout.name,
                                  "missing": slot_plan.missing,
                                  "note": slot_plan.note})

        # ---- 标题
        title_text = getattr(item, "title", "") or ""
        if "title" in slot_plan.slots:
            ph = slide.placeholders[slot_plan.slots["title"]]
            _clear_ph(ph)
            ph.text_frame.text = title_text
            td = _style_title(ph, spec, spec.FONT_LADDER["roles"]["slide_claim"], font_env)
            if role in ("cover",):
                td = _style_title(ph, spec, spec.FONT_LADDER["roles"]["deck_title"], font_env)
            rec["slots"].append({"slot": "title", "placeholder_idx": slot_plan.slots["title"],
                                 "method": "placeholder", "font_pt": td["font_pt"],
                                 "lines": td.get("lines", 0),
                                 "overflow": td.get("overflow", False),
                                 "note": td.get("decision", "")})
            out.font_decisions.append({"slide": i, "slot": "title",
                                       "font_pt": td["font_pt"],
                                       "rule": "FONT_LADDER.roles.slide_claim"})
        else:
            rec["warnings"].append("layout 无 title 槽，标题未写入")
            rec["slots"].append({"slot": "title", "placeholder_idx": None,
                                 "method": "skipped", "note": "无 title 槽"})

        # ---- 副标题（封面/章节页用）
        subtitle = getattr(item, "_subtitle", None) or ""
        if "subtitle" in slot_plan.slots and subtitle:
            ph = slide.placeholders[slot_plan.slots["subtitle"]]
            _clear_ph(ph)
            ph.text_frame.text = subtitle
            size = spec.FONT_LADDER["size_pt"][spec.FONT_LADDER["roles"]["sub"]]
            for p in ph.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(size)
                    r.font.color.rgb = RGBColor.from_string(
                        spec.PALETTE["ink_soft"].lstrip("#").upper())
            rec["slots"].append({"slot": "subtitle",
                                 "placeholder_idx": slot_plan.slots["subtitle"],
                                 "method": "placeholder", "font_pt": size})

        # ---- 正文（bullet 或 双栏）
        bullets = list(getattr(item, "bullets", []) or [])
        columns = getattr(item, "columns", None) or {}
        if "body" in slot_plan.slots and bullets and not columns:
            ph = slide.placeholders[slot_plan.slots["body"]]
            _clear_ph(ph)
            res = _fill_body(ph, bullets, spec, font_env)
            rec["slots"].append({"slot": "body", "placeholder_idx": slot_plan.slots["body"],
                                 "method": "placeholder", "font_pt": res["main_pt"],
                                 "lines": res["lines"], "overflow": res["overflow"],
                                 "note": f"阶梯降档 step={res['step']}"})
            out.font_decisions.append({"slide": i, "slot": "body",
                                       "font_pt": res["main_pt"],
                                       "rule": "fit_font_size(V5-1.26)"})
        elif columns:
            for colname in ("left", "right"):
                key = f"body_{colname}"
                if key in slot_plan.slots or "body" in slot_plan.slots:
                    idx = slot_plan.slots.get(key, slot_plan.slots.get("body"))
                    if idx is None:
                        continue
                    ph = slide.placeholders[idx]
                    _clear_ph(ph)
                    res = _fill_body(ph, columns.get(colname, []), spec, font_env)
                    rec["slots"].append({"slot": key, "placeholder_idx": idx,
                                         "method": "placeholder",
                                         "font_pt": res["main_pt"],
                                         "lines": res["lines"], "overflow": res["overflow"]})
            # 双栏只占一个 body 槽时，第二栏记降级
            if len([s for s in rec["slots"] if s["slot"].startswith("body_")]) < 2:
                rec["warnings"].append("layout 只有一个正文槽，双栏内容已合并或丢弃右栏")
                out.fallbacks.append({"slide": i, "role": role, "layout": layout.name,
                                      "missing": ["body_right"],
                                      "note": "单正文槽：右栏内容未落位（已记录）"})

        # ---- 图
        fig_label = getattr(item, "figure_label", None)
        fig_path = getattr(item, "_figure_path", None) if hasattr(item, "_figure_path") else None
        if fig_label and "figure" in slot_plan.slots:
            ph = slide.placeholders[slot_plan.slots["figure"]]
            img = fig_path
            if img and os.path.isfile(img):
                try:
                    fit = deckbuild._insert_picture_into_placeholder(ph, img, spec)
                    rec["slots"].append({"slot": "figure",
                                         "placeholder_idx": slot_plan.slots["figure"],
                                         "method": "placeholder", "overflow": False,
                                         "note": f"等比缩放 {fit['w']}x{fit['h']}pt, "
                                                 f"distorted={fit['distorted']}"})
                    rec["figure"] = {"label": fig_label, "path": img, **fit,
                                     "is_real_figure": bool(getattr(
                                         item, "_figure_is_real", True))}
                except Exception as exc:  # noqa: BLE001
                    rec["warnings"].append(f"插图失败: {exc}")
            else:
                rec["slots"].append({"slot": "figure", "placeholder_idx": None,
                                     "method": "skipped",
                                     "note": "无可用图像文件：不插入任何伪造图"})
                rec["warnings"].append("图槽位没有真实图像，已跳过（不造假图）")
        elif fig_label and "figure" not in slot_plan.slots:
            rec["warnings"].append(f"layout 无 figure 槽，图 {fig_label} 未落位")
            out.fallbacks.append({"slide": i, "role": role, "layout": layout.name,
                                  "missing": ["figure"],
                                  "note": "该 layout 无 PICTURE 占位符"})

        # ---- 表
        tbl_data = getattr(item, "_table_data", None) if hasattr(item, "_table_data") else None
        if getattr(item, "table_label", None) and "table" in slot_plan.slots and tbl_data:
            ph = slide.placeholders[slot_plan.slots["table"]]
            try:
                info = _add_table_into_placeholder(ph, tbl_data["header"],
                                                   tbl_data["rows"], spec)
                rec["slots"].append({"slot": "table",
                                     "placeholder_idx": slot_plan.slots["table"],
                                     "method": "placeholder", "font_pt": info["font_pt"],
                                     "note": f"{info['rows_written']}x{info['cols']}"
                                             f" truncated={info['truncated_rows']}"})
                if info["truncated_rows"]:
                    rec["warnings"].append(
                        f"表格 {info['truncated_rows']} 行超出单页容量，已截断（原表见论文）")
            except Exception as exc:  # noqa: BLE001
                rec["warnings"].append(f"表格写入失败: {exc}")

        # ---- 来源/图注
        src_text = getattr(item, "footnote", "") or ""
        if src_text:
            for slot_name in ("footnote",):
                idx = slot_plan.slots.get(slot_name)
                if idx is None:
                    continue
                try:
                    ph = slide.placeholders[idx]
                    _clear_ph(ph)
                    info = _fill_source(ph, src_text, spec)
                    rec["slots"].append({"slot": slot_name, "placeholder_idx": idx,
                                         "method": "placeholder",
                                         "font_pt": info.get("font_pt")})
                except Exception as exc:  # noqa: BLE001
                    rec["warnings"].append(f"来源行写入失败: {exc}")

        # ---- 页脚 + 页码
        footer_text = deck_title[:60] if deck_title else ""
        deckbuild._fill_global_placeholders(slide, footer_text, i, total, spec)

        # ---- 清掉没被使用的空文本占位符
        # （留着会在放映时显示 "Click to add text"，是真实交付里的常见事故）
        dropped = _drop_empty_placeholders(slide, spec)
        if dropped:
            rec["dropped_placeholders"] = dropped

        # ---- 备注
        note_text = _compose_note_text(item, rec, language)
        n = notes.apply_notes(slide, note_text)
        rec["notes_written"] = bool(n)
        rec["note_chars"] = n

        # ---- 页级证据
        out.evidence_map.append({
            "slide": i,
            "role": role,
            "title": title_text[:120],
            "claim": (getattr(item, "claim", "") or "")[:400],
            "evidence": getattr(item, "evidence", []) or [],
            "source_locators": _collect_locators(item),
            "figure_or_table": getattr(item, "figure_label", None)
                               or getattr(item, "table_label", None),
            "layout": layout.name,
            "reason": getattr(item, "reason", ""),
            "notes_chars": n,
        })
        out.slides.append(rec)

    return out


def _drop_empty_placeholders(slide, spec) -> list:
    """删掉本页没用到的空文本占位符。

    PowerPoint 里"未使用的占位符不显示"，但由脚本生成的 slide 会留下空的
    <p:sp>，放映时提示 "Click to add text"。这里主动移除，并记录页号，
    保证 check_empty_text 审计能通过。
    """
    keep_types = {"SLIDE_NUMBER", "FOOTER", "DATE"}
    dropped = []
    for ph in list(slide.placeholders):
        tname = getattr(ph.placeholder_format.type, "name", "")
        if tname in keep_types:
            continue
        if getattr(ph, "has_text_frame", False):
            try:
                if ph.text_frame.text.strip():
                    continue
            except Exception:
                continue
        else:
            continue  # 图片/表格占位符已在别处处理，不要误删
        idx = ph.placeholder_format.idx
        el = ph._element
        try:
            el.getparent().remove(el)
            dropped.append({"idx": idx, "type": tname})
        except Exception:
            pass
    return dropped


def _collect_locators(item) -> list:
    locs = []
    for b in getattr(item, "bullets", []) or []:
        if isinstance(b, dict) and b.get("locator"):
            locs.append(b["locator"])
    for e in getattr(item, "evidence", []) or []:
        if isinstance(e, dict) and e.get("source_locator"):
            locs.append(e["source_locator"])
    fn = getattr(item, "footnote", "") or ""
    if fn:
        locs.append(fn)
    # 去重保序
    seen, out = set(), []
    for l in locs:
        if l not in seen:
            seen.add(l)
            out.append(l)
    return out


def _compose_note_text(item, rec, language: str) -> str:
    role = getattr(item, "role", "claim")
    claim = getattr(item, "claim", "") or ""
    locators = _collect_locators(item)
    page_text = " ".join([getattr(item, "title", "") or ""] +
                         [b.get("text", "") for b in (getattr(item, "bullets", []) or [])
                          if isinstance(b, dict)])
    transition = {
        "cover": "开场先说清这份汇报回答什么问题、听众为什么要在意。",
        "problem": "过渡到方法：先让听众接受问题成立，再讲我们怎么做。",
        "method": "过渡到结果：讲完做法立刻说“所以我们看哪张图”。",
        "method_fig": "这张是示意图，说明流程；它不是实验数据，不能当作结果证据。",
        "result_fig": "过渡到下一张结果：先说这一页改变了什么判断。",
        "result_table": "表格只念关键差值，不要逐格念；被追问再看完整表。",
        "claim": "本页是支撑证据的合集，讲的时候只挑和主线直接相关的一两条。",
        "limitation": "主动讲限制，比被评审问出来更有利；讲完立刻说这不影响主结论的哪一条。",
        "takeaway": "收尾：把三条 take-away 复述一遍，再给出可追问的联系方式/附录位置。",
        "section": "章节过渡页只讲一句：这一节回答什么问题。",
    }.get(role, "")
    conditions = []
    if role == "limitation":
        conditions = [b.get("text", "") for b in (getattr(item, "bullets", []) or [])
                      if isinstance(b, dict)][:2]
    evidence = []
    for loc in locators[:3]:
        evidence.append({"label": "论文定位", "locator": loc})
    questions = []
    if role in ("result_fig", "result_table"):
        questions.append({"q": "这个差异在统计上成立吗？样本量多少？",
                          "a_source": f"原文对应位置：{locators[0] if locators else '见论文'}"})
    if role == "method":
        questions.append({"q": "为什么选这个方法而不是更简单的基线？",
                          "a_source": "方法章节原文，勿凭印象补参数"})

    # 强调写成"讲法提示"而不是复述页面文字：备注的价值正在于不与页面重复
    emphasis = {
        "cover": "先说这份汇报回答什么问题，再报自己的名字与分工。",
        "problem": "把问题讲成一个可证伪的命题：条件不成立时结论应该怎样变。",
        "method": "按“输入-处理-输出”三段讲，避免念公式；参数细节留给附录。",
        "method_fig": "顺着流程走一遍，明确哪一步是本文改动、哪一步沿用已有做法。",
        "result_fig": "先报变化量再报绝对值；坐标系与单位先说清楚。",
        "result_table": "只念关键差值，不要逐格念。",
        "claim": "本页是支撑证据合集，只挑与主线直接相关的一两条讲。",
        "limitation": "主动讲限制比被问出来更有利。",
        "takeaway": "把三条 take-away 复述一遍，再指出附录位置。",
        "section": "只讲一句：这一节回答什么问题。",
    }.get(role, "")

    note_spec = notes.NoteSpec(
        role=role, claim=claim, transition=transition,
        emphasis=emphasis,
        conditions=conditions, evidence=evidence, questions=questions,
        page_text=page_text,
    )
    return notes.compose_notes(note_spec)["notes"]
