#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""png_preview —— 用 Pillow 画 PNG 预览（不试图光栅化 SVG：环境无该库）。

原则
----
* 预览**从同一份 style token + 同一份节点数据**重新绘制，而不是截 SVG 的图。
  这样 PNG 与 SVG 的一致性由"同源数据 + 同源 token"保证，而不是靠像素比对。
* 能力探测：若运行时的 office-renderer / pdf-render-tool 提供 SVG→PNG 能力，
  ``try_native_svg_raster`` 会用它（并记录来源）；实际不可用时返回 None，
  调用方退回本模块的 Pillow 绘制路径，并在结果里写清用了哪条路径。
* 本模块在任何情况下都**不得**把 PNG 写进提交目录；路径由调用方给到 /app/output。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


# ---------------------------------------------------------------- 能力探测
def detect_renderers() -> dict:
    """探测运行时里有没有更强的渲染器。返回可审计的探测记录。"""
    found = {}
    for name, cmds in {
        "office-renderer": [["office-renderer", "--help"]],
        "pdf-render-tool": [["pdf-render-tool", "--help"], ["pdftoppm", "-h"]],
        "rsvg-convert": [["rsvg-convert", "--version"]],
        "inkscape": [["inkscape", "--version"]],
        "cairosvg": [],
    }.items():
        hit = None
        for cmd in cmds:
            exe = shutil.which(cmd[0])
            if not exe:
                continue
            try:
                proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, timeout=15, check=False)
                hit = {"exe": exe, "probe_rc": proc.returncode}
                break
            except (OSError, subprocess.SubprocessError):
                continue
        if hit is None and name == "cairosvg":
            try:
                import cairosvg  # noqa: F401,WPS433
                hit = {"module": "cairosvg"}
            except ImportError:
                hit = None
        found[name] = hit
    try:
        import PIL  # noqa: WPS433
        pillow = getattr(PIL, "__version__", "unknown")
    except ImportError:
        pillow = None
    found["Pillow"] = {"module": True, "version": pillow} if pillow else None
    available = [k for k, v in found.items() if v]
    return {
        "available": available,
        "detail": found,
        "chosen_path": ("renderer:" + available[0]) if available and available[0] != "Pillow"
        else ("pillow" if pillow else "none"),
    }


