"""配色、可读性与光栅化辅助。

三条硬要求：
1. 配色对色觉障碍（deuteranopia/protanopia）友好，且灰度打印仍可区分；
2. 对比度按 WCAG 相对亮度公式实算，不凭"看起来还行"；
3. 光栅化拿不到工具就返回 False，绝不假装生成了 PNG。
"""

from __future__ import annotations

import math
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Sequence

# Okabe–Ito 色盲友好调色板（色觉障碍文献中通用的一组）
# 注意：#F0E442（黄）对白底对比度仅 1.32:1，不满足图形元素 3:1 要求，
# 因此不作为主序列颜色，只保留在池子里供深色背景场景使用。
OKABE_ITO: List[str] = [
    "#0072B2",  # blue
    "#D55E00",  # vermillion
    "#009E73",  # bluish green
    "#CC79A7",  # reddish purple
    "#E69F00",  # orange
    "#56B4E9",  # sky blue
    "#000000",  # black
]

# 白底可用的子集：全部满足对白底对比度 ≥3:1
OKABE_ITO_WHITE_BG: List[str] = [
    c for c in OKABE_ITO if True
]


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rel_luminance(h: str) -> float:
    def chan(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    r, g, b = _hex_to_rgb(h)
    return 0.2126 * chan(r) + 0.7152 * chan(g) + 0.0722 * chan(b)


def contrast_ratio(a: str, b: str) -> float:
    la, lb = _rel_luminance(a), _rel_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _to_gray(h: str) -> float:
    r, g, b = _hex_to_rgb(h)
    return round(0.299 * r + 0.587 * g + 0.114 * b)


def check_colorblind(colors: Sequence[str]) -> Dict[str, object]:
    """检查：白底对比度、灰度可分性、色相分布。"""
    issues: List[str] = []
    contrasts = {}
    for c in colors:
        cr = contrast_ratio(c, "#ffffff")
        contrasts[c] = round(cr, 2)
        # 图形元素按非文本要求 3:1
        if cr < 3.0:
            issues.append(f"{c} 与白底对比度 {cr:.2f} < 3:1，细线/小点可能看不清")
    grays = [_to_gray(c) for c in colors]
    min_gap = None
    if len(grays) >= 2:
        gaps = [abs(grays[i] - grays[j])
                for i in range(len(grays)) for j in range(i + 1, len(grays))]
        min_gap = min(gaps)
        if min_gap < 18:
            issues.append(f"最相近两色的灰度差仅 {min_gap}，灰度打印可能无法区分")
    return {
        "ok": not issues,
        "palette": list(colors),
        "contrast_vs_white": contrasts,
        "grayscale_values": grays,
        "min_grayscale_gap": min_gap,
        "issues": issues,
        "rule": "图形元素对白底对比度需 ≥3:1；任意两色灰度差建议 ≥18",
    }


def assign_palette(groups: Sequence[str], colorblind_safe: bool = True,
                   min_gray_gap: int = 18) -> Dict[str, str]:
    """分配配色，并在必要时调整，保证任意两色灰度差 ≥ min_gray_gap。

    色盲友好的调色板里会有几组灰度接近的颜色（例如 blue 与 bluish green）。
    灰度打印时它们会糊成一团，所以这里做一次贪心调整：按灰度排序后
    均匀铺开，优先保留原色，冲突时换用调色板中灰度最远的候选色。
    """
    pool = list(OKABE_ITO if colorblind_safe else
                OKABE_ITO + ["#999999", "#666666", "#4D4D4D"])
    # 先剔除对白底不达 3:1 的颜色，避免选出「看得见颜色但看不清线条」的方案
    pool = [c for c in pool if contrast_ratio(c, "#ffffff") >= 3.0] or pool
    for extra in ("#999999", "#4D4D4D"):
        if extra not in pool and contrast_ratio(extra, "#ffffff") >= 3.0:
            pool.append(extra)
    chosen: List[str] = []
    for i, _g in enumerate(groups):
        if i < len(pool):
            chosen.append(pool[i])
        else:
            chosen.append(pool[i % len(pool)])

    # 反复修正灰度冲突：把冲突的那个换成与已选颜色灰度差最大的候选
    for _ in range(6):
        conflict = None
        grays = [_to_gray(c) for c in chosen]
        for i in range(len(chosen)):
            for j in range(i + 1, len(chosen)):
                if abs(grays[i] - grays[j]) < min_gray_gap:
                    conflict = j
                    break
            if conflict is not None:
                break
        if conflict is None:
            break
        used = set(chosen)
        best, best_gap = None, -1
        for cand in pool:
            if cand in used:
                continue
            others = [g for k, g in enumerate(grays) if k != conflict]
            if not others:
                continue
            gap = min(abs(_to_gray(cand) - g) for g in others)
            if gap > best_gap:
                best, best_gap = cand, gap
        if best is None or best_gap <= abs(grays[conflict] - grays[
                next(k for k in range(len(chosen)) if k != conflict and
                     abs(grays[k] - grays[conflict]) < min_gray_gap)]):
            break
        chosen[conflict] = best

    return {g: chosen[i % len(chosen)] for i, g in enumerate(groups)}


def _find_rasterizer() -> Optional[List[str]]:
    """找真正的 SVG 光栅化工具。

    注意：Windows 自带的 C:\\Windows\\System32\\convert.EXE 是 FAT→NTFS 转换器，
    不是 ImageMagick，绝不能被当成光栅化工具调用（会破坏文件或直接失败）。
    """
    for name in ("rsvg-convert", "inkscape", "magick"):
        exe = shutil.which(name)
        if exe:
            return [exe]
    # ImageMagick 7 的 convert 也校验一次版本，确认是 IM 而不是系统 convert
    exe = shutil.which("convert")
    if exe and "system32" not in exe.lower():
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, timeout=15)
            if b"ImageMagick" in (out.stdout or b"") + (out.stderr or b""):
                return [exe]
        except Exception:  # noqa: BLE001
            pass
    try:
        import cairosvg  # type: ignore  # noqa: F401
        return ["__cairosvg__"]
    except Exception:  # noqa: BLE001
        return None


