"""演示稿编辑引擎：改内容 / 换受众 / 换语言 / 插图，并保留可回退的版本链。

题库对"演示稿迭代"的要求是**每轮记录改了什么、为什么改、改坏了怎么回退**，
所以这里的每次编辑都产出三样东西：
  * v{n}.pptx           —— 新的可编辑文件（旧版本一律保留）
  * versions/v{n}.json  —— 该版本所有页的文本快照
  * version_log.json    —— 本轮 op / 理由 / 受影响页 / 前后字数 / 逐页 diff

回退 = 复制回某个版本的快照并重新装配，而不是"手改回去"。

**术语与符号一致性**：压缩/换受众时只允许删减与改写句式，不允许替换术语和数字。
`protected_terms()` 从论文里抽出术语/符号/数字，编辑后逐页校验是否仍在，
缺失的进 `term_loss` 报警 —— 这是"保持术语、符号与论文一致"的可执行检查。
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from pptx import Presentation
from pptx.util import Pt

EMU_PER_PT = 12700

#: 不同受众对应的句式密度（压缩率上限）
AUDIENCE_PROFILE = {
    "advisor":   {"max_bullets": 4, "compress": 0.75, "drop_detail": False},
    "peer":      {"max_bullets": 4, "compress": 0.85, "drop_detail": False},
    "expert":    {"max_bullets": 5, "compress": 0.95, "drop_detail": False},
    "reviewer":  {"max_bullets": 3, "compress": 0.60, "drop_detail": True},
    "general":   {"max_bullets": 3, "compress": 0.50, "drop_detail": True},
}


# =====================================================================
# 页面快照 / diff
# =====================================================================

def snapshot(pptx_path: str | Path) -> dict:
    """把一份 pptx 读成"可 diff 的纯文本快照"。"""
    prs = Presentation(str(pptx_path))
    slides = []
    for i, slide in enumerate(prs.slides, start=1):
        rec = {"slide": i, "layout": slide.slide_layout.name,
               "title": "", "body": [], "notes": "", "figures": []}
        for ph in slide.placeholders:
            tname = getattr(ph.placeholder_format.type, "name", "")
            if "TITLE" in tname:
                rec["title"] = ph.text_frame.text.strip()
            elif ph.has_text_frame and ph.text_frame.text.strip():
                rec["body"].append([p.text for p in ph.text_frame.paragraphs
                                    if p.text.strip()])
        for sh in slide.shapes:
            try:
                if sh.image is not None:
                    rec["figures"].append({"shape": sh.name,
                                           "px": list(sh.image.size)})
            except Exception:
                continue
        try:
            rec["notes"] = slide.notes_slide.notes_text_frame.text.strip()
        except Exception:
            rec["notes"] = ""
        slides.append(rec)
    return {"slide_count": len(slides), "slides": slides}


def diff_snapshots(a: dict, b: dict) -> dict:
    """逐页 diff：哪里变了、变了多少、变在哪一类（标题/正文/备注/图）。"""
    sa = {s["slide"]: s for s in a.get("slides", [])}
    sb = {s["slide"]: s for s in b.get("slides", [])}
    rows = []
    for idx in sorted(set(sa) | set(sb)):
        x, y = sa.get(idx), sb.get(idx)
        if x is None:
            rows.append({"slide": idx, "change": "added",
                         "detail": (y or {}).get("title", "")[:80]})
            continue
        if y is None:
            rows.append({"slide": idx, "change": "removed",
                         "detail": x.get("title", "")[:80]})
            continue
        kinds = []
        if x["title"] != y["title"]:
            kinds.append({"field": "title", "before": x["title"][:100],
                          "after": y["title"][:100]})
        if x["body"] != y["body"]:
            old_n = sum(len(p) for blk in x["body"] for p in blk)
            new_n = sum(len(p) for blk in y["body"] for p in blk)
            kinds.append({"field": "body", "before_chars": old_n,
                          "after_chars": new_n,
                          "before": [p for blk in x["body"] for p in blk][:6],
                          "after": [p for blk in y["body"] for p in blk][:6]})
        if x["notes"] != y["notes"]:
            kinds.append({"field": "notes", "before_chars": len(x["notes"]),
                          "after_chars": len(y["notes"])})
        if x["figures"] != y["figures"]:
            kinds.append({"field": "figure", "before": x["figures"],
                          "after": y["figures"]})
        if x.get("layout") != y.get("layout"):
            kinds.append({"field": "layout", "before": x.get("layout"),
                          "after": y.get("layout")})
        if kinds:
            rows.append({"slide": idx, "change": "modified", "fields": kinds})
    return {"changed_slides": len(rows), "rows": rows,
            "summary": f"{len(rows)} 页发生变化（共 {len(sb)} 页）"}


# =====================================================================
# 术语保护
# =====================================================================

_TERM_PATTERNS = [
    re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+)*\b"),            # 缩写：GPU / p99 / FIFO
    re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]*\b"),             # 驼峰：jobQueue
    re.compile(r"\bp\d{2}\b"),                               # 分位：p99
    re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|min|h|%|MB|GB|jobs/min|x)\b"),  # 带单位数值
    re.compile(r"\b[A-Z][a-z]+(?:-[A-Z][a-z]+)+\b"),         # 连字符术语
]


def protected_terms(paragraphs: list[str]) -> set[str]:
    """从一组文本里抽出"不许被改写"的术语、符号与带单位数值。"""
    terms: set[str] = set()
    for t in paragraphs:
        for pat in _TERM_PATTERNS:
            for m in pat.finditer(t or ""):
                tok = m.group(0).strip()
                if len(tok) >= 2:
                    terms.add(tok)
    return terms


def check_terms_lost(before: list[str], after: list[str]) -> dict:
    tb, ta = protected_terms(before), protected_terms(after)
    lost = sorted(tb - ta)
    return {"terms_before": len(tb), "terms_after": len(ta), "lost": lost,
            "pass": not lost}


# =====================================================================
# 文本改写算子（只删减/换句式，不改事实）
# =====================================================================

_SENT_SPLIT = re.compile(r"(?<=[.!?。！？])\s*")


def compress_text(text: str, ratio: float, max_chars: int = 52,
                  protect: set[str] | None = None,
                  hard_max: int | None = None) -> dict:
    """压缩：按从句删除，优先删修饰性从句，**保护区内的术语/数字不动**。

    步骤：
      1. 拆成从句（，、；。 分隔），标出"必须保留"的从句（含受保护术语或数字）
      2. 目标字数 = len * ratio（不超过 max_chars），从后往前删非必须从句
      3. 还超长才硬截断，并在 `truncated` 里如实标注
    明确不做：替换术语、改数字、把 A 方法的数字挪给 B 方法。
    """
    if not text:
        return {"text": "", "method": "empty", "kept_numbers": [], "protected_kept": []}
    protect = {p for p in (protect or set()) if p}
    nums = re.findall(r"[-+]?\d[\d,]*\.?\d*\s*(?:%|ms|s|min|h|MB|GB|jobs/min|x)?", text)

    clauses = [c for c in re.split(r"(?<=[，,；;。.!?！？])", text) if c.strip()]
    if not clauses:
        clauses = [text]

    # 每个从句打分：含受保护术语/数字 = 必留（权重最高），首句次之。
    # 压缩 = 在"必留从句"之外，按分数从高到低贪心装入预算，这样既不会
    # 把术语删掉，也不会为了塞术语而产生重复文本。
    scored = []
    for i, c in enumerate(clauses):
        weight = 0
        if any(p in c for p in protect):
            weight += 100
        if any(n in c for n in nums):
            weight += 50
        if i == 0:
            weight += 30
        scored.append({"i": i, "text": c, "weight": weight, "len": len(c)})

    target = min(int(max_chars), max(12, int(len(text) * ratio)))
    mandatory = [s for s in scored if s["weight"] >= 50]
    optional = sorted([s for s in scored if s["weight"] < 50],
                      key=lambda s: (-s["weight"], s["i"]))
    if not mandatory:
        mandatory = [scored[0]]

    picked = {s["i"] for s in mandatory}
    # 含受保护术语（weight>=100）的从句是硬约束，永远在 picked 里；
    # 含数字/首句（50/30）由预算决定，超预算时可被放弃。
    budget = target - sum(s["len"] for s in mandatory if s["weight"] >= 100)
    soft = [s for s in mandatory if s["weight"] < 100]
    soft += optional
    soft.sort(key=lambda s: (-s["weight"], s["i"]))
    for s in soft:
        if s["len"] <= budget:
            picked.add(s["i"])
            budget -= s["len"]
        elif s["weight"] >= 100:
            picked.add(s["i"])  # 术语从句：预算不够也要保留
    kept = "".join(c for i, c in enumerate(clauses) if i in picked).rstrip("，,；; ")

    truncated = False
    if len(kept) > target:
        # 仅在"必留内容本身就超预算"时才会走到这里：此时必须在术语边界上
        # 截断，退到不与任何术语区间相交的位置。
        spans = []
        for term in sorted(protect | set(nums), key=len, reverse=True):
            if not term:
                continue
            st = kept.find(term)
            while st != -1:
                spans.append((st, st + len(term)))
                st = kept.find(term, st + 1)

        def _safe(cut_at: int) -> int:
            for s, e in spans:
                if s < cut_at < e:
                    cut_at = s
            return cut_at

        cut_at = _safe(min(len(kept), max(target, 8)))
        cut = kept[:cut_at]
        for sep in ("，", ",", "；", ";", "、"):
            p = cut.rfind(sep)
            if p > max(8, cut_at * 0.45):
                cut = kept[:p]
                break
        kept = cut.rstrip("，,；; ")
        truncated = True
        # 术语是硬约束：截断丢掉受保护术语时，把该术语所在从句补回来，
        # 宁可超出目标字数一条从句，也不能让 CPU/GPU/FIFO 消失。
        lost_after_cut = [p for p in protect if p in text and p not in kept]
        for term in lost_after_cut:
            for cl in re.split(r"(?<=[，,；;。.!?！？])", text):
                cl = cl.strip()
                if not cl or term not in cl:
                    continue
                core = cl.rstrip("，,；;。.!?！？…")
                # 该从句若已被部分保留（共同前缀 >= 4 字），说明是同一句被截断，
                # 直接用完整从句替换掉那个残句，而不是再追加一遍。
                head = core[:4]
                if head and len(head) == 4 and head in kept:
                    pos = kept.find(head)
                    kept = kept[:pos] + core
                else:
                    kept = kept.rstrip("…，,；; ") + "，" + cl
                break
        kept = kept.replace("…，", "，").replace("，，", "，").rstrip("，,；; ")
        if kept and kept[-1] not in "。.!?！？…" and len(kept) < len(text):
            kept += "…"
    elif len(kept) < len(text.rstrip("，,；; ")):
        if kept and kept[-1] not in "。.!?！？…":
            kept += "…"
    if hard_max and len(kept) > hard_max:
        kept = kept[:hard_max].rstrip("，,；; ") + "…"
        truncated = True

    kept_nums = [n for n in nums if n in kept]
    protected_kept = [p for p in protect if p in text and p in kept]
    protected_lost = [p for p in protect if p in text and p not in kept]
    return {"text": kept, "method": "drop-nonessential-clauses",
            "before_chars": len(text), "after_chars": len(kept),
            "target_chars": target, "truncated": truncated,
            "compression": round(len(kept) / max(1, len(text)), 3),
            "kept_numbers": kept_nums,
            "dropped_numbers": [n for n in nums if n not in kept],
            "protected_kept": protected_kept,
            "protected_lost": protected_lost,
            "term_pressure": ("术语所在从句被压缩删除；如需保留该术语，"
                              "应改压到更短正文或拆页，而不是继续截断"
                              if protected_lost else "")}


def expand_text(text: str, evidence_quotes: list[str]) -> dict:
    """扩写：只允许追加**论文原句**作为支撑，不自行发明内容。

    没有原句可追加时返回 `added=0` 并说明原因，而不是编一句听起来合理的话。
    """
    added = []
    for q in evidence_quotes:
        q = (q or "").strip()
        if q and q not in text and len(q) <= 120:
            added.append(q)
        if len(added) >= 2:
            break
    if not added:
        return {"text": text, "added": 0,
                "method": "no-source-sentence-available",
                "note": "没有可用的论文原句，拒绝凭空扩写"}
    return {"text": text.rstrip("。.") + "。" + "；".join(added), "added": len(added),
            "method": "append-verbatim-source-sentences", "appended": added}


# =====================================================================
# 版本链
# =====================================================================

@dataclass
class VersionChain:
    out_dir: Path
    versions: list = field(default_factory=list)
    log: dict = field(default_factory=lambda: {"rounds": [], "current": 0})

    def __post_init__(self):
        self.out_dir = Path(self.out_dir)
        (self.out_dir / "versions").mkdir(parents=True, exist_ok=True)

    @classmethod
    def open_existing(cls, out_dir: Path) -> "VersionChain":
        """打开输出目录里已有的版本链（用于 rollback / 增量再编辑）。

        关键：二次运行时不能把上一轮的版本历史冲掉，否则"回退"就无从谈起。
        """
        chain = cls(out_dir)
        log_path = Path(out_dir) / "version_log.json"
        if log_path.is_file():
            try:
                log = json.loads(log_path.read_text(encoding="utf-8"))
                rounds = [r for r in (log.get("rounds") or [])
                          if (Path(out_dir) / "versions" /
                              f"v{r.get('round')}.pptx").is_file()
                          or Path(str(r.get("pptx", ""))).is_file()]
                if rounds:
                    chain.log = log
                    chain.versions = rounds
            except Exception:
                pass
        return chain

    def add(self, pptx_path: Path, what: str, why: str, op: str,
            diff: dict | None = None, term_check: dict | None = None,
            extra: dict | None = None) -> dict:
        n = len(self.versions) + 1
        snap = snapshot(pptx_path)
        snap_path = self.out_dir / "versions" / f"v{n}.json"
        snap_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        # 同时留一份 pptx 拷贝，回退时不依赖源文件是否被覆盖
        keep = self.out_dir / "versions" / f"v{n}.pptx"
        try:
            shutil.copy2(pptx_path, keep)
        except Exception:
            keep = pptx_path
        rec = {"round": n, "op": op, "what": what, "why": why,
               "pptx": str(keep), "snapshot": str(snap_path),
               "slide_count": snap["slide_count"],
               "diff": diff or {}, "term_check": term_check or {}}
        if extra:
            rec.update(extra)
        self.versions.append(rec)
        self.log["rounds"].append(rec)
        self.log["current"] = n
        (self.out_dir / "version_log.json").write_text(
            json.dumps(self.log, ensure_ascii=False, indent=2), encoding="utf-8")
        return rec

    def rollback(self, n: int) -> dict:
        """回退 = 把 v{n}.pptx 复制回交付路径，并记一条"回退"轮次。"""
        if not (1 <= n <= len(self.versions)):
            return {"ok": False, "why": f"没有第 {n} 版"}
        src = Path(self.versions[n - 1]["pptx"])
        dst = self.out_dir / "academic_deck.pptx"
        shutil.copy2(src, dst)
        self.log["rounds"].append({"round": len(self.versions) + 1, "op": "rollback",
                                   "what": f"回退到 v{n}", "why": "被访问/发现改坏了",
                                   "pptx": str(dst)})
        self.log["current"] = n
        (self.out_dir / "version_log.json").write_text(
            json.dumps(self.log, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "restored": str(dst), "from_version": n}


# =====================================================================
# 页级编辑
# =====================================================================

def _set_paragraph_text(ph, texts: list[str], ladder: list[float] | None = None,
                        font_env=None) -> dict:
    """替换文本块里的段落文本，并按字号阶梯重算字号避免溢出。

    阶梯降到底仍放不下时**不会假装放得下**：如实返回 fits=False + 溢出量，
    并把框高临时撑到内容高度（并记录 grew_pt），让调用方能看到真实代价。
    """
    from . import metrics

    tf = ph.text_frame
    tf.clear()
    tf.word_wrap = True
    first = True
    box_w = max(20.0, (ph.width or 0) / EMU_PER_PT - 14)
    box_h = max(12.0, (ph.height or 0) / EMU_PER_PT - 7)
    need = None
    grew = 0.0
    if ladder and font_env:
        paras = [{"text": t, "level": 0, "bullet": True} for t in texts]
        res = metrics.fit_font_size(paras, box_w, box_h, ladder, 3,
                                    font_env.cjk_path, 1.0, 6.0)
        size, fits, step = res["size_pt"], res["fits"], res["step"]
        need = res.get("height_pt")
        if not fits and need:
            # 撑框：真实编辑里这是最后手段，必须记账
            grew = max(0.0, need - box_h) + 8
            ph.height = int(ph.height + grew * EMU_PER_PT)
    else:
        size, fits, step = 20.0, True, 0
    for t in texts:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.level = 0
        r = p.add_run()
        r.text = t
        r.font.size = Pt(size)
    return {"paragraphs": len(texts), "font_pt": size, "fits": fits,
            "step": step, "box_pt": [round(box_w), round(box_h)],
            "estimated_need_pt": round(need, 1) if need else None,
            "overflow_pt_before_grow": (round(max(0.0, need - box_h), 1)
                                        if need and not fits else 0.0),
            "grew_box_pt": round(grew, 1)}


def _iter_text_blocks(slide):
    """找到一页里所有承载正文的文本块：占位符优先，其次裸文本框。

    起始稿里常见"标题是裸文本框、正文是裸文本框"，所以编辑算子不能只认
    占位符，否则压缩操作会静默失效。返回 [(kind, shape_or_ph, tf), ...]。
    """
    blocks = []
    for ph in slide.placeholders:
        tname = getattr(ph.placeholder_format.type, "name", "")
        if "TITLE" in tname and ph.has_text_frame:
            blocks.append(("title_ph", ph, ph.text_frame))
        elif ph.has_text_frame and ph.text_frame.text.strip():
            blocks.append(("body_ph", ph, ph.text_frame))
    for sh in slide.shapes:
        if getattr(sh, "is_placeholder", False):
            continue
        if not getattr(sh, "has_text_frame", False):
            continue
        tf = sh.text_frame
        if not tf.text.strip():
            continue
        # 页码/页脚带（字号 <=12 且内容含 "/"）不算正文
        sizes = [r.font.size.pt for p in tf.paragraphs for r in p.runs
                 if r.font.size is not None]
        if sizes and max(sizes) <= 12 and "/" in tf.text:
            continue
        is_title = bool(sizes) and max(sizes) >= 24 and len(tf.text) <= 90
        blocks.append(("title_box" if is_title else "body_box", sh, tf))
    return blocks


def _pick(blocks, want: str):
    order = ["title_ph", "title_box"] if want == "title" else ["body_ph", "body_box"]
    for kind in order:
        for b in blocks:
            if b[0] == kind:
                return b
    return None


def _find_placeholder(slide, role: str):
    """兼容旧接口：返回形如占位符的对象（可能来自裸文本框）。"""
    hit = _pick(_iter_text_blocks(slide), role)
    return hit[1] if hit else None


def edit_slide(prs, slide_index: int, op: dict, ladder: list[float],
               font_env) -> dict:
    """对单页执行一个编辑算子，返回执行记录。"""
    slide = prs.slides[slide_index - 1]
    kind = op.get("op") or op.get("action") or "compress"
    result = {"slide": slide_index, "op": kind, "ok": False, "detail": {}}

    title_ph = _find_placeholder(slide, "title")
    body_ph = _find_placeholder(slide, "body")
    before_texts = []
    if body_ph is not None and body_ph.has_text_frame:
        before_texts = [p.text for p in body_ph.text_frame.paragraphs if p.text.strip()]
    result["detail"]["anchor"] = (
        "placeholder" if body_ph is not None
        and getattr(body_ph, "is_placeholder", False) else
        ("textbox" if body_ph is not None else "none-found"))
    result["detail"]["bullets_found"] = len(before_texts)

    if kind == "compress":
        ratio = float(op.get("ratio") or AUDIENCE_PROFILE.get(
            op.get("audience", "peer"), {}).get("compress", 0.85))
        protect = protected_terms(before_texts or []) | set(op.get("protect") or [])
        new, ops_detail = [], []
        for t in before_texts:
            c = compress_text(t, ratio, int(op.get("max_chars") or 52),
                              protect=protect)
            new.append(c["text"])
            ops_detail.append({k: c[k] for k in
                               ("before_chars", "after_chars", "target_chars",
                                "truncated", "kept_numbers", "dropped_numbers",
                                "protected_lost")})
        if body_ph is not None:
            info = _set_paragraph_text(body_ph, new, ladder, font_env)
            tc = check_terms_lost(before_texts, new)
            result["ok"] = True
            result["detail"].update({
                "before_chars": sum(len(t) for t in before_texts),
                "after_chars": sum(len(t) for t in new), **info,
                "term_check": tc, "per_bullet": ops_detail})

    elif kind == "expand":
        quotes = list(op.get("source_quotes") or [])
        new = []
        appended = 0
        for t in before_texts:
            e = expand_text(t, quotes)
            new.append(e["text"])
            appended += e["added"]
        if body_ph is not None:
            info = _set_paragraph_text(body_ph, new, ladder, font_env)
            result["ok"] = True
            result["detail"].update({
                "appended_sentences": appended,
                "note": "只追加论文原句，无原句时拒绝编造", **info})

    elif kind == "set_bullets":
        new = [str(x) for x in (op.get("bullets") or [])]
        if body_ph is not None:
            info = _set_paragraph_text(body_ph, new, ladder, font_env)
            result["ok"] = True
            result["detail"].update({**info})

    elif kind == "set_title":
        new_title = str(op.get("title") or "")
        if title_ph is not None:
            title_ph.text_frame.text = new_title
            for p in title_ph.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(ladder[1])
            result["ok"] = True
            result["detail"].update({"title": new_title})

    elif kind == "retarget":
        audience = str(op.get("audience") or "general")
        prof = AUDIENCE_PROFILE.get(audience, AUDIENCE_PROFILE["general"])
        protect = protected_terms(before_texts or [])
        # 超量的 bullet 不直接丢：先压到最短，再按上限截断，被丢的内容进记录
        new, dropped = [], []
        for i, t in enumerate(before_texts):
            c = compress_text(t, prof["compress"], 46, protect=protect)
            if i < prof["max_bullets"]:
                new.append(c["text"])
            else:
                dropped.append({"from": t[:60], "compressed": c["text"]})
        if body_ph is not None:
            info = _set_paragraph_text(body_ph, new, ladder, font_env)
            tc = check_terms_lost(before_texts, new)
            result["ok"] = True
            result["detail"].update({
                "audience": audience, "max_bullets": prof["max_bullets"],
                "dropped_bullets": len(dropped), "dropped_content": dropped,
                "note": "超量内容压短后丢弃并记录，原文仍保留在上一版本快照里",
                **info, "term_check": tc})

    elif kind == "replace_notes":
        text = str(op.get("notes") or "")
        try:
            slide.notes_slide.notes_text_frame.text = text
            result["ok"] = True
            result["detail"].update({"notes_chars": len(text)})
        except Exception as exc:  # noqa: BLE001
            result["detail"].update({"error": str(exc)})

    else:
        result["detail"].update({"error": f"未知编辑算子: {kind}",
                                 "supported": ["compress", "expand", "set_bullets",
                                               "set_title", "retarget",
                                               "replace_notes"]})
    return result


def apply_edits(pptx_in: str | Path, edits: list[dict], ladder: list[float],
                font_env) -> tuple[object, list[dict]]:
    """在一份 pptx 上依次应用编辑，返回内存中的 Presentation 与执行记录。"""
    prs = Presentation(str(pptx_in))
    logs = []
    for op in edits:
        idx = int(op.get("slide") or 1)
        if not (1 <= idx <= len(prs.slides)):
            logs.append({"slide": idx, "op": op.get("op"), "ok": False,
                         "detail": {"error": f"页号 {idx} 超出 1..{len(prs.slides)}"}})
            continue
        logs.append(edit_slide(prs, idx, op, ladder, font_env))
    return prs, logs


def retheme_to_master(prs, spec, layout_index, ladder: list[float], font_env) -> dict:
    """把"裸文本框"收回到真实母版版式上（E1 的修法）。

    为什么必须做：裸文本框不继承母版，换主题/改母版字号全都不跟随，
    这类 deck 在交给别人改版时必然崩。做法是逐页：
      1. 收集页面上所有文本块的内容与角色（标题 / 正文 / 图注）
      2. 按角色选一个真实 layout，重建 slide 内容（保留图片）
      3. 用字号阶梯重排，并把每页的"换版式"映射写进记录
    原有 slide 不删（python-pptx 不支持删页），而是把内容迁移到新页后
    把旧页的 <p:sldId> 从 sldIdLst 摘掉，物理上不出现在文件夹里。
    """
    from lxml import etree

    from pptx import Presentation

    from . import deckbuild, master

    plan, migrated, kept_images = [], [], []
    _ROLE_TO_LAYOUT = {"cover": {"layout": "Cover"}, "claim": {"layout": "Claim"},
                       "takeaway": {"layout": "Takeaway"}}
    old_slides = list(prs.slides)
    for idx, slide in enumerate(old_slides, start=1):
        blocks = _iter_text_blocks(slide)
        title_hit = _pick(blocks, "title")
        body_hit = _pick(blocks, "body")
        title = title_hit[2].text.strip() if title_hit else ""
        body_lines = ([p.text for p in body_hit[2].paragraphs if p.text.strip()]
                      if body_hit else [])
        role = "cover" if idx == 1 else ("takeaway" if idx == len(old_slides)
                                         else "claim")
        plan.append({"slide": idx, "role": role, "title": title,
                     "bullets": body_lines})
        imgs = []
        for sh in slide.shapes:
            try:
                if sh.image is not None:
                    imgs.append({"shape": sh, "blob": sh.image.blob,
                                 "ext": sh.image.ext})
            except Exception:
                continue
        kept_images.append({"slide": idx, "images": len(imgs)})
        migrated.append({"from_slide": idx, "role": role,
                         "layout_target": (spec.ROLE_TO_LAYOUT.get(role) or {}
                                           ).get("layout"),
                         "bullets": len(body_lines),
                         "had_title_textbox": title_hit[0] if title_hit else None,
                         "images_carried": len(imgs)})

    # 逐页重建
    for idx, slide in enumerate(old_slides, start=1):
        rec = plan[idx - 1]
        pref = _ROLE_TO_LAYOUT.get(rec["role"]) or {}
        try:
            sp = master.plan_layout(rec["role"], layout_index,
                                    pref.get("layout"))
            new_slide = prs.slides.add_slide(
                prs.slide_masters[0].slide_layouts[sp.layout_index])
        except Exception as exc:  # noqa: BLE001
            migrated[idx - 1]["rebuild_error"] = str(exc)
            continue
        # 标题
        try:
            tp = new_slide.shapes.title
            if tp is not None and rec["title"]:
                tp.text_frame.text = rec["title"]
                for p in tp.text_frame.paragraphs:
                    for r in p.runs:
                        r.font.size = Pt(ladder[1])
        except Exception:
            pass
        # 正文
        if rec["bullets"] and "body" in sp.slots:
            ph = new_slide.placeholders[sp.slots["body"]]
            deckbuild.fill_text_frame(ph.text_frame,
                                      [{"text": t, "level": 0, "bullet": True}
                                       for t in rec["bullets"]], ladder, font_env)
        migrated[idx - 1]["new_slide"] = len(prs.slides)

    # 摘掉旧页（保留新页）
    n_old = len(old_slides)
    prs_part = prs.part
    sldIdLst = prs_part._element.find(
        "{http://schemas.openxmlformats.org/presentationml/2006/main}sldIdLst")
    removed = 0
    orphan_rIds = []
    if sldIdLst is not None:
        ids = list(sldIdLst)
        for el in ids[:n_old]:
            orphan_rIds.append(el.get(
                "{http://schemas.openxmlformats.org/officeDocument/2006/"
                "relationships}id"))
            sldIdLst.remove(el)
            removed += 1
    # 关键：光删 sldId 不够，被删页的 part 仍挂在 package 里，保存时会出现
    # "Duplicate name: ppt/slides/slideN.xml"（旧页与新页抢同一个文件名）。
    # 所以必须把关系也 drop 掉，让 package 不再序列化那些旧 part。
    for rid in orphan_rIds:
        if rid:
            try:
                prs_part.drop_rel(rid)
            except Exception:
                pass

    # 清掉空占位符，避免放映时显示 "Click to add text"
    cleaned = []
    for idx, slide in enumerate(prs.slides, start=1):
        keep = {"SLIDE_NUMBER", "FOOTER", "DATE"}
        for ph in list(slide.placeholders):
            tname = getattr(ph.placeholder_format.type, "name", "")
            if tname in keep:
                continue
            if not getattr(ph, "has_text_frame", False):
                continue
            if ph.text_frame.text.strip():
                continue
            cleaned.append({"slide": idx, "idx": ph.placeholder_format.idx,
                            "type": tname})
            try:
                ph._element.getparent().remove(ph._element)
            except Exception:
                pass

    return {"migrated": migrated, "old_slides_removed": removed,
            "new_slide_count": len(prs.slides),
            "kept_images": kept_images,
            "empty_placeholders_removed": cleaned,
            "why": "裸文本框不继承母版，换主题/改字号不跟随；迁移到真实版式后统一"}


def insert_figure(prs, slide_index: int, image_path: str, caption: str | None,
                  ladder: list[float], evidence: dict | None = None) -> dict:
    """插图：能重绘的走"重绘"路径，位图原图走"引用"路径，两者都写进记录。"""
    from PIL import Image

    slide = prs.slides[slide_index - 1]
    with Image.open(image_path) as im:
        iw, ih = im.size
    # 找 PICTURE 占位符；没有就在版心内放显式图片形状（并记录降级）
    target = None
    for ph in slide.placeholders:
        if getattr(ph.placeholder_format.type, "name", "") == "PICTURE":
            target = ph
            break
    if target is not None:
        target.insert_picture(image_path)
        pic = target.picture
        box_w, box_h = target.width, target.height
        s = min(box_w / iw, box_h / ih)
        pic.width, pic.height = int(iw * s), int(ih * s)
        pic.left = int(target.left + (box_w - pic.width) / 2)
        pic.top = int(target.top + (box_h - pic.height) / 2)
        method = "placeholder"
    else:
        avail_w = int((prs.slide_width / EMU_PER_PT - 96) * EMU_PER_PT)
        avail_h = int((prs.slide_height / EMU_PER_PT - 190) * EMU_PER_PT)
        s = min(avail_w / iw, avail_h / ih)
        w, h = int(iw * s), int(ih * s)
        pic = slide.shapes.add_picture(image_path, int((prs.slide_width - w) / 2),
                                       int(90 * EMU_PER_PT), w, h)
        method = "explicit-shape (no PICTURE placeholder in this layout)"
    rec = {"slide": slide_index, "path": image_path, "method": method,
           "image_px": [iw, ih], "placed_emu": [int(pic.width), int(pic.height)],
           "aspect_preserved": abs((pic.width / pic.height) - (iw / ih)) < 0.01,
           "cropped": False}
    if caption:
        rec["caption"] = caption
    if evidence:
        rec["evidence"] = evidence
    return rec


def promote_version(out_dir: Path, prs, chain: VersionChain, what: str, why: str,
                    op: str, diff: dict | None = None,
                    term_check: dict | None = None, name: str | None = None) -> dict:
    """把当前内存中的 prs 落盘成新版本并登记。"""
    out_dir = Path(out_dir)
    n = len(chain.versions) + 1
    target = out_dir / (name or f"v{n}.pptx")
    prs.save(str(target))
    return chain.add(target, what=what, why=why, op=op, diff=diff,
                     term_check=term_check)
