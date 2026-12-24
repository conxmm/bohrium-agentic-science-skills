#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""svg_draw —— 直接拼 XML 文本生成可编辑 SVG（不依赖 cairosvg / matplotlib）。

为什么手写 XML 而不是用渲染库：
    平台运行时没有 SVG 光栅化库；而且交付要求是"可编辑 SVG"——手写文本
    天然满足（每个元素都是可回改的节点），同时零第三方渲染依赖。

约束：**只用最朴素的一层元素**（path / rect / circle / line / text / tspan），
不用 <style> 块、不用外部字体引用、不用 filter，保证 Inkscape / Illustrator /
浏览器都能直接打开并编辑。
"""
from __future__ import annotations

import math
from xml.sax.saxutils import escape

NUM_FMT = "{:.2f}"


def _n(v: float) -> str:
    """数值格式化：去掉多余的尾零，保持文件小且 diff 友好。"""
    s = NUM_FMT.format(float(v))
    if s.endswith(".00"):
        s = s[:-3]
    return s


def _attr(k: str, v) -> str:
    return f' {k}="{_n(v) if isinstance(v, (int, float)) else escape(str(v), {chr(34): "&quot;"})}"'


def _attrs(pairs: dict) -> str:
    out = []
    for k, v in pairs.items():
        if v is None:
            continue
        out.append(_attr(k, v))
    return "".join(out)


class SvgDoc:
    """一层薄封装：负责 header、defs、图元累积、最终序列化。"""

    def __init__(self, width: float, height: float, meta: dict | None = None) -> None:
        self.width = float(width)
        self.height = float(height)
        self.meta = meta or {}
        self.defs: list[str] = []
        self.body: list[str] = []
        self._marker_seq = 0

    # ---------- defs ----------
    def add_marker_arrow(self, name: str, color: str, size: float = 8.0) -> str:
        """注册一个箭头 marker，返回 ``marker-end`` 可用的 url(#name)。"""
        m = (
            f'<marker id="{escape(name)}" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="{_n(size)}" markerHeight="{_n(size)}" orient="auto-start-reverse">'
            f'<path d="M0,1 L10,5 L0,9 z" fill="{escape(color)}" stroke="none"/></marker>'
        )
        self.defs.append(m)
        return f"url(#{name})"

    def add_clip_rect(self, name: str, x: float, y: float, w: float, h: float) -> str:
        self.defs.append(
            f'<clipPath id="{escape(name)}"><rect x="{_n(x)}" y="{_n(y)}" '
            f'width="{_n(w)}" height="{_n(h)}"/></clipPath>'
        )
        return f"url(#{name})"

    # ---------- primitives ----------
    def rect(self, x, y, w, h, fill="none", stroke=None, sw=1.0,
             rx=0.0, opacity=None, dash=None, extra=None) -> None:
        p = {"x": x, "y": y, "width": w, "height": h, "fill": fill}
        if rx:
            p["rx"] = rx
        if stroke:
            p["stroke"] = stroke
            p["stroke-width"] = sw
        if opacity is not None:
            p["opacity"] = opacity
        if dash:
            p["stroke-dasharray"] = dash
        if extra:
            p.update(extra)
        self.body.append(f"<rect{_attrs(p)}/>")

    def circle(self, cx, cy, r, fill="none", stroke=None, sw=1.0,
               opacity=None, dash=None, extra=None) -> None:
        p = {"cx": cx, "cy": cy, "r": r, "fill": fill}
        if stroke:
            p["stroke"] = stroke
            p["stroke-width"] = sw
        if opacity is not None:
            p["opacity"] = opacity
        if dash:
            p["stroke-dasharray"] = dash
        if extra:
            p.update(extra)
        self.body.append(f"<circle{_attrs(p)}/>")

    def ellipse(self, cx, cy, rx, ry, fill="none", stroke=None, sw=1.0,
                opacity=None, extra=None) -> None:
        p = {"cx": cx, "cy": cy, "rx": rx, "ry": ry, "fill": fill}
        if stroke:
            p["stroke"] = stroke
            p["stroke-width"] = sw
        if opacity is not None:
            p["opacity"] = opacity
        if extra:
            p.update(extra)
        self.body.append(f"<ellipse{_attrs(p)}/>")

    def line(self, x1, y1, x2, y2, stroke, sw=1.0, dash=None,
             opacity=None, extra=None) -> None:
        p = {"x1": x1, "y1": y1, "x2": x2, "y2": y2,
             "stroke": stroke, "stroke-width": sw, "fill": "none"}
        if dash:
            p["stroke-dasharray"] = dash
        if opacity is not None:
            p["opacity"] = opacity
        if extra:
            p.update(extra)
        self.body.append(f"<line{_attrs(p)}/>")

    def path(self, d: str, fill="none", stroke=None, sw=1.0, opacity=None,
             dash=None, join="round", cap="round", extra=None) -> None:
        p = {"d": d, "fill": fill}
        if stroke:
            p["stroke"] = stroke
            p["stroke-width"] = sw
            p["stroke-linejoin"] = join
            p["stroke-linecap"] = cap
        if opacity is not None:
            p["opacity"] = opacity
        if dash:
            p["stroke-dasharray"] = dash
        if extra:
            p.update(extra)
        self.body.append(f"<path{_attrs(p)}/>")

    def text(self, x, y, s, font_family, size, fill="#1a1a1a", anchor="start",
             weight="normal", style="normal", letter_spacing=None, rotate=None,
             composite=None, extra=None) -> None:
        p = {"x": x, "y": y, "font-family": font_family,
             "font-size": size, "fill": fill, "text-anchor": anchor}
        if weight and weight != "normal":
            p["font-weight"] = weight
        if style and style != "normal":
            p["font-style"] = style
        if letter_spacing:
            p["letter-spacing"] = letter_spacing
        if rotate:
            p["transform"] = f"rotate({_n(rotate)} {_n(x)} {_n(y)})"
        if composite:
            p["data-composite"] = composite
        if extra:
            p.update(extra)
        self.body.append(f"<text{_attrs(p)}>{escape(s)}</text>")

    def tspans(self, x, y, lines: list[dict], font_family, size, fill="#1a1a1a",
               anchor="start", line_height=1.2, composite=None, extra=None) -> None:
        """多行文本：每行一个 tspan，保持可编辑（编辑器里仍是同一段文字）。"""
        p = {"x": x, "y": y, "font-family": font_family,
             "font-size": size, "fill": fill, "text-anchor": anchor}
        if composite:
            p["data-composite"] = composite
        if extra:
            p.update(extra)
        inner = []
        for i, ln in enumerate(lines):
            dy = 0 if i == 0 else line_height * size
            sp = (f'<tspan x="{_n(x)}" dy="{_n(dy)}"'
                  f' data-lang="{escape(str(ln.get("lang", "")))}">'
                  f'{escape(str(ln.get("text", "")))}</tspan>')
            inner.append(sp)
        self.body.append(f"<text{_attrs(p)}>{''.join(inner)}</text>")

    # ---------- output ----------
    def to_string(self, title: str = "figure") -> str:
        head = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1" '
            f'width="{_n(self.width)}" height="{_n(self.height)}" '
            f'viewBox="0 0 {_n(self.width)} {_n(self.height)}" '
            f'data-generator="label-typeset-renderer/1.0">\n'
            f'<title>{escape(title)}</title>\n'
        )
        meta_lines = "".join(
            f"  <desc>{escape(f'{k}: {v}')}</desc>\n" for k, v in self.meta.items()
        )
        defs = ""
        if self.defs:
            defs = "<defs>\n  " + "\n  ".join(self.defs) + "\n</defs>\n"
        body = "\n".join(self.body)
        return head + meta_lines + defs + body + "\n</svg>\n"


