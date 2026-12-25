#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""font_render —— 用 Pillow 画文字时做**逐字符字体回退**。

为什么需要：没有任何一款 Windows 字体同时覆盖 CJK 与全部科学符号——
实测 ``msyh.ttc`` 缺 ``⁻``、``⁰``，``arial.ttf`` 缺 ``⁻``，
``seguisym.ttf``/``times.ttf`` 才齐。混排文本（"速率 3.5 m·s⁻¹"）如果整段只用一个字体，
必然出现豆腐块（□□）——这正是初版预览里真实出现的问题。

Pillow 不做字体回退，所以这里自己实现：
按字符挑字体 → 连续同字体字符合并成段 → 逐段量宽并绘制。
锚点（start/middle/end）按整段文字的总宽度换算，保证位置正确。
"""
from __future__ import annotations

import re

_NOTDEF_CHAR = "\ue123"      # 私用区码位：正常字体不会为它准备真实字形
_MATH_HINT = re.compile(r"[±°μµΩΔαβ⁻⁰¹²³⁴⁵⁶⁷⁸⁹·×−≤≥≈]")


def mask_sig(font, ch: str):
    """字形指纹（尺寸 + 位图字节），用于识别 .notdef 豆腐块。"""
    try:
        mask = font.getmask(ch)
    except (OSError, ValueError):
        return None
    return (mask.size, bytes(mask))


def glyph_ok(font, ch: str, notdef=None) -> bool:
    """真字形判断：与 .notdef 位图相同即视为缺字（豆腐块也有非零 bbox，不能只看 bbox）。"""
    sig = mask_sig(font, ch)
    if sig is None:
        return False
    if notdef is None:
        notdef = mask_sig(font, _NOTDEF_CHAR)
    if notdef is not None and sig == notdef:
        return False
    return sig[0][0] > 0 and sig[0][1] > 0


class FontBook:
    """按角色 + 内容挑字体；缺字时按 ``fallback_order`` 逐级回退。"""

    def __init__(self, paths: dict, scale: float = 1.0,
                 fallback_order: list[str] | None = None):
        self.paths = paths or {}
        self.scale = float(scale or 1.0)
        self.fallback_order = fallback_order or [
            "sans_cjk", "sans_cjk_bold", "math_symbol", "sans_latin"]
        self._font_cache: dict[tuple, object] = {}
        self._char_font: dict[tuple, str | None] = {}
        self.notes: list[dict] = []

    # ---------------------------------------------------------------- 基础
    def role_for(self, text: str, role: str | None = None) -> str:
        """按内容定角色：CJK 必须用中文字体，否则豆腐。"""
        if re.search(r"[\u2e80-\u9fff]", text or ""):
            return "sans_cjk_bold" if role == "sans_cjk_bold" else "sans_cjk"
        if _MATH_HINT.search(text or ""):
            return "math_symbol"
        return role or "sans_latin"

    def _load(self, role: str, size: float):
        from PIL import ImageFont
        ref = self.paths.get(role) or {}
        path = ref.get("path")
        if not path:
            return None
        px = max(1, int(round(size * self.scale)))
        key = (path, ref.get("index", 0), px)
        if key in self._font_cache:
            return self._font_cache[key]
        font = None
        try:
            font = ImageFont.truetype(path, px, index=ref.get("index", 0))
        except (OSError, ValueError, TypeError) as exc:
            self.notes.append({"role": role, "why": f"{type(exc).__name__}: {exc}"})
        self._font_cache[key] = font
        return font

    def font_for_char(self, ch: str, role: str, size: float):
        """给单个字符挑一个**真有该字形**的字体；全都没有则返回角色字体（并记 note）。"""
        order = [role] + [r for r in self.fallback_order if r != role]
        first_found = None
        for r in order:
            font = self._load(r, size)
            if font is None:
                continue
            if first_found is None:
                first_found = font
            key = (r, int(round(size * self.scale)), ch)
            if key in self._char_font:
                hit = self._char_font[key]
                if hit:
                    return self._load(hit, size) or font
                continue
            if ch.isspace():
                self._char_font[key] = r
                return font
            if glyph_ok(font, ch):
                self._char_font[key] = r
                return font
            self._char_font[key] = None
        if first_found is not None:
            self.notes.append({"char": ch, "why": "所有候选字体都缺该字形（预览可能显示豆腐块）"})
        return first_found

    # ---------------------------------------------------------------- 绘制
    def segments(self, text: str, role: str, size: float) -> list[tuple[object, str]]:
        """把文本切成 [(font, 片段)]，同字体相邻字符合并。"""
        out: list[tuple[object, str]] = []
        for ch in text:
            font = self.font_for_char(ch, role, size)
            if font is None:
                continue
            if out and out[-1][0] is font:
                out[-1] = (font, out[-1][1] + ch)
            else:
                out.append((font, ch))
        return out

    def text_width(self, text: str, role: str, size: float) -> float:
        return sum(font.getlength(s) for font, s in self.segments(text, role, size))

    def draw(self, draw, x: float, y: float, text: str, size: float, fill,
             anchor: str = "start", role: str | None = None) -> dict:
        """在 (x, y) 基线处画一行文字，支持 start/middle/end 锚点。"""
        role = self.role_for(text, role)
        segs = self.segments(text, role, size)
        if not segs:
            return {"drawn": False, "why": "no-font"}
        total = sum(font.getlength(s) for font, s in segs)
        if anchor == "middle":
            cx = x - total / 2
        elif anchor == "end":
            cx = x - total
        else:
            cx = x
        for font, seg in segs:
            draw.text((cx, y), seg, font=font, fill=fill)
            cx += font.getlength(seg)
        return {"drawn": True, "width": round(total, 2), "segments": len(segs)}
