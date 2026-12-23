#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rerun matching PNG previews from the same content model as the SVG.

The preview is NOT a rasterisation of the SVG (no rasteriser is available). It
is redrawn from the *same* layout dict the SVG renderer produced, with the same
tokens, so the two cannot drift: any layout change shows up in both files in the
same run.
"""
from __future__ import annotations

PNG_ROLE = {"title": "sans_cjk_bold", "node_label": "sans_cjk",
            "stage_label": "sans_cjk_bold", "legend_label": "sans_cjk",
            "panel_tag": "sans_cjk_bold", "connector_label": "math_symbol",
            "axis": "math_symbol", "bar_label": "sans_cjk", "bar_value": "math_symbol"}


def draw_preview(canvas_mod, fig: dict, layout: dict, styler, measure, out_path: str,
                 png_cfg: dict) -> dict:
    """Draw one PNG that matches the SVG content of the same figure."""
    scale = float(png_cfg.get("scale", 2.0))
    bg = styler.color("canvas")
    cv = canvas_mod.Canvas(layout["width"], layout["height"], scale=scale, bg=bg)

    for el in layout["elements"]["rect"]:
        cv.rect(float(el.get("x", 0)), float(el.get("y", 0)),
                float(el.get("width", 0)), float(el.get("height", 0)),
                fill=el.get("fill") if el.get("fill") != "none" else None,
                stroke=el.get("stroke"), sw=float(el.get("stroke-width", 1.0)),
                rx=float(el.get("rx", 0) or 0))
    for el in layout["elements"]["line"]:
        cv.line(float(el["x1"]), float(el["y1"]), float(el["x2"]), float(el["y2"]),
                el.get("stroke", "#000"), float(el.get("stroke-width", 1.0)))
    for el in layout["elements"]["circle"]:
        cv.circle(float(el["cx"]), float(el["cy"]), float(el["r"]),
                  fill=el.get("fill") if el.get("fill") != "none" else None,
                  stroke=el.get("stroke"), sw=float(el.get("stroke-width", 1.0)))
    for el in layout["elements"]["path"]:
        _draw_path(cv, el)

    drawn_texts = 0
    for el in layout["elements"]["text"]:
        anchor = {"start": "left", "middle": "center", "end": "right"}[
            el.get("text-anchor", "start")]
        size = float(el.get("font-size", 12))
        body = (el.get("tspans") and " ".join(t.get("text", "") for t in el["tspans"])
                or el.get("text_all", ""))
        # 字族按**内容**选，而不是按元素角色选：声明了拉丁字体却画中文就是豆腐块。
        role = styler.font_role_for_text(body) if body.strip() else PNG_ROLE.get(
            el.get("data-role") or "", "sans_cjk")
        if el.get("data-role") in ("title", "panel_tag", "stage_label") and not any(
                ord(c) > 0x2E80 for c in body):
            role = "sans_cjk_bold"
        fref = styler.font_ref(role)
        if not fref["path"]:
            continue
        if el.get("tspans"):
            x = float(el.get("x", 0))
            y = float(el.get("y", 0))
            for i, t in enumerate(el["tspans"]):
                yy = y + (float(t.get("dy", 0) or 0))
                cv.text(x, yy, t.get("text", ""), fref["path"], fref["index"], size,
                        fill=el.get("fill", "#1a1a1a"), anchor=anchor)
                drawn_texts += 1
        else:
            cv.text(float(el.get("x", 0)), float(el.get("y", 0)), el.get("text_all", ""),
                    fref["path"], fref["index"], size, fill=el.get("fill", "#1a1a1a"),
                    anchor=anchor)
            drawn_texts += 1

    cv.save(out_path)
    return {"png": out_path, "scale": scale, "width_px": int(round(layout["width"] * scale)),
            "height_px": int(round(layout["height"] * scale)), "texts_drawn": drawn_texts}


def _role_of_text(el: dict) -> str:
    return PNG_ROLE.get(el.get("data-role") or "", "sans_cjk")


def _parse_path(d: str) -> list[tuple[str, list[float]]]:
    """Minimal SVG path -> command list (M/L/Q/A/Z, absolute only)."""
    import re
    out: list[tuple[str, list[float]]] = []
    cmd = "M"
    vals: list[float] = []
    for tok in re.findall(r"[MLQAZ]|-?\d+(?:\.\d+)?", d):
        if tok.isalpha():
            if vals:
                out.append((cmd, vals))
                vals = []
            cmd = tok
        else:
            vals.append(float(tok))
    if vals:
        out.append((cmd, vals))
    return out


def _draw_path(cv, el: dict) -> None:
    d = el.get("d", "")
    stroke = el.get("stroke")
    fill = el.get("fill")
    stroke = None if stroke in (None, "", "none") else stroke
    fill = None if fill in (None, "", "none") else fill
    cmds = _parse_path(d)
    pts: list[tuple[float, float]] = []
    for cmd, vals in cmds:
        if cmd == "M":
            pts.append((vals[0], vals[1]))
        elif cmd == "L":
            for i in range(0, len(vals) - 1, 2):
                pts.append((vals[i], vals[i + 1]))
        elif cmd == "Q":
            # sample the quadratic so the preview follows the same curve
            x0, y0 = pts[-1]
            cx, cy, x1, y1 = vals[0], vals[1], vals[2], vals[3]
            for t in (0.25, 0.5, 0.75, 1.0):
                mt = 1 - t
                pts.append((mt * mt * x0 + 2 * mt * t * cx + t * t * x1,
                            mt * mt * y0 + 2 * mt * t * cy + t * t * y1))
        elif cmd == "A":
            # circle/arc approximations: treat as straight to the endpoint
            pts.append((vals[-2], vals[-1]))
    if len(pts) < 2:
        return
    sp = [(cv._s(x), cv._s(y)) for x, y in pts]
    if fill:
        cv.d.polygon(sp, fill=_rgba(fill))
    if stroke:
        lw = float(el.get("stroke-width", 1.0))
        cv.d.line(sp, fill=_rgba(stroke),
                  width=max(1, int(round(lw * cv.scale))), joint="curve")
        if el.get("marker-end"):
            # 预览里也要有箭头，否则 PNG 与 SVG 观感不一致（箭头是方向语义，不能省）
            _arrow_head(cv, pts[-1], pts[-2] if len(pts) > 1 else pts[0],
                        _rgba(stroke), size=7.5)


def _arrow_head(cv, tip, prev, rgba, size: float = 7.5) -> None:
    """在已缩放的画布上补画箭头。tip/prev 是文档坐标，必须先乘 scale。"""
    import math
    x, y = cv._s(tip[0]), cv._s(tip[1])
    px, py = cv._s(prev[0]), cv._s(prev[1])
    ang = math.atan2(y - py, x - px)
    s = size * cv.scale * 0.55
    p1 = (x, y)
    p2 = (x - s * 1.6 * math.cos(ang) + s * 0.8 * math.sin(ang),
          y - s * 1.6 * math.sin(ang) - s * 0.8 * math.cos(ang))
    p3 = (x - s * 1.6 * math.cos(ang) - s * 0.8 * math.sin(ang),
          y - s * 1.6 * math.sin(ang) + s * 0.8 * math.cos(ang))
    cv.d.polygon([p1, p2, p3], fill=rgba)


def _rgba(c):
    if c is None:
        return (0, 0, 0, 255)
    r = str(c).strip().lstrip("#")
    named = {"white": "ffffff", "black": "000000", "none": "000000"}
    r = named.get(r.lower(), r)
    if len(r) == 3:
        r = "".join(ch * 2 for ch in r)
    if len(r) < 6:
        return (0, 0, 0, 255)
    return int(r[0:2], 16), int(r[2:4], 16), int(r[4:6], 16), 255


def find_unresolved_svg_languages(elements: dict) -> list[str]:
    """The renderer must not emit a bilingual pair unless the case asked for it."""
    langs = set()
    for el in elements["text"]:
        for t in el.get("tspans") or []:
            langs.add(t.get("data-lang", "none"))
    return sorted(langs)
