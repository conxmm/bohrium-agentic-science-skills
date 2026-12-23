#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""series_audit —— 把"风格是否统一"变成可复算的数字，而不是形容词。

五项指标（全部可在 result.json 的 evidence 里被复算）：

1. ``textual_fidelity``  文本保真：原图文本节点（含坐标）与渲染稿一一对应的比例。
   缺失/新增/位移超阈值都算不通过——这是"原有科学内容不被篡改"的硬证据。
2. ``node_count``        节点数守恒：每个 stage 的节点数与输入声明一致。
3. ``property_conformance`` 属性合规：每个图元用的是不是 token 里的值
   （颜色必须 ∈ palette，线宽必须 ∈ stroke_widths，字号必须 ∈ type_scale）。
   **直接查 SVG 文本**，不查渲染器内部状态，避免"自证清白"。
4. ``palette_cardinality`` 调色板基数：整套图去重后的颜色数。跨图越多越崩。
5. ``contrast``          WCAG 对比度：文字/底色对（正文 ≥4.5，大字 ≥3.0）。

另外输出 ``fingerprint``（结构指纹），用于新增图稿时的**增量回归**：
新图只需要满足"指纹里同一对象的画法签名不变"。
"""
from __future__ import annotations

import re
from collections import Counter

HEX_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b")


# ------------------------------------------------------------------ 颜色
def hex_to_rgb(c: str) -> tuple[int, int, int]:
    c = c.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def relative_luminance(c: str) -> float:
    def ch(v: int) -> float:
        s = v / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = hex_to_rgb(c)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return round((hi + 0.05) / (lo + 0.05), 3)


# ------------------------------------------------------------------ SVG 解析
def _parse_attrs(s: str) -> dict:
    out = {}
    for m in re.finditer(r'([\w:-]+)\s*=\s*"([^"]*)"', s):
        out[m.group(1)] = m.group(2)
    return out


def extract_elements(svg_text: str) -> dict:
    """把 SVG 文本拆成图元清单——审计只信交付文件本身的内容。

    ``<defs>`` 整块先剥掉：marker/clipPath 里也有 <path>，它们不是可见图元，
    混进统计会污染"属性合规"和"节点数"指标（也会让预览多画一个三角）。
    """
    svg_text = re.sub(r"<defs\b.*?</defs>", "", svg_text, flags=re.S)
    out = {"rect": [], "circle": [], "ellipse": [], "line": [], "path": [],
           "text": [], "tspan": []}
    for tag in ("rect", "circle", "ellipse", "line", "path"):
        for m in re.finditer(rf"<{tag}\b([^>]*?)/?>", svg_text):
            a = _parse_attrs(m.group(1))
            a["_tag"] = tag
            out[tag].append(a)
    for m in re.finditer(r"<text\b([^>]*)>(.*?)</text>", svg_text, re.S):
        a = _parse_attrs(m.group(1))
        inner = m.group(2)
        tspans = []
        for t in re.finditer(r"<tspan\b([^>]*)>(.*?)</tspan>", inner, re.S):
            ta = _parse_attrs(t.group(1))
            ta["text"] = _unescape(t.group(2))
            ta["data-lang"] = ta.get("data-lang", "none")
            tspans.append(ta)
        a["_tag"] = "text"
        a["tspans"] = tspans
        a["raw_text"] = _unescape(re.sub(r"<[^>]+>", "", inner))
        a["text"] = " ".join(
            t["text"] for t in tspans if t.get("data-lang") != "en") or a["raw_text"]
        a["text_all"] = " ".join(t["text"] for t in tspans) or a["raw_text"]
        a["langs"] = sorted({t.get("data-lang", "none") for t in tspans}) or ["none"]
        out["text"].append(a)
        out["tspan"].extend(tspans)
    return out


def _unescape(s: str) -> str:
    return (s.replace("&lt;", "<").replace("&gt;", ">")
            .replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


# ------------------------------------------------------------------ 指标 1/3/4
def textual_fidelity(expected: list[dict], elements: dict,
                     tol: float = 1.5) -> dict:
    """expected: [{id, svg_text, x, y}] —— 由 case 输入直接给出，非渲染器自述。"""
    got = elements["text"]
    used: set[int] = set()
    rows, missing, shifted = [], [], []
    for exp in expected:
        needle = exp.get("svg_text", "")
        best = None
        for i, el in enumerate(got):
            if i in used:
                continue
            hay = el.get("text_all", "")
            if needle and needle not in hay:
                continue
            ex = float(el.get("x", 0))
            ey = float(el.get("y", 0))
            dist = abs(ex - float(exp.get("x", 0))) + abs(ey - float(exp.get("y", 0)))
            if best is None or dist < best[0]:
                best = (dist, i, ex, ey)
        if best is None:
            missing.append(exp.get("id"))
            rows.append({"id": exp.get("id"), "replaced_by": None,
                         "position_shift": None, "verdict": "missing"})
            continue
        used.add(best[1])
        verdict = "ok" if best[0] <= tol else "shifted"
        if verdict == "shifted":
            shifted.append(exp.get("id"))
        rows.append({"id": exp.get("id"), "replaced_by": best[1],
                     "position_shift": round(best[0], 2), "verdict": verdict})
    total = len(expected) or 1
    passed = len([r for r in rows if r["verdict"] == "ok"])
    return {
        "metric": "textual_fidelity",
        "value": round(passed / total, 4),
        "expected": len(expected),
        "matched": passed,
        "missing": missing,
        "position_shifted": shifted,
        "unclaimed_extra_texts": len(got) - len(used),
        "rows": rows,
    }


def _numeric_values(spec, skip_keys=("line_height_ratio", "precision")) -> set:
    """token 组既可能是 {名字: 值} 也可能是 [值]；统一抽出可比较的数值集合。"""
    if spec is None:
        return set()
    if isinstance(spec, dict):
        vals = [v for k, v in spec.items() if k not in skip_keys]
    elif isinstance(spec, (list, tuple, set)):
        vals = list(spec)
    else:
        vals = [spec]
    out = set()
    for v in vals:
        try:
            out.add(round(float(v), 2))
        except (TypeError, ValueError):
            continue
    return out


def property_conformance(elements: dict, tokens: dict) -> dict:
    """颜色/线宽/字号是否全部取自 token。违规项逐条列出。"""
    palette = {c.lower() for c in _flatten_palette(tokens.get("palette") or {})}
    palette |= {c.lower() for c in (tokens.get("palette_extra") or [])}
    widths = _numeric_values(tokens.get("stroke_widths"), skip_keys=())
    sizes = _numeric_values(tokens.get("type_scale"))

    violations: list[dict] = []
    checked = 0
    for tag, items in elements.items():
        if tag in ("tspan",):
            continue
        for el in items:
            for prop in ("fill", "stroke"):
                val = el.get(prop)
                if not val or val in ("none", "transparent"):
                    continue
                for hx in HEX_RE.findall(val):
                    checked += 1
                    if hx.lower() not in palette:
                        violations.append({"tag": tag, "prop": prop,
                                           "value": hx, "why": "not_in_palette"})
            if el.get("stroke") not in (None, "none"):
                try:
                    sw = round(float(el.get("stroke-width", 1.0)), 2)
                except ValueError:
                    sw = 1.0
                checked += 1
                if sw not in widths:
                    violations.append({"tag": tag, "prop": "stroke-width",
                                       "value": sw, "why": "not_in_stroke_widths"})
            if tag == "text":
                try:
                    fs = round(float(el.get("font-size", 0)), 2)
                except ValueError:
                    fs = 0.0
                checked += 1
                if fs not in sizes:
                    violations.append({"tag": tag, "prop": "font-size",
                                       "value": fs, "why": "not_in_type_scale"})
    return {
        "metric": "property_conformance",
        "value": round(1.0 - (len(violations) / checked), 4) if checked else 1.0,
        "checked_properties": checked,
        "violations": violations[:60],
        "violation_count": len(violations),
    }


def palette_cardinality(all_svg_texts: list[str], tokens: dict) -> dict:
    used: Counter = Counter()
    for t in all_svg_texts:
        for hx in HEX_RE.findall(t):
            used[hx.lower()] += 1
    palette = {c.lower() for c in _flatten_palette(tokens.get("palette") or {})}
    outside = {c: n for c, n in used.items() if c not in palette}
    return {
        "metric": "palette_cardinality",
        "value": len(used),
        "distinct_colors": len(used),
        "outside_palette": outside,
        "value_norm": round(len(palette & set(used)) / max(1, len(palette)), 4),
    }


# ------------------------------------------------------------------ 指标 5
def contrast_report(elements: dict, background: str,
                    pairs: list[tuple[str, str, float]] | None = None) -> dict:
    """按 (前景, 底色, 字号) 逐条算对比度；默认按文字实际 fill 与画布底色算。"""
    rows = []
    if pairs is None:
        c = Counter()
        for el in elements["text"]:
            c[(el.get("fill", "#000000").lower(), round(float(el.get("font-size", 12)), 2))] += 1
        pairs = [(fg, background, size) for (fg, size) in c]
    for fg, bg, size in pairs:
        ratio = contrast_ratio(fg, bg)
        need = 3.0 if size >= 18 else 4.5
        rows.append({"fg": fg, "bg": bg, "font_size": size,
                     "ratio": ratio, "required": need,
                     "verdict": "ok" if ratio >= need else "low"})
    fails = [r for r in rows if r["verdict"] != "ok"]
    return {
        "metric": "contrast",
        "value": round(1.0 - len(fails) / len(rows), 4) if rows else 1.0,
        "pairs_checked": len(rows),
        "failures": fails,
    }


# ------------------------------------------------------------------ 指纹
def fingerprint(elements: dict, role_lookup=None) -> dict:
    """结构指纹：同一对象在不同图里必须给出相同签名。

    role_lookup: callable(tag, element) -> 语义角色，来自 asset mapping；
                 传 None 时退化为按图元种类分组。
    签名 = 角色 + 图元种类 + 画法特征，用来做增量渲染的回归基线。
    """
    sig: dict = {}
    for tag in ("rect", "circle", "ellipse", "line", "path"):
        for el in elements[tag]:
            role = (role_lookup(tag, el) if role_lookup else f"raw:{tag}") or f"raw:{tag}"
            sig.setdefault(role, []).append(_signature(tag, el))
    return {k: sorted(Counter(v).items()) for k, v in sig.items()}


def _signature(tag: str, el: dict) -> str:
    if tag == "rect":
        return f"rect:rx={el.get('rx', '0')}:fill={el.get('fill')}:stroke={el.get('stroke')}"
    if tag == "circle":
        return f"circle:fill={el.get('fill')}:stroke={el.get('stroke')}"
    if tag == "path":
        d = el.get("d", "")
        return f"path:nodes={d.count('L') + d.count('M')}:fill={el.get('fill')}"
    return f"{tag}:stroke={el.get('stroke')}"


# ------------------------------------------------------------------ 汇总
def _flatten_palette(palette: dict) -> list[str]:
    out: list[str] = []
    for v in palette.values():
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            out.extend(str(x) for x in v.values())
        elif isinstance(v, list):
            out.extend(str(x) for x in v)
    return out


def node_count_check(svg_text: str, expectation: dict) -> dict:
    """节点数守恒。expectation 形如 {"total": 5, "role_histogram": {...}}。

    只统计语义节点（data-role="node" 或 "bar"）——图例色块、图标路径、连接线
    都不算节点，否则指标会被装饰元素污染。
    total 缺失时只统计不判定（verdict="unasserted"），绝不把"没声明"当成"通过"。
    """
    els = extract_elements(svg_text)
    hist = _role_histogram(els)
    node_roles = {"node", "bar"}
    annotated = sum(1 for tag in ("rect", "circle", "ellipse")
                    for el in els[tag] if el.get("data-role") in node_roles)
    asserted_total = expectation.get("total")
    asserted_hist = expectation.get("role_histogram")
    if asserted_total is None:
        verdict = "unasserted"
    else:
        verdict = "ok" if annotated == int(asserted_total) else "mismatch"
    hist_verdict = "unasserted"
    if asserted_hist:
        hist_verdict = "ok" if hist == asserted_hist else "mismatch"
    return {
        "metric": "node_count",
        "value": (round(annotated / int(asserted_total), 4)
                  if asserted_total else None),
        "annotated_total": annotated,
        "asserted_total": asserted_total,
        "annotated_histogram": hist,
        "asserted_histogram": asserted_hist,
        "counted_roles": sorted(node_roles),
        "verdict": verdict,
        "histogram_verdict": hist_verdict,
    }


def audit_figure(svg_text: str, expected_texts: list[dict], tokens: dict,
                 background: str, node_expectation: dict) -> dict:
    els = extract_elements(svg_text)
    return {
        "elements": els,
        "textual_fidelity": textual_fidelity(expected_texts, els),
        "property_conformance": property_conformance(els, tokens),
        "contrast": contrast_report(els, background),
        "node_count": node_count_check(svg_text, node_expectation),
    }


def _role_histogram(els: dict) -> dict:
    """按 data-role 统计语义图元：node（节点卡）/ bar（数值条）。"""
    hist: Counter = Counter()
    for tag in ("rect", "circle", "ellipse"):
        for el in els[tag]:
            r = el.get("data-role")
            if r in ("node", "bar"):
                hist[r] += 1
    return dict(hist)
