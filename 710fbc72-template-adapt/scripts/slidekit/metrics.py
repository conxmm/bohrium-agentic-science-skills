"""字体解析 + 文本度量（不依赖 Pillow 也能工作，Pillow 可用时更准）。

为什么需要度量：
    "文本是否溢出文本框" 是模板适配题的核心检查项之一。没有真实渲染器时，
    唯一可复算的办法是用字体度量估算行数与高度。这里给出两级实现：
      L1 精确：Pillow FreeTypeFont.getlength() 逐字符量宽（按 East-Asian Width 折号）。
      L2 保守：无 Pillow / 无字体文件时，CJK 按 1.0 em、ASCII 英文数字按 0.5~0.58 em 估宽。
    两者都在 uncertainty 里标注精度等级（estimate_precision）。
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from typing import Iterable

# ---------------------------------------------------------------- 字体发现

#: 常见候选中文字体（按优先级）。TTF/TTC 都能被 Pillow 直接打开。
CJK_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/PingFang.ttc",
]

LATIN_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def _first_existing(paths: Iterable[str]) -> str | None:
    for p in paths:
        try:
            if p and os.path.isfile(p) and os.path.getsize(p) > 0:
                return p
        except OSError:
            continue
    return None


@dataclass
class FontEnv:
    """运行时可用的字体环境快照，写进 result.json 的 environment 字段。"""

    cjk_path: str | None
    latin_path: str | None
    pillow_available: bool
    source: str  # "windows-fonts" | "linux-fonts" | "none"

    def to_dict(self) -> dict:
        return {
            "cjk_font": self.cjk_path,
            "latin_font": self.latin_path,
            "pillow_available": self.pillow_available,
            "source": self.source,
            "environment_font_used": bool(self.cjk_path),
        }


def discover_fonts() -> FontEnv:
    """真实探测字体文件是否存在；结果直接影响 measure 精度与 uncertainty 的措辞。

    自测开关：`SLIDEKIT_FORCE_NO_FONTS=1` 时强制当成"无中文字体"，
    用于验证字体缺失时的降级路径真的能跑，而不是靠人想象。
    """
    if os.environ.get("SLIDEKIT_FORCE_NO_FONTS") == "1":
        return FontEnv(cjk_path=None, latin_path=None, pillow_available=False,
                       source="forced-none (SLIDEKIT_FORCE_NO_FONTS=1)")
    cjk = _first_existing(CJK_FONT_CANDIDATES)
    latin = _first_existing(LATIN_FONT_CANDIDATES)
    pillow_ok = False
    try:
        import PIL.ImageFont  # noqa: F401

        pillow_ok = True
    except Exception:
        pillow_ok = False
    src = "none"
    if cjk and cjk.startswith("C:\\Windows"):
        src = "windows-fonts"
    elif cjk:
        src = "linux-fonts" if cjk.startswith("/usr") else "other-os-fonts"
    return FontEnv(cjk_path=cjk, latin_path=latin, pillow_available=pillow_ok, source=src)


# ---------------------------------------------------------------- 宽度估算

_FONT_CACHE: dict = {}


def _pil_font(path: str, px: int):
    key = (path, px)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    from PIL import ImageFont

    try:
        f = ImageFont.truetype(path, px)
    except Exception:
        f = None
    _FONT_CACHE[key] = f
    return f


def _is_wide(ch: str) -> bool:
    """East Asian Wide / Fullwidth → 按 1.0 em 计宽。"""
    return unicodedata.east_asian_width(ch) in ("W", "F")


#: ASCII 字符的保守宽度系数（相对 em）。偏大取值，宁可高估溢出也不漏报。
_NARROW_WIDTH = {
    " ": 0.28, "i": 0.28, "l": 0.28, "j": 0.28, "f": 0.33, "t": 0.33, "r": 0.36,
    "I": 0.32, ".": 0.28, ",": 0.28, ":": 0.28, ";": 0.28, "'": 0.22, '"': 0.42,
    "(": 0.34, ")": 0.34, "[": 0.34, "]": 0.34, "/": 0.36, "|": 0.26, "-": 0.36,
    "m": 0.86, "w": 0.78, "M": 0.86, "W": 0.92,
}
_DEFAULT_NARROW = 0.56


def char_width_em(ch: str, font_path: str | None, px: int = 100) -> float:
    """单字符宽度（单位 em，即相对字号的倍数）。"""
    if ch == "\t":
        return 2.0
    if _is_wide(ch):
        return 1.0
    if font_path:
        f = _pil_font(font_path, px)
        if f is not None:
            try:
                return float(f.getlength(ch)) / px
            except Exception:
                pass
    return _NARROW_WIDTH.get(ch, _DEFAULT_NARROW)


def text_width_pt(text: str, size_pt: float, font_path: str | None = None) -> float:
    """一整行的宽度（pt）。"""
    if not text:
        return 0.0
    total = 0.0
    for ch in text:
        total += char_width_em(ch, font_path) * size_pt
    return total


def wrap_lines(text: str, size_pt: float, box_width_pt: float,
               font_path: str | None = None) -> list[str]:
    """贪心折行，CJK 逐字可断，英文数字尽量按词断。

    返回行列表。英文长词无法在框内排下时按字符硬断（与 PowerPoint 行为一致）。
    """
    if box_width_pt <= 0:
        return [text]
    lines: list[str] = []
    cur = ""
    cur_w = 0.0
    # 切成 token：CJK 单字成 token，连续 ASCII 字母数字成 token，空格独立
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if _is_wide(ch) or ch in "，。；：、！？（）《》【】—-":
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
        elif ch == " ":
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(" ")
        else:
            buf += ch
    if buf:
        tokens.append(buf)

    for tok in tokens:
        w = sum(char_width_em(c, font_path) for c in tok) * size_pt
        if cur and cur_w + w > box_width_pt:
            lines.append(cur.rstrip())
            cur, cur_w = "", 0.0
            if tok == " ":
                continue
        if w > box_width_pt and not cur:
            # 单个 token 比整行还宽 → 硬断
            piece = ""
            pw = 0.0
            for c in tok:
                cw = char_width_em(c, font_path) * size_pt
                if pw + cw > box_width_pt and piece:
                    lines.append(piece)
                    piece, pw = c, cw
                else:
                    piece += c
                    pw += cw
            cur, cur_w = piece, pw
            continue
        cur += tok
        cur_w += w
    if cur.strip() or not lines:
        lines.append(cur.rstrip())
    return lines


#: 行高系数：PowerPoint 单倍行距约 1.2×字号；中文字体通常略高，取 1.22 保守。
LINE_HEIGHT_FACTOR = 1.22


def estimate_block_height_pt(paragraphs: list[dict], box_width_pt: float,
                             font_path: str | None = None,
                             line_spacing: float = 1.0,
                             space_before_pt: float = 0.0) -> dict:
    """估算文本框内全部段落所需高度。

    paragraphs: [{"text": str, "size_pt": float, "level": int, "bullet": str|None}, ...]
    返回 {"height_pt":..., "lines":[...], "line_count": n}
    """
    total = 0.0
    all_lines: list[str] = []
    for i, para in enumerate(paragraphs):
        size = float(para.get("size_pt") or 18)
        level = int(para.get("level") or 0)
        indent_pt = level * 18.0
        bullet = para.get("bullet")
        if bullet is True:
            # 项目符号也要占宽：一级 "• "、二级 "– "，与母版 bodyStyle 的 buChar 一致
            prefix = "\u2022 " if level == 0 else "\u2013 "
        elif isinstance(bullet, str) and bullet:
            prefix = bullet + " "
        else:
            prefix = ""
        avail = max(1.0, box_width_pt - indent_pt)
        lines = wrap_lines(prefix + (para.get("text") or ""), size, avail, font_path)
        all_lines.extend(lines)
        # 续行按整体行高计；段前距只在段落之间加
        total += len(lines) * size * LINE_HEIGHT_FACTOR * line_spacing
        if i > 0:
            total += space_before_pt
    return {"height_pt": total, "lines": all_lines, "line_count": len(all_lines)}


# ---------------------------------------------------------------- 阶梯规则

def fit_font_size(paragraphs_tpl: list[dict], box_w_pt: float, box_h_pt: float,
                  ladder: list[float], start_index: int,
                  font_path: str | None = None,
                  line_spacing: float = 1.0,
                  space_before_pt: float = 0.0) -> dict:
    """按字号阶梯从大哥小逐级下调，直到内容能装进 box。

    `paragraphs_tpl` 里的 "size_role" 用于把每段映射到阶梯档位（title/body/sub/bullet…），
    实际字号 = ladder[start_index - role_offset]，保证层级比例不塌。
    返回 {"size_pt": 主字号, "fits": bool, "overflow": bool, "height_pt": ..., "step": n}
    """
    ladder = [float(x) for x in ladder]
    start_index = max(0, min(int(start_index), len(ladder) - 1))
    for step, idx in enumerate(range(start_index, -1, -1)):
        main_size = ladder[idx]
        paras = []
        for p in paragraphs_tpl:
            role_off = int(p.get("role_offset", 0))
            size = ladder[max(0, idx - role_off)]
            paras.append({**p, "size_pt": size})
        est = estimate_block_height_pt(paras, box_w_pt, font_path,
                                       line_spacing, space_before_pt)
        if est["height_pt"] <= box_h_pt:
            return {
                "size_pt": main_size, "step": step, "fits": True, "overflow": False,
                "height_pt": round(est["height_pt"], 1),
                "box_height_pt": round(box_h_pt, 1),
                "line_count": est["line_count"],
                "lines": est["lines"],
            }
    # 全部档位都放不下 → 用最小字号 + 报告溢出量
    idx = len(ladder) - 1
    paras = [{**p, "size_pt": ladder[max(0, idx - int(p.get("role_offset", 0)))]}
             for p in paragraphs_tpl]
    est = estimate_block_height_pt(paras, box_w_pt, font_path, line_spacing, space_before_pt)
    return {
        "size_pt": ladder[idx], "step": len(ladder), "fits": False, "overflow": True,
        "height_pt": round(est["height_pt"], 1),
        "box_height_pt": round(box_h_pt, 1),
        "over_by_pt": round(est["height_pt"] - box_h_pt, 1),
        "line_count": est["line_count"],
        "lines": est["lines"],
    }


def estimate_precision(font_env: FontEnv) -> str:
    """把度量精度写进 uncertainty，避免读者误以为做过真实渲染。"""
    if font_env.pillow_available and font_env.cjk_path:
        return "font-metric (Pillow FreeType, per-glyph advance)"
    if font_env.cjk_path:
        return "font-file-width-table (no Pillow; conservative em factors)"
    return "conservative-em-estimate (no font file found)"


def sizes_off_ladder(sizes_in_use, ladder, tol_pt: float = 0.6) -> list:
    """找出不在字号阶梯上的字号（用于检查"格式被改过"）。"""
    ladder = [float(x) for x in ladder]
    off = []
    for sz in sizes_in_use or []:
        sz = float(sz)
        if not any(abs(sz - x) <= tol_pt for x in ladder):
            off.append(round(sz, 1))
    return sorted(set(off))