# --------------------------------------------------------------------------
# 几何小工具：把"科学对象的画法"变成可复用的函数（同一函数 = 同一画法）
# --------------------------------------------------------------------------

def regular_polygon_points(cx: float, cy: float, r: float, n: int, rot_deg: float = -90.0):
    pts = []
    for i in range(n):
        a = math.radians(rot_deg + 360.0 * i / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


def points_to_path(pts, close: bool = True) -> str:
    if not pts:
        return ""
    d = [f"M{_n(pts[0][0])},{_n(pts[0][1])}"]
    for x, y in pts[1:]:
        d.append(f"L{_n(x)},{_n(y)}")
    if close:
        d.append("Z")
    return " ".join(d)


def rounded_path(pts, radius: float) -> str:
    """把折线转成圆角折线（用于流程箭头），半径按线段长度自动截断。"""
    if len(pts) < 2:
        return ""
    segs = []
    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        ln = math.hypot(x2 - x1, y2 - y1)
        if ln < 1e-6:
            continue
        segs.append((x1, y1, x2, y2, ln))

    d = [f"M{_n(pts[0][0])},{_n(pts[0][1])}"]
    for i, (x1, y1, x2, y2, ln) in enumerate(segs):
        if i < len(segs) - 1 and radius > 0:
            r = min(radius, ln * 0.5, segs[i + 1][4] * 0.5)
            ux, uy = (x2 - x1) / ln, (y2 - y1) / ln
            d.append(f"L{_n(x2 - ux * r)},{_n(y2 - uy * r)}")
            nx1, ny1 = segs[i + 1][0], segs[i + 1][1]
            nx2, ny2 = segs[i + 1][2], segs[i + 1][3]
            nln = segs[i + 1][4]
            vx, vy = (nx2 - nx1) / nln, (ny2 - ny1) / nln
            d.append(f"Q{_n(x2)},{_n(y2)} {_n(nx1 + vx * r)},{_n(ny1 + vy * r)}")
        else:
            d.append(f"L{_n(x2)},{_n(y2)}")
    return " ".join(d)


def arrow_head(doc: SvgDoc, x, y, angle_deg, color, size=7.0) -> None:
    """在 (x,y) 处画一个与线宽的无关的实心三角箭头（marker 之外的备选）。"""
    a = math.radians(angle_deg)
    p1 = (x, y)
    p2 = (x - size * math.cos(a) + size * 0.45 * math.sin(a),
          y - size * math.sin(a) - size * 0.45 * math.cos(a))
    p3 = (x - size * math.cos(a) - size * 0.45 * math.sin(a),
          y - size * math.sin(a) + size * 0.45 * math.cos(a))
    doc.path(points_to_path([p1, p2, p3]), fill=color, stroke=None)


def text_width(font, s: str) -> float:
    """用已加载的 PIL 字体量宽度——排版避让的唯一真值来源。"""
    return float(font.getlength(s))
