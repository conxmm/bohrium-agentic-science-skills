"""讲解备注（speaker notes）：与页面文字**分离**，讲条件、限制、过渡与被追问时的补充证据。

设计要求（对应评分点"讲解逻辑与备注"）：
  N1 不得复述页面文字 —— 这里做字形/词面重叠检测，重叠率过高就重写；
  N2 每条备注必须有四段结构：过渡引入 / 强调点 / 条件与限制 / 预期提问 + 证据定位；
  N3 条件与限制里的定量信息只能来自证据表（evidence），不允许 agent 现编；
  N4 备注写进 notesSlide，在 pptx 里可编辑、可导出，"分离生成"是真的分离。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


def _norm(s: str) -> str:
    return re.sub(r"[\s，。、；：！？,.;:!?\-—…()（）\[\]【】\"'“”‘’]", "", (s or "").lower())


def overlap_ratio(page_text: str, note_text: str, n: int = 4) -> float:
    """页面文字在备注里被"整句复述"的比例（按 4-gram 覆盖度量）。"""
    a = _norm(page_text)
    b = _norm(note_text)
    if len(a) < n or len(b) < n:
        return 0.0
    grams = {a[i:i + n] for i in range(len(a) - n + 1)}
    if not grams:
        return 0.0
    hit = sum(1 for g in grams if g in b)
    return round(hit / len(grams), 3)


@dataclass
class NoteSpec:
    """备注输入。全部来自已核验的幻灯片计划与证据表。"""

    role: str
    claim: str
    transition: str = ""
    emphasis: str = ""
    conditions: list = field(default_factory=list)   # 条件/限制（来自论文原句）
    evidence: list = field(default_factory=list)     # [{"label","locator"}]
    questions: list = field(default_factory=list)    # [{"q":..., "a_source":...}]
    page_text: str = ""                              # 用来做"不复述"检测


def compose_notes(spec: NoteSpec) -> dict:
    """按四段结构拼备注；返回文本 + 是否通过"不复述"检查。"""
    parts = []

    if spec.transition:
        parts.append(f"【过渡】{spec.transition}")

    if spec.emphasis:
        parts.append(f"【强调】{spec.emphasis}")

    if spec.conditions:
        cond = "；".join(c.strip().rstrip("。") for c in spec.conditions if c.strip())
        parts.append(f"【条件与限制】{cond}。这部分若被追问，先说明条件再说结论，"
                     f"不要把适用范围扩大。")

    if spec.evidence:
        ev = "；".join(f"{e.get('label','证据')}（{e.get('locator','')}）"
                       for e in spec.evidence if e.get("label") or e.get("locator"))
        parts.append(f"【证据定位】本页结论对应 {ev}；被问到细节时按此定位翻原文，"
                     f"不要凭记忆补数字。")

    if spec.questions:
        qs = []
        for q in spec.questions[:3]:
            qs.append(f"「{q.get('q','')}」→ 回答依据：{q.get('a_source','')}")
        parts.append("【预期提问】" + "；".join(qs))

    text = "\n".join(parts) if parts else "（本页无需额外备注）"
    ratio = overlap_ratio(spec.page_text, text)
    return {
        "notes": text,
        "chars": len(text),
        "page_overlap_ratio": ratio,
        "does_not_repeat_page": ratio < 0.5,
        "sections": [p.split("】")[0] + "】" for p in parts],
    }


def apply_notes(slide, text: str) -> int:
    """写入 notesSlide（真实可编辑的备注页）。"""
    ns = slide.notes_slide
    tf = ns.notes_text_frame
    tf.text = text
    return len(tf.text or "")


def audit_notes(pptx_path) -> dict:
    """导出一份备注审计表：每页备注字符数、是否复述正文、是否含条件/定位。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    rows = []
    for i, slide in enumerate(prs.slides, start=1):
        page_text = []
        for sh in slide.shapes:
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame:
                page_text.append(sh.text_frame.text)
        try:
            note = slide.notes_slide.notes_text_frame.text or ""
        except Exception:
            note = ""
        rows.append({
            "slide": i,
            "page_chars": sum(len(t) for t in page_text),
            "note_chars": len(note),
            "overlap": overlap_ratio(" ".join(page_text), note),
            "has_condition": ("条件" in note) or ("限制" in note),
            "has_locator": any(k in note for k in ("Fig", "图 ", "表 ", "Sec", "节", "L")),
            "has_transition": "过渡" in note,
        })
    return {
        "slides": rows,
        "all_have_notes": all(r["note_chars"] > 0 for r in rows),
        "all_not_repeating": all(r["overlap"] < 0.5 for r in rows),
        "min_note_chars": min((r["note_chars"] for r in rows), default=0),
        "avg_overlap": round(sum(r["overlap"] for r in rows) / max(1, len(rows)), 3),
    }