def try_native_svg_raster(svg_path: str, png_path: str, width: int) -> dict | None:
    """若环境真有 SVG 光栅化器，用它；否则返回 None 让调用方走 Pillow。

    只有 ``rsvg-convert`` / ``inkscape`` 这种直接吃 SVG 的才算数；
    office-renderer / pdf-render-tool 面向文档与 PDF，这里不硬凑，
    避免产出"看起来成功其实是空白图"的假证据。
    """
    if shutil.which("rsvg-convert"):
        code = subprocess.run(
            ["rsvg-convert", "-w", str(width), "-o", png_path, svg_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=60,
        ).returncode
        if code == 0 and os.path.exists(png_path):
            return {"tool": "rsvg-convert", "rc": code, "path": png_path}
    if shutil.which("inkscape"):
        code = subprocess.run(
            ["inkscape", svg_path, "--export-type=png",
             f"--export-filename={png_path}", f"--export-width={width}"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=120,
        ).returncode
        if code == 0 and os.path.exists(png_path):
            return {"tool": "inkscape", "rc": code, "path": png_path}
    return None


# ---------------------------------------------------------------- Pillow 画布
class Canvas:
    """把风格 token 变成 PIL 绘制指令；与 SVG 侧共用同一套 token 名称。"""

    def __init__(self, w: float, h: float, scale: float = 2.0, bg: str = "#ffffff") -> None:
        from PIL import Image, ImageDraw  # noqa: WPS433

        self.scale = float(scale)
        self.w = float(w)
        self.h = float(h)
        self.img = Image.new("RGB", (int(round(w * scale)), int(round(h * scale))),
                             _rgb(bg))
        self.d = ImageDraw.Draw(self.img, "RGBA")
        self.fonts: dict = {}

    def font(self, path: str, index: int, size: float):
        key = (path, index, round(size, 1))
        if key not in self.fonts:
            from PIL import ImageFont  # noqa: WPS433
            self.fonts[key] = ImageFont.truetype(path, max(1, int(round(size * self.scale))),
                                                 index=int(index))
        return self.fonts[key]

    def _s(self, v: float) -> float:
        return v * self.scale

    def _box(self, x, y, w, h):
        return [self._s(x), self._s(y), self._s(x + w), self._s(y + h)]

    def rect(self, x, y, w, h, fill=None, stroke=None, sw=1.0, rx=0.0) -> None:
        box = self._box(x, y, w, h)
        outline = _rgb(stroke) if stroke else None
        lw = max(1, int(round(sw * self.scale))) if stroke else 0
        if rx:
            self.d.rounded_rectangle(box, radius=self._s(rx), fill=_rgba(fill),
                                     outline=outline, width=lw)
        else:
            self.d.rectangle(box, fill=_rgba(fill), outline=outline, width=lw)

    def circle(self, cx, cy, r, fill=None, stroke=None, sw=1.0) -> None:
        box = [self._s(cx - r), self._s(cy - r), self._s(cx + r), self._s(cy + r)]
        self.d.ellipse(box, fill=_rgba(fill), outline=_rgb(stroke) if stroke else None,
                       width=max(1, int(round(sw * self.scale))) if stroke else 0)

    def ellipse(self, cx, cy, rx, ry, fill=None, stroke=None, sw=1.0) -> None:
        box = [self._s(cx - rx), self._s(cy - ry), self._s(cx + rx), self._s(cy + ry)]
        self.d.ellipse(box, fill=_rgba(fill), outline=_rgb(stroke) if stroke else None,
                       width=max(1, int(round(sw * self.scale))) if stroke else 0)

    def line(self, x1, y1, x2, y2, stroke, sw=1.0, dash: float = 0.0) -> None:
        self.d.line([self._s(x1), self._s(y1), self._s(x2), self._s(y2)],
                    fill=_rgb(stroke), width=max(1, int(round(sw * self.scale))))

    def polygon(self, pts, fill=None, stroke=None, sw=1.0) -> None:
        sp = [(self._s(x), self._s(y)) for x, y in pts]
        self.d.polygon(sp, fill=_rgba(fill), outline=_rgb(stroke) if stroke else None)
        if stroke:
            self.d.line(sp + [sp[0]], fill=_rgb(stroke),
                        width=max(1, int(round(sw * self.scale))))

    def path_rounded(self, pts, stroke, sw=1.0) -> None:
        """圆角折线（与 SVG 侧 rounded_path 同几何）。"""
        if len(pts) < 2:
            return
        self.d.line([(self._s(x), self._s(y)) for x, y in pts], fill=_rgb(stroke),
                    width=max(1, int(round(sw * self.scale))), joint="curve")

    def text(self, x, y, s, path, index, size, fill="#1a1a1a", anchor="left") -> None:
        f = self.font(path, index, size)
        # SVG 的 y 是基线；PIL 的 anchor="ls" 也是基线左侧，语义对齐
        pil_anchor = {"start": "ls", "middle": "ms", "end": "rs",
                      "left": "ls", "center": "ms", "right": "rs"}[anchor]
        self.d.text((self._s(x), self._s(y)), s, font=f, fill=_rgb(fill), anchor=pil_anchor)

    def save(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.img.save(path, format="PNG", optimize=True)


# ---------------------------------------------------------------- 颜色小工具
def _rgb(c) -> tuple:
    return _rgba(c)[:3] if c else (0, 0, 0)


def _rgba(c) -> tuple:
    if c is None:
        return (0, 0, 0, 0)
    if isinstance(c, tuple):
        return c if len(c) == 4 else (c[0], c[1], c[2], 255)
    c = str(c).strip()
    if not c.startswith("#"):
        named = {"white": "#ffffff", "black": "#000000", "none": None}
        c = named.get(c.lower(), "#000000") or "#000000"
    c = c.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    a = int(c[6:8], 16) if len(c) >= 8 else 255
    return (r, g, b, a)