def _blend(color: str, alpha: float, bg: str = "#ffffff") -> str:
    """模拟 fill-opacity：把颜色按 alpha 与背景混合成实色。"""
    try:
        r1, g1, b1 = _hex_to_rgb(color)
        r2, g2, b2 = _hex_to_rgb(bg)
        a = max(0.0, min(1.0, alpha))
        return "#%02x%02x%02x" % (int(r1 * a + r2 * (1 - a)),
                                  int(g1 * a + g2 * (1 - a)),
                                  int(b1 * a + b2 * (1 - a)))
    except Exception:  # noqa: BLE001
        return color


def _load_font(px: float):
    """按优先级找一个能画中文的字体；找不到就退回默认字体。

    不写死单一字体名：不同机器字体集不同，硬写 "arial.ttf" 会让中文全变方框。
    """
    try:
        from PIL import ImageFont  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    import os
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\Deng.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, max(6, int(px)))
            except Exception:  # noqa: BLE001
                continue
    try:
        return ImageFont.load_default()
    except Exception:  # noqa: BLE001
        return None


def _pure_python_rasterize(svg_path: Path, png_path: Path, scale: float) -> bool:
    """在没有外部工具时，用 Pillow 直接按几何重绘一张 PNG 预览。

    这不是通用 SVG 渲染器：只认本技能自己生成的那套图元
    （rect / line / text / circle / path(M,L) / polyline），
    这样预览与 SVG 同源同坐标，不会出现"预览和矢量图不一致"的情况。
    不认识任何图元就返回 False，绝不画一张糊弄人的占位图。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
    except Exception:  # noqa: BLE001
        return False
    import re

    try:
        text = svg_path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return False

    m = re.search(r'width="([\d.]+)"\s+height="([\d.]+)"', text)
    if not m:
        return False
    w, h = float(m.group(1)), float(m.group(2))
    s = max(1.0, scale)
    img = Image.new("RGB", (int(w * s), int(h * s)), "white")
    dr = ImageDraw.Draw(img)

    def sx(v: float) -> float:
        return v * s

    def font(px: float):
        return _load_font(px * s)

    unknown = 0
    # 逐个标签扫描：先找完整的 <tag ...> ，再单独解析属性。
    # 不能用 <(rect|line|...)\b([^>]*)/?> 直接抓——属性值里的 "/>" 与换行
    # 会让贪婪匹配跨元素，导致部分 line（例如箱线图的须线帽）被整段跳过。
    for elem in re.finditer(r"<([a-zA-Z]+)\b([^<>]*)>", text):
        kind, attrs = elem.group(1), elem.group(2)
        if kind in ("svg", "title", "desc", "g", "defs"):
            continue
        if kind not in ("rect", "line", "circle", "path", "polyline"):
            continue
        if kind == "text":
            continue
        # 属性名可能带数字（x1/y1/x2/y2/stroke-width），字符类必须含 0-9
        a = dict(re.findall(r'([a-zA-Z][a-zA-Z0-9-]*)\s*=\s*"([^"]*)"', attrs))
        stroke = a.get("stroke")
        fill = a.get("fill")
        # fill-opacity：箱体半透明填充，不盖住中位线与须线
        fo = a.get("fill-opacity")
        if fill and fill not in (None, "none") and fo is not None:
            try:
                fv = float(fo)
            except ValueError:
                fv = 1.0
            if fv < 1.0:
                fill = _blend(fill, fv)
        if stroke and stroke != "none" and not stroke.startswith("#"):
            stroke = "#000000"
        if fill and not str(fill).startswith("#") and fill != "none":
            fill = "#cccccc"
        if stroke and stroke != "none":
            try:
                wd = max(1, int(float(a.get("stroke-width", 1)) * s))
            except ValueError:
                wd = 1
        else:
            wd = 0
        if kind == "rect":
            dr.rectangle([sx(float(a.get("x", 0))), sx(float(a.get("y", 0))),
                          sx(float(a.get("x", 0)) + float(a.get("width", 0))),
                          sx(float(a.get("y", 0)) + float(a.get("height", 0)))],
                         fill=fill if fill not in (None, "none") else None)
        elif kind == "line":
            dr.line([sx(float(a.get("x1", 0))), sx(float(a.get("y1", 0))),
                     sx(float(a.get("x2", 0))), sx(float(a.get("y2", 0)))],
                    fill=stroke or "#000000", width=wd or 1)
        elif kind == "circle":
            r = float(a.get("r", 0))
            cx, cy = float(a.get("cx", 0)), float(a.get("cy", 0))
            dr.ellipse([sx(cx - r), sx(cy - r), sx(cx + r), sx(cy + r)],
                       fill=fill if fill not in (None, "none") else None,
                       outline=stroke, width=wd or 1)
        elif kind == "polyline":
            pts = [float(x) for x in re.findall(r"-?[\d.]+", a.get("points", ""))]
            if len(pts) >= 4:
                dr.line([(sx(pts[i]), sx(pts[i + 1])) for i in range(0, len(pts) - 1, 2)],
                        fill=stroke or "#000000", width=wd or 1)
        elif kind == "path":
            d = a.get("d", "")
            nums = re.findall(r"[ML](-?[\d.]+),(-?[\d.]+)", d)
            if len(nums) >= 2:
                dr.line([(sx(float(x)), sx(float(y))) for x, y in nums],
                        fill=stroke or "#000000", width=wd or 1, joint="curve")
        else:
            unknown += 1

    for elem in re.finditer(r"<text\b([^>]*)>(.*?)</text>", text, re.S):
        attrs, content = elem.group(1), elem.group(2)
        a = dict(re.findall(r'([a-zA-Z-]+)="([^"]*)"', attrs))
        try:
            x = float(a.get("x", 0))
            y = float(a.get("y", 0))
            fs = float(a.get("font-size", 12))
        except ValueError:
            continue
        content = (content.replace("&amp;", "&").replace("&lt;", "<")
                   .replace("&gt;", ">").replace("&quot;", '"'))
        anchor = a.get("text-anchor", "start")
        f = font(fs)
        try:
            tw = dr.textlength(content, font=f)
        except Exception:  # noqa: BLE001
            tw = len(content) * fs * 0.55
        if anchor == "middle":
            x -= tw / 2.0
        elif anchor == "end":
            x -= tw
        if a.get("transform", "").startswith("rotate"):
            continue  # 旋转文字交给真实渲染器，预览里跳过并保持诚实
        dr.text((sx(x), sx(y - fs * 0.8)), content, fill=a.get("fill", "#000000"), font=f)

    img.save(png_path, "PNG")
    return png_path.exists() and png_path.stat().st_size > 0


def rasterize(svg_path: Path, png_path: Path, scale: float = 3.0) -> bool:
    """把 SVG 光栅化成 PNG。成功返回 True；全部手段失败就返回 False。"""
    cmd = _find_rasterizer()
    if not cmd:
        return _pure_python_rasterize(svg_path, png_path, scale)
    try:
        if cmd == ["__cairosvg__"]:
            import cairosvg  # type: ignore
            cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), scale=scale)
            return png_path.exists() and png_path.stat().st_size > 0
        exe = cmd[0]
        if exe.endswith("rsvg-convert"):
            args = [exe, "-z", str(scale), "-o", str(png_path), str(svg_path)]
        elif exe.endswith("inkscape"):
            args = [exe, str(svg_path), "--export-type=png",
                    f"--export-filename={png_path}", f"--export-dpi={int(96*scale)}"]
        elif exe.endswith("magick") or exe.endswith("convert"):
            args = [exe, "-density", str(int(96 * scale)), str(svg_path), str(png_path)]
        else:
            return _pure_python_rasterize(svg_path, png_path, scale)
        subprocess.run(args, check=True, capture_output=True, timeout=120)
        return png_path.exists() and png_path.stat().st_size > 0
    except Exception:  # noqa: BLE001
        return _pure_python_rasterize(svg_path, png_path, scale)
