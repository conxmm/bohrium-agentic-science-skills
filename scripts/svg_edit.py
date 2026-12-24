#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""svg_edit —— 对底图 SVG 做"手术式"文字替换：只动目标 text 节点，其余字节不动。

这是"除目标标签外，图形结构、颜色、指示关系保持不变"最强的实现方式：
不是"重新画一遍希望看起来一样"，而是**原文件里只替换被点名的那几个 text 节点**，
并事后计算"非文本图元的序列化哈希"是否与原文一致。

对外的三个能力：
    parse(svg_text)  -> {"prolog", "nodes":[{kind, raw, attrs, text}], "epilog"}
    replace_texts(doc, edits) -> (new_svg, journal)
    structure_signature(svg_text) -> {"non_text_sha", "counts", "colors"}
"""
from __future__ import annotations

import hashlib
import re
from xml.sax.saxutils import escape

_TAG_RE = re.compile(r"<([a-zA-Z][\w:-]*)\b[^>]*?/?>(?:.*?</\1>)?", re.S)
_TEXT_RE = re.compile(r"<text\b([^>]*?)/?>(.*?)</text>", re.S)
_TSPAN_RE = re.compile(r"<tspan\b([^>]*?)>(.*?)</tspan>", re.S)
_ATTR_RE = re.compile(r'([\w:-]+)\s*=\s*"([^"]*)"')


def _attrs(s: str) -> dict:
    return dict(_ATTR_RE.findall(s or ""))


def _unescape(s: str) -> str:
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
            .replace("&apos;", "'").replace("&amp;", "&"))


def normalize_text(s: str) -> str:
    """匹配用归一化：折叠空白、统一破折号与微符号，避免"看起来一样却匹配不上"。"""
    s = (s or "").replace("\u00b5", "\u03bc").replace("\u2212", "-")
    s = s.replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", s).strip().lower()


def parse(svg_text: str) -> dict:
    """把 SVG 拆成 "非文本片段" 与 "text 节点"，保留原始顺序以便原样回填。"""
    nodes = []
    pos = 0
    for m in _TEXT_RE.finditer(svg_text):
        if m.start() > pos:
            nodes.append({"kind": "raw", "raw": svg_text[pos:m.start()]})
        inner = m.group(2)
        tspans = []
        for t in _TSPAN_RE.finditer(inner):
            ta = _attrs(t.group(1))
            ta["text"] = _unescape(t.group(2)).strip()
            tspans.append(ta)
        node = {
            "kind": "text",
            "raw": m.group(0),
            "attrs": _attrs(m.group(1)),
            "tspans": tspans,
            "text": _unescape(re.sub(r"<[^>]+>", "", inner)).strip(),
            "has_tspans": bool(tspans),
        }
        nodes.append(node)
        pos = m.end()
    if pos < len(svg_text):
        nodes.append({"kind": "raw", "raw": svg_text[pos:]})
    return {"nodes": nodes}


def replace_texts(doc: dict, edits: list[dict]) -> tuple[str, list[dict]]:
    """执行替换。

    ``edits`` 每项::

        {
          "match": "原始标签文本（归一化后匹配）",
          "rows":  [{"text": "第一行", "lang": "zh"}, ...],
          "size":  12.0,            # 可选，不给就沿用原 font-size
          "anchor": "middle",       # 可选
          "box":   {"x":..}          # 可选，用于记录
        }
    返回 (新 SVG 文本, 变更日志)。
    """
    journal: list[dict] = []
    out_parts: list[str] = []
    used = set()
    for node in doc["nodes"]:
        if node["kind"] != "text":
            out_parts.append(node["raw"])
            continue
        idx = next((i for i, e in enumerate(edits)
                    if i not in used and _matches(node, e.get("match"))), None)
        if idx is None:
            out_parts.append(node["raw"])
            continue
        used.add(idx)
        edit = edits[idx]
        new_raw = _build_text_node(node, edit)
        out_parts.append(new_raw)
        journal.append({
            "label_id": edit.get("label_id"),
            "match": edit.get("match"),
            "old_text": node["text"],
            "new_text": " / ".join(r["text"] for r in edit.get("rows") or []),
            "changed": new_raw != node["raw"],
            "box": edit.get("box"),
        })
    return "".join(out_parts), journal


def _matches(node: dict, needle: str | None) -> bool:
    if not needle:
        return False
    a = normalize_text(node["text"])
    b = normalize_text(needle)
    if not b:
        return False
    return a == b or b in a or a in b


def _build_text_node(node: dict, edit: dict) -> str:
    """生成替换后的 <text> 节点：保留原属性，只改内容/字号/锚点/位置/字族。

    若原节点带 ``transform``（典型：竖排的坐标轴名 ``rotate(-90)``），
    **不覆盖 x/y**：旋转的支点由原坐标决定，改了位置会让文字跑到别处或变横排。
    """
    attrs = dict(node["attrs"])
    has_transform = "transform" in attrs
    rows = edit.get("rows") or []
    texts = [r.get("text", "") for r in rows] or [node["text"]]
    if edit.get("size"):
        attrs["font-size"] = _fmt(edit["size"])
    if edit.get("anchor"):
        attrs["text-anchor"] = edit["anchor"]
    if edit.get("font_family"):
        attrs["font-family"] = edit["font_family"]
    if not has_transform:
        if edit.get("x") is not None:
            attrs["x"] = _fmt(edit["x"])
        if edit.get("first_y") is not None:
            attrs["y"] = _fmt(edit["first_y"])
    if edit.get("fill"):
        attrs["fill"] = edit["fill"]
    attrs["data-label-id"] = str(edit.get("label_id") or "")
    if len(texts) == 1:
        return f"<text{_attrs_str(attrs)}>{escape(texts[0])}</text>"
    x = attrs.get("x")
    line_adv = edit.get("line_advance") or 0
    inner = []
    for i, row in enumerate(rows):
        dy = 0 if i == 0 else line_adv
        inner.append(f'<tspan x="{x}" dy="{_fmt(dy)}" '
                     f'data-lang="{escape(row.get("lang") or "")}">'
                     f'{escape(row.get("text", ""))}</tspan>')
    return f"<text{_attrs_str(attrs)}>{''.join(inner)}</text>"


def _fmt(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    s = f"{f:.2f}"
    return s[:-3] if s.endswith(".00") else s


def _attrs_str(d: dict) -> str:
    parts = []
    for k, v in d.items():
        if v is None:
            continue
        parts.append(f' {k}="{escape(str(v), {chr(34): "&quot;"})}"')
    return "".join(parts)


# --------------------------------------------------------------------------- #
# 结构守恒证明
# --------------------------------------------------------------------------- #
def structure_signature(svg_text: str) -> dict:
    """非文本图元的签名：用于证明"除了文字，其它都没变"。"""
    no_text = _TEXT_RE.sub("", svg_text or "")
    colors = sorted({c.lower() for c in re.findall(r"#[0-9a-fA-F]{3,8}\b", no_text)})
    counts = {}
    for tag in ("rect", "circle", "ellipse", "line", "path", "polygon", "polyline",
                "image", "use", "g", "marker"):
        counts[tag] = len(re.findall(rf"<{tag}\b", no_text))
    return {
        "non_text_sha256_16": hashlib.sha256(no_text.encode("utf-8")).hexdigest()[:16],
        "counts": counts,
        "colors": colors,
        "bytes": len(no_text.encode("utf-8")),
    }


def compare_structure(before_svg: str, after_svg: str) -> dict:
    a = structure_signature(before_svg)
    b = structure_signature(after_svg)
    diff_counts = {k: [a["counts"].get(k), b["counts"].get(k)]
                   for k in set(a["counts"]) | set(b["counts"])
                   if a["counts"].get(k) != b["counts"].get(k)}
    added = sorted(set(b["colors"]) - set(a["colors"]))
    removed = sorted(set(a["colors"]) - set(b["colors"]))
    # 文本变化会让"non_text_sha"不同吗？不会——它已剥掉 text 节点，
    # 但 tspan 的 x/dy 也在 text 内部，所以会被一起剥掉。
    return {
        "metric": "graphics_preserved",
        "non_text_identical": a["non_text_sha256_16"] == b["non_text_sha256_16"],
        "sha_before": a["non_text_sha256_16"],
        "sha_after": b["non_text_sha256_16"],
        "count_diff": diff_counts,
        "colors_added": added,
        "colors_removed": removed,
        "ok": not diff_counts and not added and not removed,
        "note": "非文本图元序列化后逐字节比对（text 节点整块剔除后再比）",
    }
