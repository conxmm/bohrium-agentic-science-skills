#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""spec_render —— 模式二：案例没有底图文件、只给了结构化图形描述时，按声明坐标重建 SVG。

三种模式里最"退让"的一种：几何全部来自案例声明的坐标，绝不猜。
支持矩形/线/折线/圆/椭圆/箭头/文字；不认识的图元类型记进 ``unsupported`` 并继续。
"""
from __future__ import annotations

import re

from svg_draw import SvgDoc  # noqa: WPS433

_KNOWN = {"rect", "box", "rectangle", "line", "segment", "polyline", "circle", "dot",
          "ellipse", "arrow", "arrow_line", "text", "label"}


def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def build_svg(fig: dict, labels: list[dict], fonts_css: dict, cfg: dict) -> tuple[str, dict]:
    """返回 (svg 文本, 构建报告)。``labels`` 已含排好的 fit/lines。"""
    colors = cfg.get("colors") or {}
    W = _f(fig.get("width"), _f((fig.get("canvas") or {}).get("width"), 900))
    H = _f(fig.get("height"), _f((fig.get("canvas") or {}).get("height"), 460))
    ink_primary = colors.get("ink_primary", "#1a1a1a")
    ink_secondary = colors.get("ink_secondary", "#3c3c3c")
    doc = SvgDoc(W, H, meta={"source": "spec_render", "figure_id": fig.get("figure_id", "")})
    report = {"shapes": 0, "labels": 0, "arrows": 0, "unsupported": []}

    doc.rect(0, 0, W, H, fill=colors.get("canvas", "#ffffff"), stroke=None, sw=0)
    marker_url = None

    for sh in fig.get("shapes") or []:
        kind = str(sh.get("type") or sh.get("kind") or "").lower()
        fill = sh.get("fill") or "none"
        stroke = sh.get("stroke") or ink_primary
        sw = _f(sh.get("stroke_width"), 1.0)
        extra = _extras(sh)
        try:
            if kind in ("rect", "box", "rectangle"):
                doc.rect(_f(sh.get("x")), _f(sh.get("y")),
                         _f(sh.get("width"), _f(sh.get("w"))),
                         _f(sh.get("height"), _f(sh.get("h"))),
                         fill=fill, stroke=stroke, sw=sw, rx=_f(sh.get("rx")), extra=extra)
            elif kind in ("line", "segment"):
                doc.line(_f(sh.get("x1")), _f(sh.get("y1")),
                         _f(sh.get("x2")), _f(sh.get("y2")), stroke=stroke, sw=sw,
                         extra=extra)
            elif kind in ("polyline",):
                pts = sh.get("points") or []
                if len(pts) >= 2:
                    d = "M " + " L ".join(f"{_f(p[0])},{_f(p[1])}" for p in pts)
                    doc.path(d, fill="none", stroke=stroke, sw=sw, extra=extra)
                else:
                    report["unsupported"].append({"type": kind, "why": "points 少于 2 个"})
                    continue
            elif kind in ("circle", "dot"):
                doc.circle(_f(sh.get("cx")), _f(sh.get("cy")), _f(sh.get("r"), 3),
                           fill=fill, stroke=stroke, sw=sw, extra=extra)
            elif kind == "ellipse":
                doc.ellipse(_f(sh.get("cx")), _f(sh.get("cy")), _f(sh.get("rx")),
                            _f(sh.get("ry")), fill=fill, stroke=stroke, sw=sw, extra=extra)
            elif kind in ("arrow", "arrow_line"):
                if marker_url is None:
                    marker_url = doc.add_marker_arrow("arrow", ink_secondary, 7.5)
                x1, y1, x2, y2 = (_f(sh.get("x1")), _f(sh.get("y1")),
                                  _f(sh.get("x2")), _f(sh.get("y2")))
                if sh.get("from") and sh.get("to"):
                    x1, y1 = _f(sh["from"][0]), _f(sh["from"][1])
                    x2, y2 = _f(sh["to"][0]), _f(sh["to"][1])
                extra = dict(extra or {})
                extra["marker-end"] = marker_url
                doc.line(x1, y1, x2, y2, stroke=stroke, sw=sw, extra=extra)
                report["arrows"] += 1
            else:
                report["unsupported"].append({"type": kind, "raw": str(sh)[:120]})
                continue
            report["shapes"] += 1
        except (TypeError, ValueError, KeyError, IndexError) as exc:
            report["unsupported"].append({"type": kind,
                                          "why": f"{type(exc).__name__}: {exc}"})

    for lab in labels:
        if _emit_label(doc, lab, fonts_css, ink_primary):
            report["labels"] += 1
    return doc.to_string(title=fig.get("title") or fig.get("figure_id") or "figure"), report


def _extras(sh: dict) -> dict:
    out = {}
    for k, v in sh.items():
        if str(k).startswith("data-") or k in ("id", "class", "opacity"):
            out[k] = v
    return out


def _emit_label(doc: SvgDoc, lab: dict, fonts_css: dict, ink_primary: str) -> int:
    fit = lab.get("fit") or {}
    lines = fit.get("lines") or []
    if not lines or not lab.get("box"):
        return 0
    box = lab["box"]
    align = lab.get("align") or "center"
    valign = lab.get("valign") or "middle"
    size = fit.get("size") or 10.0
    lh = fit.get("line_height") or size * 1.18
    total = lh * len(lines)
    if valign == "top":
        first = box["y"] + lh * 0.82
    elif valign == "bottom":
        first = box["y"] + box["h"] - total + lh * 0.82
    else:
        first = box["y"] + (box["h"] - total) / 2 + lh * 0.82
    if align == "middle":
        x, anchor = box["x"] + box["w"] / 2, "middle"
    elif align == "end":
        x, anchor = box["x"] + box["w"], "end"
    else:
        x, anchor = box["x"], "start"
    extra = {"data-label-id": lab.get("label_id", "")}
    for i, ln in enumerate(lines):
        lang = getattr(ln, "lang", "") or lab.get("lang", "")
        role = role_for(ln.text, lab)
        doc.text(x, first + i * lh, ln.text,
                 font_family=fonts_css.get(role, fonts_css.get("sans_cjk", "sans-serif")),
                 size=size, fill=lab.get("fill") or ink_primary, anchor=anchor,
                 extra=dict(extra, **{"data-lang": lang}))
    return len(lines)


def role_for(text: str, lab: dict | None = None) -> str:
    """按内容判定字族角色：CJK 用中文字体（否则豆腐），符号用符号字体，其余拉丁。"""
    if re.search(r"[\u2e80-\u9fff]", text or ""):
        return "sans_cjk"
    if re.search(r"[±°μΩΔαβ⁻¹·×−Ω]", text or ""):
        return "math_symbol"
    return (lab or {}).get("font_role") or "sans_latin"
