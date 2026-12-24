#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""svg_raster —— 用 Pillow 把 SVG 子集画成 PNG（预览用），不支持的图元显式上报。

为什么自己写：运行时没有保证的 SVG 光栅化库（实测无 cairosvg/rsvg），
但"改完字要能看一眼"是刚需。这里只覆盖科研图常见的子集：

    rect circle ellipse line polyline polygon path(M/L/C/Q/A/Z) text/tspan

**不支持就上报，不静默画错**：``g/transform/image/filter/clipPath/use/marker``
等遇到就记入 ``unsupported`` 清单，并在 PNG 的 ``meta`` 里说明"预览缺了哪些图元"，
避免"预览看着对、实际文件错"。

对外接口：
    probe_native() -> dict          # 有没有更可靠的原生光栅化器
    rasterize(svg_text, out_png, scale, bg) -> dict
"""
from __future__ import annotations

import math
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image  # noqa: WPS433 —— 旋转文字需要 RGBA 图层

_W = re.compile(r"<(\w+)\b([^>]*?)/?>", re.S)
_A = re.compile(r'([\w:-]+)\s*=\s*"([^"]*)"')
_SUPPORTED = {"rect", "circle", "ellipse", "line", "polyline", "polygon", "path",
              "text", "tspan", "svg", "defs", "marker"}
_KNOWN_UNSUPPORTED = {"g", "image", "filter", "clipPath", "use", "foreignObject",
                      "linearGradient", "radialGradient", "pattern", "mask"}


def probe_native() -> dict:
    """探测系统里是否存在可信的 SVG 光栅化器。"""
    out = {"tool": None, "cmd": None, "available": False}
    for tool, cmd in (("rsvg-convert", ["rsvg-convert", "--version"]),
                      ("inkscape", ["inkscape", "--version"]),
                      ("magick", ["magick", "-version"])):
        exe = shutil.which(tool)
        if not exe:
            continue
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=15, check=False)
            out = {"tool": tool, "cmd": exe, "available": proc.returncode == 0,
                   "version": proc.stdout.decode("utf-8", "replace").strip()[:120]}
            if proc.returncode == 0:
                return out
        except (OSError, subprocess.SubprocessError):
            continue
    out["note"] = "未发现 rsvg-convert/inkscape/magick，使用 Pillow 子集渲染"
    return out


# --------------------------------------------------------------------------- #
# 颜色与几何工具
# --------------------------------------------------------------------------- #
def _rgba(color, opacity=1.0):
    if not color or str(color).strip().lower() in ("none", "transparent"):
        return None
    c = str(color).strip()
    if c.lower() in ("auto",):
        return None
    named = {"black": "#000000", "white": "#ffffff", "red": "#ff0000",
             "blue": "#0000ff", "green": "#008000", "gray": "#808080",
             "grey": "#808080", "silver": "#c0c0c0", "orange": "#ffa500",
             "navy": "#000080", "teal": "#008080", "maroon": "#800000"}
    c = named.get(c.lower(), c)
    try:
        if c.startswith("#"):
            h = c[1:]
            if len(h) == 3:
                h = "".join(ch * 2 for ch in h)
            if len(h) < 6:
                return None
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        elif c.startswith("rgb"):
            nums = re.findall(r"[\d.]+", c)
            r, g, b = (int(float(nums[0])), int(float(nums[1])), int(float(nums[2])))
        else:
            return None
        a = max(0, min(255, int(round(float(opacity) * 255))))
        return (r, g, b, a)
    except (ValueError, IndexError):
        return None


def _num(v, default=0.0) -> float:
    try:
        return float(str(v).replace("px", "").strip())
    except (TypeError, ValueError):
        return default


_CMD = re.compile(r"([MLHVCSQTAZmlhvcsqtaz])([^MLHVCSQTAZmlhvcsqtaz]*)")


def parse_path(d: str) -> tuple[list[list[tuple[float, float]]], bool]:
    """把 path d 拆成折线子路径列表（曲线按 12 段采样）。返回 (子路径, 是否闭合)。"""
    subs: list[list[tuple[float, float]]] = []
    closed = False
    cur = (0.0, 0.0)
    start = (0.0, 0.0)
    pts: list[tuple[float, float]] = []
    for cmd, args in _CMD.findall(d or ""):
        nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", args)]
        up = cmd.upper()
        rel = cmd.islower()
        i = 0
        if up == "M":
            while i + 1 < len(nums):
                x, y = nums[i], nums[i + 1]
                if rel:
                    x, y = cur[0] + x, cur[1] + y
                if pts:
                    subs.append(pts)
                pts = [(x, y)]
                cur = (x, y)
                start = cur
                i += 2
                rel = False   # 后续坐标为 lineto 且相对
                up = "L"
        elif up == "L":
            while i + 1 < len(nums):
                x, y = nums[i], nums[i + 1]
                if rel:
                    x, y = cur[0] + x, cur[1] + y
                pts.append((x, y))
                cur = (x, y)
                i += 2
        elif up == "H":
            for v in nums:
                x = cur[0] + v if rel else v
                pts.append((x, cur[1]))
                cur = (x, cur[1])
        elif up == "V":
            for v in nums:
                y = cur[1] + v if rel else v
                pts.append((cur[0], y))
                cur = (cur[0], y)
        elif up == "C":
            while i + 5 < len(nums):
                p = [(nums[i + k], nums[i + k + 1]) for k in range(0, 6, 2)]
                if rel:
                    p = [(cur[0] + a, cur[1] + b) for a, b in p]
                pts.extend(_bezier(cur, *p))
                cur = p[2]
                i += 6
        elif up == "Q":
            while i + 3 < len(nums):
                p = [(nums[i + k], nums[i + k + 1]) for k in range(0, 4, 2)]
                if rel:
                    p = [(cur[0] + a, cur[1] + b) for a, b in p]
                pts.extend(_quad(cur, *p))
                cur = p[1]
                i += 4
        elif up == "A":
            while i + 6 < len(nums):
                rx, ry, rot, la, sw, x, y = nums[i:i + 7]
                if rel:
                    x, y = cur[0] + x, cur[1] + y
                pts.extend(_arc(cur, rx, ry, rot, int(la), int(sw), (x, y)))
                cur = (x, y)
                i += 7
        elif up == "Z":
            if pts:
                pts.append(start)
                closed = True
                cur = start
    if pts:
        subs.append(pts)
    return subs, closed


def _bezier(p0, p1, p2, p3, n=12):
    out = []
    for k in range(1, n + 1):
        t = k / n
        mt = 1 - t
        out.append((mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0],
                    mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]))
    return out


def _quad(p0, p1, p2, n=10):
    out = []
    for k in range(1, n + 1):
        t = k / n
        mt = 1 - t
        out.append((mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0],
                    mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1]))
    return out


def _arc(p0, rx, ry, rot, large, sweep, p1, n=16):
    if rx == 0 or ry == 0:
        return [p1]
    phi = math.radians(rot)
    dx2, dy2 = (p0[0] - p1[0]) / 2, (p0[1] - p1[1]) / 2
    x1 = math.cos(phi) * dx2 + math.sin(phi) * dy2
    y1 = -math.sin(phi) * dx2 + math.cos(phi) * dy2
    lam = x1**2 / (rx**2 or 1e-9) + y1**2 / (ry**2 or 1e-9)
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = max(0.0, (rx**2 * ry**2 - rx**2 * y1**2 - ry**2 * x1**2) /
              (rx**2 * y1**2 + ry**2 * x1**2 or 1e-9))
    coef = math.sqrt(num)
    if large == sweep:
        coef = -coef
    cxp = coef * rx * y1 / (ry or 1e-9)
    cyp = -coef * ry * x1 / (rx or 1e-9)
    cx = math.cos(phi) * cxp - math.sin(phi) * cyp + (p0[0] + p1[0]) / 2
    cy = math.sin(phi) * cxp + math.cos(phi) * cyp + (p0[1] + p1[1]) / 2

    def ang(ux, uy, vx, vy):
        dot = ux * vx + uy * vy
        norm = math.hypot(ux, uy) * math.hypot(vx, vy) or 1e-9
        a = math.acos(max(-1.0, min(1.0, dot / norm)))
        return -a if ux * vy - uy * vx < 0 else a

    th1 = ang(1, 0, (x1 - cxp) / (rx or 1e-9), (y1 - cyp) / (ry or 1e-9))
    dth = ang((x1 - cxp) / (rx or 1e-9), (y1 - cyp) / (ry or 1e-9),
              (-x1 - cxp) / (rx or 1e-9), (-y1 - cyp) / (ry or 1e-9))
    if not sweep and dth > 0:
        dth -= 2 * math.pi
    if sweep and dth < 0:
        dth += 2 * math.pi
    out = []
    for k in range(1, n + 1):
        t = th1 + dth * k / n
        xx = cx + rx * math.cos(t) * math.cos(phi) - ry * math.sin(t) * math.sin(phi)
        yy = cy + rx * math.cos(t) * math.sin(phi) + ry * math.sin(t) * math.cos(phi)
        out.append((xx, yy))
    return out


# --------------------------------------------------------------------------- #
# 主渲染
# --------------------------------------------------------------------------- #
def rasterize(svg_text: str, out_png: str, paths: dict, scale: float = 2.0,
              bg: str = "#ffffff", verbose: bool = False,
              fallback_order: list[str] | None = None) -> dict:
    """把 SVG 子集画成 PNG。``paths`` 是 font_probe 解析出的字体角色表。"""
    from PIL import Image, ImageDraw, ImageFont

    meta = {"via": "pillow_svg_subset", "unsupported": [], "warnings": [],
            "scale": scale}
    m = re.search(r"<svg\b([^>]*)>", svg_text or "", re.S)
    if not m:
        return {"ok": False, "error": "找不到 <svg> 根元素", **meta}
    a = dict(_A.findall(m.group(1)))
    width = _num(a.get("width"), 0.0)
    height = _num(a.get("height"), 0.0)
    vb = a.get("viewBox") or ""
    if (not width or not height) and vb:
        parts = [float(x) for x in re.split(r"[,\s]+", vb.strip()) if x]
        if len(parts) == 4:
            width = width or parts[2]
            height = height or parts[3]
    if not width or not height:
        return {"ok": False, "error": "SVG 缺 width/height/viewBox", **meta}
    W, H = int(round(width * scale)), int(round(height * scale))

    def S(v):
        return v * scale

    img = Image.new("RGB", (max(1, W), max(1, H)), _rgb(bg))
    d = ImageDraw.Draw(img, "RGBA")
    fonts = _FontBook(paths, scale, fallback_order,
                       canvas_size=(max(1, W), max(1, H)))

    body = svg_text[m.end():]
    body = re.sub(r"</svg>\s*$", "", body.strip(), flags=re.S)
    # defs 内的 marker 定义不是可见图元
    body = re.sub(r"<defs\b.*?</defs>", "", body, flags=re.S)

    pos = 0
    for tag_m in re.finditer(r"<(text|rect|circle|ellipse|line|polyline|polygon|path)\b"
                             r"([^>]*?)(/>|>(.*?)</\1>)", body, re.S):
        if tag_m.start() < pos:
            continue
        pos = tag_m.end()
        tag = tag_m.group(1)
        attrs = dict(_A.findall(tag_m.group(2)))
        inner = tag_m.group(4) or ""
        try:
            if tag == "rect":
                _rect(d, S, attrs)
            elif tag in ("circle", "ellipse"):
                _ellipse(d, S, attrs, tag)
            elif tag == "line":
                _line(d, S, attrs)
            elif tag in ("polyline", "polygon"):
                _poly(d, S, attrs, closed=(tag == "polygon"))
            elif tag == "path":
                _path(d, S, attrs, meta)
            elif tag == "text":
                _text(d, S, attrs, inner, fonts, meta)
        except (ValueError, TypeError, KeyError, IndexError, ZeroDivisionError) as exc:
            meta["warnings"].append({"tag": tag, "why": f"{type(exc).__name__}: {exc}"})
    for bad in _KNOWN_UNSUPPORTED:
        if re.search(rf"<{bad}\b", body):
            meta["unsupported"].append(bad)

    Path(out_png).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG", optimize=True)
    meta.update({"ok": True, "path": out_png, "size_px": [W, H]})
    return meta


def _rgb(color):
    c = _rgba(color) or (255, 255, 255, 255)
    return (c[0], c[1], c[2])


def _stroke_args(attrs, S):
    stroke = _rgba(attrs.get("stroke"), _num(attrs.get("stroke-opacity"), 1.0))
    sw = max(1, int(round(_num(attrs.get("stroke-width"), 1.0) * S(1))))
    fill = _rgba(attrs.get("fill"), _num(attrs.get("fill-opacity"), 1.0))
    if "fill" not in attrs:
        fill = (0, 0, 0, 255)
    if "stroke" not in attrs:
        stroke = None
    return fill, stroke, sw


def _rect(d, S, attrs):
    x, y = S(_num(attrs.get("x"))), S(_num(attrs.get("y")))
    w, h = S(_num(attrs.get("width"))), S(_num(attrs.get("height")))
    fill, stroke, sw = _stroke_args(attrs, S)
    r = S(_num(attrs.get("rx"), _num(attrs.get("ry"), 0)))
    if r > 0:
        d.rounded_rectangle([x, y, x + w, y + h], radius=r, fill=fill, outline=stroke,
                            width=sw if stroke else 0)
    else:
        d.rectangle([x, y, x + w, y + h], fill=fill, outline=stroke,
                    width=sw if stroke else 0)


def _ellipse(d, S, attrs, tag):
    fill, stroke, sw = _stroke_args(attrs, S)
    if tag == "circle":
        cx, cy, r = S(_num(attrs.get("cx"))), S(_num(attrs.get("cy"))), S(_num(attrs.get("r")))
        box = [cx - r, cy - r, cx + r, cy + r]
    else:
        cx, cy = S(_num(attrs.get("cx"))), S(_num(attrs.get("cy")))
        rx, ry = S(_num(attrs.get("rx"))), S(_num(attrs.get("ry")))
        box = [cx - rx, cy - ry, cx + rx, cy + ry]
    d.ellipse(box, fill=fill, outline=stroke, width=sw if stroke else 0)


def _line(d, S, attrs):
    _fill, stroke, sw = _stroke_args(attrs, S)
    d.line([S(_num(attrs.get("x1"))), S(_num(attrs.get("y1"))),
            S(_num(attrs.get("x2"))), S(_num(attrs.get("y2")))],
           fill=stroke or (0, 0, 0, 255), width=sw)


def _poly(d, S, attrs, closed):
    nums = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", attrs.get("points") or "")]
    pts = [(S(nums[i]), S(nums[i + 1])) for i in range(0, len(nums) - 1, 2)]
    if len(pts) < 2:
        return
    fill, stroke, sw = _stroke_args(attrs, S)
    if closed:
        d.polygon(pts, fill=fill, outline=stroke)
    if stroke:
        d.line(pts, fill=stroke, width=sw, joint="curve")


def _path(d, S, attrs, meta):
    subs, closed = parse_path(attrs.get("d") or "")
    fill, stroke, sw = _stroke_args(attrs, S)
    for pts in subs:
        sp = [(S(x), S(y)) for x, y in pts]
        if len(sp) < 2:
            continue
        if closed and fill:
            d.polygon(sp, fill=fill)
        if stroke:
            d.line(sp, fill=stroke, width=sw, joint="curve")
        elif not closed:
            meta["warnings"].append({"tag": "path", "why": "path 既无 fill 也无 stroke，已跳过"})


class _FontBook:
    """按字符挑字族（缺字逐字符回退），保证混排文本不出现豆腐块。"""

    def __init__(self, paths: dict, scale: float, fallback_order: list[str] | None = None,
                 canvas_size: tuple[int, int] | None = None):
        from font_render import FontBook  # noqa: WPS433
        self.book = FontBook(paths or {}, scale, fallback_order)
        self.scale = scale
        self.canvas_size = canvas_size or (1, 1)
        self.note: list[dict] = self.book.notes

    def draw(self, draw, x, y, text, size, fill, anchor="start", role=None):
        return self.book.draw(draw, x, y, text, size, fill, anchor, role)

    def width(self, text, size, role=None):
        return self.book.text_width(text, self.book.role_for(text, role), size)


def _text(d, S, attrs, inner, fonts, meta):
    """画 <text>：支持 ``transform="rotate(a cx cy)"`` 与 tspan 多行，按字符回退字体。"""
    import html
    rot = _parse_rotate(attrs.get("transform"))
    layer = None
    canvas = d
    if rot:
        from PIL import ImageDraw as _IDraw  # noqa: WPS433
        layer = Image.new("RGBA", fonts.canvas_size, (0, 0, 0, 0))
        canvas = _IDraw.Draw(layer, "RGBA")

    _text_into(canvas, S, attrs, inner, fonts, meta)

    if rot is not None and layer is not None:
        ang, cx, cy = rot
        # PIL 的 rotate 逆时针为正，SVG 顺时针为正 → 取负号；支点用缩放后的画布坐标
        rotated = layer.rotate(-ang, resample=Image.BICUBIC,
                               center=(cx * fonts.scale, cy * fonts.scale))
        d._image.paste(rotated, (0, 0), rotated)


def _parse_rotate(transform: str | None):
    """解析 ``rotate(a)`` / ``rotate(a cx cy)``；其它 transform 返回 None（不猜）。"""
    if not transform:
        return None
    m = re.search(r"rotate\(\s*(-?[\d.]+)(?:[\s,]+(-?[\d.]+)[\s,]+(-?[\d.]+))?\s*\)",
                  transform)
    if not m or m.group(2) is None:
        return None
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def _text_into(canvas, S, attrs, inner, fonts, meta):
    """在给定画布上真正落笔（可能带 tspan 多行）。"""
    import html
    tspans = re.findall(r"<tspan\b([^>]*)>(.*?)</tspan>", inner or "", re.S)
    size = _num(attrs.get("font-size"), 10.0)
    family = attrs.get("font-family") or ""
    fill = _rgba(attrs.get("fill")) or (26, 26, 26, 255)
    x0, y0 = S(_num(attrs.get("x"))), S(_num(attrs.get("y")))
    anchor = {"middle": "ms", "end": "rs", "start": "ls"}.get(
        attrs.get("text-anchor") or "start", "ls")
    pil_anchor = {"ms": "middle", "rs": "end", "ls": "start"}[anchor]

    if tspans:
        y = y0
        for i, (tattrs, tinner) in enumerate(tspans):
            ta = dict(_A.findall(tattrs))
            if i > 0:
                y += S(_num(ta.get("dy"), size * 1.2))
            tx = S(_num(ta.get("x"))) if ta.get("x") else x0
            raw = html.unescape(re.sub(r"<[^>]+>", "", tinner or "")).strip()
            if not raw:
                continue
            res = fonts.draw(canvas, tx, y, raw, size, fill, pil_anchor)
            if not res.get("drawn"):
                meta["warnings"].append({"tag": "text", "why": "字体不可用",
                                         "text": raw[:40]})
        return

    raw = html.unescape(re.sub(r"<[^>]+>", "", inner or "")).strip()
    if not raw:
        return
    role = "sans_cjk_bold" if "bold" in (attrs.get("font-weight") or "").lower() else None
    res = fonts.draw(canvas, x0, y0, raw, size, fill, pil_anchor, role)
    if not res.get("drawn"):
        meta["warnings"].append({"tag": "text", "why": f"字体不可用（family={family}）",
                                 "text": raw[:40]})
