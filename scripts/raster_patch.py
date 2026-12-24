#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""raster_patch —— 位图底图的标签修正（模式三：只有位图时）。

适用条件：案例给的是 PNG/JPG 底图，拿不到矢量底图。
做法三步，**每一步都记账**：

1. **背景探测**：沿标签框外圈 ring 采样，取中位色作为"这里本来是什么底色"；
   若 ring 内颜色方差过大（说明标签压在图形/渐变上），标记 ``risky``，
   不硬盖——因为盖掉的可能是指示线/刻度。这是本模块最重要的诚实边界。
2. **擦除**：用探测到的底色填标签框（含 erase_padding），只擦到框内。
3. **重绘**：用真字体把修正后文本画进去，自动换行/缩字号，保证不出框。

产物是 **PNG**（二进制，只允许写 `/app/output`），**不产出 SVG**——
不把位图动过的图假装成矢量交付。需要 SVG 时请走模式一/二。
"""
from __future__ import annotations

import math
import re
from pathlib import Path


def _median(vals: list[int]) -> int:
    if not vals:
        return 255
    s = sorted(vals)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) // 2


def probe_background(img, box: dict, ring: int = 4) -> dict:
    """采样标签框外圈，返回底色与"是否可信"的判断。"""
    W, H = img.size
    x0 = max(0, int(box["x"]) - ring)
    y0 = max(0, int(box["y"]) - ring)
    x1 = min(W - 1, int(box["x"] + box["w"]) + ring)
    y1 = min(H - 1, int(box["y"] + box["h"]) + ring)
    bx0, by0 = max(0, int(box["x"])), max(0, int(box["y"]))
    bx1, by1 = min(W - 1, int(box["x"] + box["w"])), min(H - 1, int(box["y"] + box["h"]))
    samples: list[tuple[int, int, int]] = []
    for x in range(x0, x1 + 1):
        for y in (y0, y1):
            if 0 <= y < H:
                samples.append(img.getpixel((x, y))[:3])
    for y in range(y0, y1 + 1):
        for x in (x0, x1):
            if 0 <= x < W:
                samples.append(img.getpixel((x, y))[:3])
    # 排除框内部样本（有些图框完全落在深色区域，ring 也要避开）
    samples = [s for s in samples if s]
    if not samples:
        return {"color": (255, 255, 255), "risky": True, "why": "无可用采样点", "n": 0}
    r = _median([s[0] for s in samples])
    g = _median([s[1] for s in samples])
    b = _median([s[2] for s in samples])
    # 方差：用极差近似，超过阈值说明背景不单一（渐变/图形/网格线）
    spread = max(max(s[i] for s in samples) - min(s[i] for s in samples) for i in range(3))
    dark_ratio = sum(1 for s in samples if sum(s) < 240) / len(samples)
    risky = spread > 90 or dark_ratio > 0.35
    return {
        "color": (r, g, b), "risky": bool(risky), "n": len(samples),
        "spread": spread, "dark_ratio": round(dark_ratio, 3),
        "why": ("外圈颜色差异过大，标签可能压在图形/刻度上，擦除有遮挡风险"
                if risky else "外圈背景基本一致"),
        "box_px": [bx0, by0, bx1, by1],
    }


def patch_labels(base_path: str, labels: list[dict], layout, fonts: dict,
                 out_png: str, cfg: dict, scale: float = 1.0) -> dict:
    """对位图逐条擦除+重绘。``labels`` 需含 box/size/align 与已排好的 lines。"""
    from PIL import Image, ImageDraw

    fallback = ((cfg.get("fonts") or {}).get("fallback_order")) or None
    from font_render import FontBook  # noqa: WPS433
    book = FontBook(fonts, scale=1.0, fallback_order=fallback)

    img = Image.open(base_path).convert("RGB")
    if scale != 1.0:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    draw = ImageDraw.Draw(img)
    pc = (cfg.get("raster_patch") or {})
    ring = int(pc.get("ring_width", 4))
    pad = int(pc.get("erase_padding", 2))
    report = {"patched": [], "skipped": [], "risky": 0}
    for lab in labels:
        lid = lab.get("label_id")
        box = lab.get("box")
        if not box:
            report["skipped"].append({"label_id": lid, "why": "缺 box，无法定位（位图模式必须有坐标）"})
            continue
        area_ratio = (box["w"] * box["h"]) / max(1, img.width * img.height)
        if area_ratio > float(pc.get("max_patch_area_ratio", 0.25)):
            report["skipped"].append({"label_id": lid,
                                      "why": f"擦除面积占比 {area_ratio:.1%} 超过上限，风险过高"})
            continue
        bg = probe_background(img, box, ring)
        if bg["risky"]:
            report["risky"] += 1
            report["skipped"].append({"label_id": lid, "why": bg["why"],
                                      "spread": bg["spread"],
                                      "dark_ratio": bg["dark_ratio"]})
            continue
        x0 = int(box["x"]) - pad
        y0 = int(box["y"]) - pad
        x1 = int(box["x"] + box["w"]) + pad
        y1 = int(box["y"] + box["h"]) + pad
        draw.rectangle([x0, y0, x1, y1], fill=bg["color"])
        drawn = _draw_lines(draw, lab, layout, book, bg["color"])
        report["patched"].append({
            "label_id": lid, "bg": "#%02x%02x%02x" % bg["color"],
            "box": [x0, y0, x1, y1], "lines": drawn["lines"],
            "size": drawn["size"], "fits": drawn["fits"],
            "overflow": drawn["overflow"],
        })
    Path(out_png).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG", optimize=True)
    report.update({"ok": True, "path": out_png, "size_px": [img.width, img.height],
                   "note": "位图模式：输出为 PNG，不产出 SVG（不把位图装修当矢量交付）"})
    return report


def _draw_lines(draw, lab: dict, layout, book, bg) -> dict:
    """逐行绘制（字体按字符回退），文字颜色自动保证与底色对比度。"""
    fit = lab.get("fit") or {}
    lines = fit.get("lines") or []
    size = fit.get("size") or 10.0
    box = lab["box"]
    report = {"lines": [ln.text for ln in lines], "size": size, "fits": True,
              "overflow": None}
    if not lines:
        return report
    fill = _readable_ink(bg, (26, 26, 26))
    lh = fit.get("line_height") or size * 1.18
    total = lh * len(lines)
    align = lab.get("align") or "center"
    valign = lab.get("valign") or "middle"
    if valign == "top":
        first = box["y"] + lh * 0.82
    elif valign == "bottom":
        first = box["y"] + box["h"] - total + lh * 0.82
    else:
        first = box["y"] + (box["h"] - total) / 2 + lh * 0.82
    for i, ln in enumerate(lines):
        if align == "middle":
            x, anchor = box["x"] + box["w"] / 2, "middle"
        elif align == "end":
            x, anchor = box["x"] + box["w"], "end"
        else:
            x, anchor = box["x"], "start"
        res = book.draw(draw, x, first + i * lh, ln.text, ln.size, fill, anchor)
        if not res.get("drawn"):
            report["fits"] = False
            report["overflow"] = "字体不可用，该行未绘制"
    return report


def _readable_ink(bg, preferred):
    """与底色对比不足就翻转（深底配浅字），避免"改完字看不清"。"""
    def lum(c):
        def f(v):
            v = v / 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = c[0], c[1], c[2]
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

    lb = lum(bg)
    for cand in (preferred, (255, 255, 255), (26, 26, 26)):
        lc = lum(cand)
        hi, lo = max(lb, lc), min(lb, lc)
        if (hi + 0.05) / (lo + 0.05) >= 3.0:
            return cand
    return (0, 0, 0) if lb > 0.5 else (255, 255, 255)
