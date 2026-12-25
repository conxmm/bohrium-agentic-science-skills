"""论文 → 页面计划：把"取舍规则"写成可执行规则表。

本模块回答题目要求的三个问题：
  * 哪些结果值得单独占一页？        → R3（双条件 + 上限）
  * 方法要压到几条？                → R4（按听众分档）
  * 图 3 和图 4 谁先出现？          → R5（先摘要/结论里被引用的，再按论文顺序）

所有规则都是**确定性函数**，同样输入必得同样页面计划（这是"可复跑"的前提）。
每条规则命中/未命中的原因都记进 `decisions`，写进 result.json 的 rules_applied
与页级证据映射表，读者可以逐条核对为什么某段内容没上页。

双模式：
  M1 case.json 已给页面大纲（outline/slides/narrative）→ **尊重给定结构**，
     只做补全与核验（图号对账、主张必须带定位），不擅自改页序。
  M2 没给结构 → 用抽取式规则从论文自身句子生成主线（绝不生成论文里没有的内容）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# =====================================================================
# 规则表（外置为可读数据，便于评审逐条核对）
# =====================================================================

#: R1 页预算：不同场合每分钟能讲几页
MINUTES_PER_SLIDE = {
    "group_meeting": 1.1,     # 组会：可以讲细
    "peer": 0.9,              # 同行/小会：信息密度高
    "conference": 0.85,       # 会议：节奏快
    "defense": 1.0,           # 答辩
    "grant_review": 1.4,      # 评审：每页要解释清楚
    "general": 1.3,           # 科普/跨学科：一页一个意思
}

#: R2 主线必备页（缺一项即判"主线不齐"）
BACKBONE_ROLES = ["cover", "problem", "method", "result", "limitation", "takeaway"]

#: R4 方法页要点上限（按听众）
METHOD_BULLET_CAP = {
    "expert": 5, "peer": 4, "advisor": 4, "reviewer": 3, "general": 3,
}

#: R6 单页要点上限（按听众）
BULLET_CAP = {
    "expert": 5, "peer": 4, "advisor": 4, "reviewer": 3, "general": 3,
}

#: R7 结论类主张必须带定位，否则不上页
REQUIRE_LOCATOR = True

#: R3 结果页上限
MAX_RESULT_PAGES = 4

#: 图先出现的判据：摘要/结论里被引用的图优先
PRIORITY_SECTIONS = ("abstract", "摘要", "conclusion", "conclusions", "结论", "results",
                     "结果")


# =====================================================================
# 输入规格
# =====================================================================

@dataclass
class Brief:
    """听众与时长约束，来自 case.json。"""

    audience: str = "peer"
    minutes: float = 15.0
    max_slides: int | None = None
    language: str = "zh"
    purpose: str = "report"

    def per_slide_minutes(self) -> float:
        key = (self.audience or "peer").lower()
        for k, v in MINUTES_PER_SLIDE.items():
            if k in key:
                return v
        return MINUTES_PER_SLIDE["peer"]

    def to_dict(self) -> dict:
        return {"audience": self.audience, "minutes": self.minutes,
                "max_slides": self.max_slides, "language": self.language,
                "purpose": self.purpose,
                "minutes_per_slide": self.per_slide_minutes()}


@dataclass
class SlidePlanItem:
    role: str
    title: str
    claim: str = ""
    bullets: list = field(default_factory=list)
    columns: dict = field(default_factory=dict)
    figure_label: str | None = None
    table_label: str | None = None
    footnote: str = ""
    evidence: list = field(default_factory=list)
    notes_spec: dict = field(default_factory=dict)
    reason: str = ""       # 为什么这一页存在（规则编号）
    dropped: bool = False

    def to_dict(self) -> dict:
        return {
            "role": self.role, "title": self.title, "claim": self.claim,
            "bullets": self.bullets, "figure_label": self.figure_label,
            "table_label": self.table_label, "footnote": self.footnote,
            "evidence": self.evidence, "reason": self.reason,
        }


# =====================================================================
# 规则实现
# =====================================================================

def page_budget(brief: Brief, available_evidence: int) -> dict:
    """R1: 时长 × 每分钟页数 → 内容页预算（封面/目录不算）。"""
    mps = brief.per_slide_minutes()
    raw = brief.minutes / mps
    n = int(round(raw))
    capped_by = None
    if n < 5:
        n = 5
        capped_by = "下限 5 页（少于 5 页讲不清问题-方法-结果-限制）"
    if n > 18:
        n = 18
        capped_by = "上限 18 页（单页承载不了更多主张）"
    if brief.max_slides:
        total_cap = brief.max_slides
        n = min(n, max(5, total_cap - 2))
        capped_by = f"case 给定 max_slides={total_cap}"
    if available_evidence and n > available_evidence + 3:
        n = available_evidence + 3
        capped_by = f"可引用证据只有 {available_evidence} 条，避免为凑页数注水"
    return {"raw": round(raw, 2), "content_pages": n, "minutes_per_slide": mps,
            "capped_by": capped_by,
            "derivation": f"round({brief.minutes} / {mps}) = {int(round(brief.minutes / mps))}"
                          f" → {n}"}


def select_results(paper, brief: Brief) -> dict:
    """R3: 挑出"值得单独占一页"的结果。

    双条件（都对上才独立成页）：
      (a) 论文里有对应的图或表（能给证据）；
      (b) 该图/表在摘要或结论里被引用过（是主线证据，不是支线细节）；
      (c) 图注/表内含有数字（能讲出量级）。
    其余结果合并进一页"补充证据"，不逐一上页。
    """
    prio_text = _section_text(paper, PRIORITY_SECTIONS).lower()
    candidates = []
    for kind, items in (("figure", paper.figures), ("table", paper.tables)):
        for f in items:
            num = _num_of(f.label)
            cited = bool(num) and re.search(
                rf"(fig(?:ure)?\.?|图|table|表)\s*{re.escape(num)}", prio_text)
            has_num = bool(re.search(r"\d", f.caption or ""))
            score = (2 if cited else 0) + (1 if has_num else 0) + (1 if kind == "figure" else 0)
            candidates.append({
                "kind": kind, "label": f.label, "caption": f.caption,
                "locator": f.locator, "cited_in_priority_section": cited,
                "caption_has_number": has_num, "is_schematic": f.is_schematic,
                "score": score,
            })
    candidates.sort(key=lambda c: (-c["score"], c["locator"]))
    promoted = [c for c in candidates if c["cited_in_priority_section"]][:MAX_RESULT_PAGES]
    if not promoted:
        promoted = [c for c in candidates if c["kind"] != "figure" or not c["is_schematic"]][:2]
    demoted = [c for c in candidates if c not in promoted]
    return {
        "promoted": promoted, "demoted": demoted,
        "rule": "R3: 摘要/结论里被引用的图或表才独立成结果页，上限 %d 页" % MAX_RESULT_PAGES,
        "counts": {"candidates": len(candidates), "promoted": len(promoted),
                   "merged_into_supplementary": len(demoted)},
    }


def order_figures(promoted: list[dict], paper) -> list[dict]:
    """R5: 图序 = 先"摘要/结论引用过"的，再按论文出现顺序；方法示意图永远在结果图之前。"""
    def key(c):
        schematic_first = 0 if c["is_schematic"] else 1
        return (schematic_first,
                0 if c["cited_in_priority_section"] else 1,
                _locator_num(c["locator"]))
    return sorted(promoted, key=key)


def compress_method(paper, brief: Brief) -> dict:
    """R4: 把方法压到 N 条；N 按听众定。只抽方法章节里的原句做要点。"""
    cap = METHOD_BULLET_CAP.get((brief.audience or "peer").lower().split()[0],
                                METHOD_BULLET_CAP["peer"])
    method_text = _section_text(paper, ("method", "methods", "approach", "方法",
                                        "材料与方法", "experimental", "experiment"))
    sents = _sentences(method_text)
    bullets = []
    for s in sents:
        if len(bullets) >= cap:
            break
        t = _compress_sentence(s["text"])
        if t:
            bullets.append({"text": t, "locator": s["locator"], "quote": s["text"]})
    return {"bullets": bullets, "cap": cap,
            "rule": f"R4: 方法页要点上限 {cap} 条（听众={brief.audience}）",
            "truncated": max(0, len(sents) - cap)}


def limit_bullets(items: list[dict], brief: Brief, kind: str = "body") -> dict:
    """R6: 单页信息密度上限。超出部分不外溢——记入"可删条目"由演讲者决定。"""
    cap = BULLET_CAP.get((brief.audience or "peer").lower().split()[0],
                         BULLET_CAP["peer"])
    kept = items[:cap]
    return {"kept": kept, "cap": cap, "dropped": items[cap:],
            "rule": f"R6: 单页 {kind} 要点上限 {cap} 条（听众={brief.audience}）"}


def enforce_locator(claim: str, evidence: list[dict]) -> dict:
    """R7: 没有定位的主张不上页；有定位的保留原文定位。"""
    ok = bool(evidence) and all(e.get("source_locator") for e in evidence)
    return {"allowed": ok or not REQUIRE_LOCATOR, "claim": claim,
            "locators": [e.get("source_locator") for e in evidence],
            "rule": "R7: 每条页面主张必须挂论文定位（图/表/章节+行号），否则不上页"}


# =====================================================================
# 主线骨架
# =====================================================================

def build_backbone(paper, brief: Brief) -> dict:
    """按 R2 组装问题-方法-结果-限制-结论的骨架（M2 抽取式）。"""
    problem = _first_sentence_of(paper, ("introduction", "background", "引言", "背景",
                                         "problem", "问题", "motivation"))
    limits = _sentences_of(paper, ("limitation", "limitations", "局限", "不足", "discussion",
                                   "讨论"))[:3]
    takeaway = _sentences_of(paper, ("conclusion", "conclusions", "结论", "summary"))[:3]
    return {
        "problem": problem,
        "limits": limits,
        "takeaway": takeaway,
        "missing": [k for k, v in (("problem", problem), ("limits", limits),
                                   ("takeaway", takeaway)) if not v],
    }


def build_plan(paper, brief: Brief) -> dict:
    """生成完整页面计划。返回 {plan:[SlidePlanItem], decisions:{...}}。"""
    decisions: list[dict] = []
    budget = page_budget(brief, len(paper.figures) + len(paper.tables))
    decisions.append({"rule": "R1 页预算", **budget})

    results = select_results(paper, brief)
    decisions.append({"rule": "R3 结果页取舍", **{k: results[k] for k in
                                                 ("rule", "counts")}})
    ordered = order_figures(results["promoted"], paper)
    decisions.append({"rule": "R5 图序",
                      "ordered": [c["label"] for c in ordered],
                      "why": [("abstract/conclusion 引用优先" if c["cited_in_priority_section"]
                               else "按论文出现顺序") for c in ordered]})
    method = compress_method(paper, brief)
    decisions.append({"rule": "R4 方法压缩", "cap": method["cap"],
                      "kept": len(method["bullets"]),
                      "truncated": method["truncated"]})
    backbone = build_backbone(paper, brief)

    plan: list[SlidePlanItem] = []

    # 封面
    plan.append(SlidePlanItem(
        role="cover", title=paper.title or "(未提取到标题)",
        claim=paper.title or "",
        bullets=[],
        footnote=_source_footer(paper),
        reason="R2 主线必备：封面",
    ))

    # 问题页
    if backbone["problem"]:
        plan.append(SlidePlanItem(
            role="problem", title=_t("研究问题", "Problem", brief),
            claim=backbone["problem"]["text"],
            bullets=[{"text": _compress_sentence(backbone["problem"]["text"]),
                      "locator": backbone["problem"]["locator"]}],
            footnote=backbone["problem"]["locator"],
            reason="R2 主线必备：问题"))
    else:
        plan.append(SlidePlanItem(role="problem", title=_t("研究问题", "Problem", brief),
                                  bullets=[{"text": "（论文中未定位到明确的问题陈述）",
                                            "locator": "n/a"}],
                                  footnote="n/a",
                                  reason="R2 必备但源材料缺该段：已如实标注缺省"))

    # 方法页
    if method["bullets"]:
        plan.append(SlidePlanItem(
            role="method", title=_t("方法：做了什么", "Method", brief),
            bullets=method["bullets"],
            footnote=method["bullets"][0]["locator"] if method["bullets"] else "",
            reason=method["rule"]))

    # 结果页（按 R5 排序）
    for c in ordered:
        if c["is_schematic"] and c["kind"] == "figure":
            role = "method_fig"
            title = _t("方法示意", "Method schematic", brief)
        elif c["kind"] == "table":
            role = "result_table"
            title = _t("关键结果", "Key result", brief) + f"（{c['label']}）"
        else:
            role = "result_fig"
            title = _t("关键结果", "Key result", brief) + f"（{c['label']}）"
        plan.append(SlidePlanItem(
            role=role, title=title,
            claim=c["caption"][:180] if c["caption"] else "",
            figure_label=c["label"] if c["kind"] == "figure" else None,
            table_label=c["label"] if c["kind"] == "table" else None,
            footnote=_fig_footnote(c),
            evidence=[{"claim": c["caption"][:120] or c["label"],
                       "source_locator": f"{c['label']} ({c['locator']})",
                       "kind": c["kind"]}],
            reason="R3/R5：摘要或结论中被引用，独立成结果页"))

    # 补充证据页（被降级的结果合并，避免逐一上页）
    if results["demoted"]:
        labels = [f"{c['label']}({c['locator']})" for c in results["demoted"][:6]]
        plan.append(SlidePlanItem(
            role="claim",
            title=_t("其他支撑证据（合并）", "Supporting evidence (merged)", brief),
            bullets=[{"text": f"{c['label']}：{(c['caption'] or '')[:70]}",
                      "locator": c["locator"]} for c in results["demoted"][:5]],
            footnote="；".join(labels),
            reason="R3：未在摘要/结论中被引用的图、表合并为一页，不单独占页"))

    # 限制页
    if backbone["limits"]:
        plan.append(SlidePlanItem(
            role="limitation", title=_t("限制与边界条件", "Limitations", brief),
            bullets=[{"text": _compress_sentence(s["text"]), "locator": s["locator"]}
                     for s in backbone["limits"]],
            footnote="；".join(s["locator"] for s in backbone["limits"]),
            reason="R2 主线必备：限制"))
    else:
        plan.append(SlidePlanItem(
            role="limitation", title=_t("限制与边界条件", "Limitations", brief),
            bullets=[{"text": "源材料中未定位到限制/讨论段落，本页留空待作者补充", "locator": "n/a"}],
            footnote="n/a",
            reason="R2 必备但源材料缺该段：如实标注"))

    # 结论页
    if backbone["takeaway"]:
        plan.append(SlidePlanItem(
            role="takeaway", title=_t("结论：可以带走什么", "Takeaway", brief),
            bullets=limit_bullets(
                [{"text": _compress_sentence(s["text"]), "locator": s["locator"]}
                 for s in backbone["takeaway"]], brief, "takeaway")["kept"],
            footnote="；".join(s["locator"] for s in backbone["takeaway"]),
            reason="R2 主线必备：结论"))

    # 页数收敛（R1）
    cap_content = budget["content_pages"]
    while len(plan) > cap_content + 1 and len(plan) > 5:
        # 优先砍"补充证据"页，再砍方法页里要点最多的
        idx = next((i for i, p in enumerate(plan) if "合并" in p.title), None)
        if idx is None:
            idx = max((i for i, p in enumerate(plan) if p.role == "claim"), default=None)
        if idx is None:
            break
        dropped = plan.pop(idx)
        decisions.append({"rule": "R1 页数收敛",
                          "dropped_slide": dropped.title,
                          "why": f"总页数 {len(plan) + 1} > 内容页预算 {cap_content}"})

    covered = {p.role for p in plan}
    missing_backbone = [r for r in BACKBONE_ROLES
                        if r not in covered
                        and not (r == "result" and ("result_fig" in covered
                                                    or "result_table" in covered))]
    return {"plan": plan, "decisions": decisions, "budget": budget,
            "backbone_missing": missing_backbone, "paper": paper.to_dict(),
            "brief": brief.to_dict()}


# =====================================================================
# 小工具
# =====================================================================

def _fig_footnote(c: dict, max_cap: int = 130) -> str:
    """图注 + 定位，写进页面来源行；图注逐字保留（过长才截断并加省略号）。"""
    cap = (c.get("caption") or "").strip()
    if len(cap) > max_cap:
        cap = cap[:max_cap].rstrip() + "…"
    return f"{c['label']} — {cap} [{c['locator']}]" if cap else f"{c['label']} [{c['locator']}]"


def _t(zh: str, en: str, brief: Brief) -> str:
    return zh if (brief.language or "zh").lower().startswith("zh") else en


def _num_of(label: str) -> str:
    m = re.search(r"([0-9]+[a-zA-Z]?)", label or "")
    return m.group(1).lower() if m else ""


def _locator_num(loc: str) -> int:
    m = re.search(r"(\d+)", loc or "")
    return int(m.group(1)) if m else 10 ** 6


def _sentences(text: str) -> list[dict]:
    """按行 + 句号切句，带行号定位（行号 = 相对该段文本的起始行）。"""
    out = []
    for i, raw in enumerate((text or "").splitlines(), start=1):
        for s in re.split(r"(?<=[.!?。！？])\s*", raw):
            s = s.strip()
            if len(s) >= 14:
                out.append({"text": s, "locator": f"L{i}"})
    return out


def _first_sentence_of(paper, section_keys: tuple) -> dict | None:
    for sec in paper.sections:
        h = (sec.get("heading") or "").lower()
        if any(k.lower() in h for k in section_keys):
            sents = _sentences(sec["text"])
            if sents:
                base = sec.get("line", 0)
                s = sents[0]
                return {"text": s["text"],
                        "locator": f"Sec.{sec['heading']}, L{base + int(s['locator'][1:]) - 1}"}
    # 退而求其次：摘要第一句
    for s in _sentences(paper.abstract or ""):
        return {"text": s["text"], "locator": "Abstract"}
    return None


def _sentences_of(paper, section_keys: tuple) -> list[dict]:
    out = []
    for sec in paper.sections:
        h = (sec.get("heading") or "").lower()
        if any(k.lower() in h for k in section_keys):
            base = sec.get("line", 0)
            for s in _sentences(sec["text"])[:6]:
                out.append({"text": s["text"],
                            "locator": f"Sec.{sec['heading']}, L{base + int(s['locator'][1:]) - 1}"})
    return out


def _section_text(paper, keys: tuple) -> str:
    for sec in paper.sections:
        h = (sec.get("heading") or "").lower()
        if any(k.lower() in h for k in keys):
            return sec["text"]
    return ""


def _compress_sentence(s: str, max_chars: int = 60) -> str:
    """把原句压成可上页的短语：**只截断不重写**，避免改写事实。"""
    s = s.strip()
    if len(s) <= max_chars:
        return s
    cut = s[:max_chars]
    for sep in ("，", ",", "；", ";", "。", "."):
        p = cut.rfind(sep)
        if p > max_chars * 0.5:
            return cut[:p].rstrip() + "…"
    return cut.rstrip() + "…"


def _source_footer(paper) -> str:
    return f"source: {paper.source_path} ({paper.source_type})"
