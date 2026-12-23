#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""figure_render —— 系列图的统一渲染器（SVG 主产物 + PNG 预览同源）。

核心思想
--------
**同一份 tokens → 同一个 renderer → 所有图**。任何一个图元都不允许自带
颜色/字号/线宽常量，必须通过 ``Styler`` 从 style config 解析。这样"新增一张图
沿用已确认的样式"是机制保证，而不是提示词祈祷。

支持三类常见系列图（按 case 里 stage 的语义自动判断，也可用 kind 显式指定）：

* ``skeleton_flow``  骨架式工艺链：左侧阶段名 + 右侧节点由连接线串联
* ``grouped_bars``   对照分组：每行一个对象，右侧数值条 + 数值标签
* ``presentation``   示意/表征排版：按输入顺序等宽铺开的节点卡

渲染确定性：同一输入 + 同一 style config ⇒ 逐字节相同的 SVG（无时间戳、无 dict
顺序依赖、无随机量），因此可以做"增量渲染只更新变化图"的回归比对。
"""
from __future__ import annotations

import math
from typing import Any

from series_audit import extract_elements
from svg_draw import SvgDoc, rounded_path, _n

GENERIC_MARKER = {
    "prims": [
        {"t": "circle", "cx": 12, "cy": 12, "r": 8.0, "fill": "none"},
        {"t": "path", "d": "M12,8 L12,16 M8,12 L16,12", "fill": "none"},
    ]
}


# ===========================================================================
# 样式解析：token 名字 -> 实际取值。所有取值必须能在 config 里找到。
# ===========================================================================
class Styler:
    def __init__(self, tokens: dict, icons: dict, mapping: dict, resolved_fonts: dict):
        self.t = tokens or {}
        self.icons = (icons or {}).get("icons") or {}
        self.icon_policy = (icons or {}).get("alias_policy") or {}
        self.mapping = mapping or {}
        self.fonts = resolved_fonts or {}
        self.palette = (self.t.get("palette") or {}).get("roles") or {}
        self.sw = self.t.get("stroke_widths") or {}
        self.ts = self.t.get("type_scale") or {}
        self.radii = self.t.get("radii") or {}
        self.objects = self.t.get("objects") or {}
        self.margin = (self.t.get("canvas") or {}).get("margin") or {}
        self.unresolved_assets: list[dict] = []
        self.palette_misses: list[dict] = []
        self.used_icons: set[str] = set()

    # ---- 基础取值 ----
    def color(self, role: str) -> str:
        if role in self.palette:
            return self.palette[role]
        if isinstance(role, str) and role in ("none", "transparent"):
            return "none"
        if isinstance(role, str) and role.startswith("#"):
            return role
        # 语义软色：<role>_soft 必须显式登记，否则回退到 primary/muted 而不是现场生成
        if isinstance(role, str) and role.endswith("_soft") and role[:-5] in self.palette:
            return self.palette[role[:-5]]
        return self.palette.get("ink_primary", "#1f2b3a")

    def sem_color(self, semantic: str, soft: bool = False) -> str:
        key = f"{semantic}_soft" if soft else semantic
        if key in self.palette:
            return self.palette[key]
        # 未登记 soft：显式退到 canvas，并留下记录（audit 会把它当违规暴露）
        self.palette_misses.append({"semantic": semantic, "soft": soft, "key": key})
        return self.palette.get("canvas" if soft else "accent", "#ffffff")

    def font_role_for_text(self, text: str) -> str:
        """按文本内容选字族：含 CJK 用中文字体，纯拉丁/符号用 math_symbol。

        这样同一个标签在不同图的渲染路径下不会因为"声明了拉丁字体却装了中文"
        而掉字——掉字是排版崩坏的头号原因。
        """
        if any(ord(ch) > 0x2E80 for ch in text or ""):
            return "sans_cjk"
        return "math_symbol"

    def width(self, token: str) -> float:
        if isinstance(token, (int, float)):
            return float(token)
        if token in self.sw:
            return float(self.sw[token])
        return float(self.sw.get("base", 1.4))

    def size(self, token: str) -> float:
        if isinstance(token, (int, float)):
            return float(token)
        if token in self.ts:
            return float(self.ts[token])
        return float(self.ts.get("body", 13))

    def font_ref(self, role: str) -> dict:
        fam = self.fonts.get(role) or {}
        return {
            "family": fam.get("css_family") or "sans-serif",
            "path": fam.get("path"),
            "index": int(fam.get("index") or 0),
            "status": fam.get("status", "missing"),
        }

    def object_spec(self, shape: str) -> dict:
        return self.objects.get(shape) or self.objects.get("node") or {}

    # ---- 素材解析 ----
    def resolve_asset(self, asset_id: str | None, label: str = "") -> dict:
        """按 mapping 的 resolution_order 逐级解析，全部记录来源。"""
        assets = self.mapping.get("assets") or []
        defaults = self.mapping.get("defaults") or {}
        if asset_id:
            for a in assets:
                if a.get("id") == asset_id:
                    return self._asset_payload(a, f"id:{asset_id}")
            for a in assets:
                if asset_id in (a.get("aliases") or []):
                    return self._asset_payload(a, f"alias:{asset_id}")
        aliases = self.icon_policy.get("aliases") or {}
        for cand in (asset_id or "", label or ""):
            key = str(cand).strip().lower()
            if key in aliases:
                icon = aliases[key]
                return {"asset_id": key, "icon": icon, "shape": None,
                        "semantic": defaults.get("semantic", "accent"),
                        "role": defaults.get("role", "process"),
                        "label_style": "node_label_cjk",
                        "icon_source": f"icon_alias:{key}"}
        hints = self.icon_policy.get("keyword_hints") or {}
        probe = f"{asset_id or ''} {label or ''}".lower()
        for icon, keys in hints.items():
            if any(str(k).lower() in probe for k in keys):
                return {"asset_id": asset_id or label, "icon": icon, "shape": None,
                        "semantic": defaults.get("semantic", "accent"),
                        "role": defaults.get("role", "process"),
                        "label_style": "node_label_cjk",
                        "icon_source": f"keyword:{icon}"}
        fb = self.icon_policy.get("fallback") or "generic_marker"
        self.unresolved_assets.append(
            {"asset": asset_id, "label": label, "fallback_icon": fb})
        return {"asset_id": asset_id or label, "icon": fb, "shape": None,
                "semantic": "neutral", "role": defaults.get("role", "process"),
                "label_style": "node_label_cjk",
                "icon_source": "fallback:generic_marker"}

    @staticmethod
    def _asset_payload(a: dict, source: str) -> dict:
        return {
            "asset_id": a.get("id"),
            "icon": a.get("icon"),
            "shape": a.get("shape"),
            "semantic": a.get("semantic", "accent"),
            "role": a.get("role", "process"),
            "label_style": a.get("label_style", "node_label_cjk"),
            "icon_source": source,
        }

    # ---- 图标 ----
    def icon_prims(self, name: str) -> tuple[list[dict], str]:
        if name in self.icons:
            self.used_icons.add(name)
            return self.icons[name]["prims"], "library"
        fb = self.icon_policy.get("fallback") or "generic_marker"
        self.used_icons.add(fb)
        return (self.icons.get(fb) or GENERIC_MARKER)["prims"], "fallback"


# ===========================================================================
# 文本测量（Pillow 真值；缺失时退回等宽估算，并在 uncertainty 记录）
# ===========================================================================
class Measurer:
    def __init__(self, styler: Styler, note: list[dict]):
        self.s = styler
        self.note = note
        self.cache: dict[tuple, Any] = {}
        self.degraded = False

    def font(self, role: str, size: float):
        ref = self.s.font_ref(role)
        key = (ref["path"], ref["index"], round(size, 2))
        if key in self.cache:
            return self.cache[key]
        f = None
        if ref["path"]:
            try:
                from PIL import ImageFont  # noqa: WPS433
                f = ImageFont.truetype(ref["path"], max(1, int(round(size))),
                                       index=ref["index"])
            except (ImportError, OSError, TypeError, ValueError, AttributeError) as exc:
                f = None
                if not self.degraded:
                    self.degraded = True
                    self.note.append({
                        "about": f"字体度量（角色 {role}）",
                        "why": f"{type(exc).__name__}: {exc}",
                        "handling": "文字宽度改为按字符类别估算（CJK 0.55em / 拉丁 0.52em），"
                                    "换行点与框宽可能有 1-2 字偏差；SVG 输出不受影响",
                    })
        elif not self.degraded:
            self.degraded = True
            self.note.append({
                "about": f"字体度量（角色 {role}）",
                "why": "该字族未解析到任何可用字体文件（path 为空）",
                "handling": "改用等宽估算度量；图稿仍按降级字族名输出，排版可能需要人工复核",
            })
        self.cache[key] = f
        return f

    def width(self, role: str, text: str, size: float) -> float:
        f = self.font(role, size)
        if f is not None:
            return float(f.getlength(text))
        cjk = sum(1 for ch in text if ord(ch) > 0x2E80)
        return (cjk * 0.55 + (len(text) - cjk) * 0.52) * size


# ===========================================================================
# 单个图稿的渲染
# ===========================================================================
def render_figure(fig: dict, styler: Styler, measure: Measurer,
                  lane_labels: dict, warnings: list[dict]) -> dict:
    """渲染一张图，返回 {svg_text, layout, elements, records}。"""
    layout_kind = fig.get("kind") or _infer_kind(fig)
    if layout_kind == "grouped_bars":
        return _render_grouped_bars(fig, styler, measure, lane_labels, warnings)
    if layout_kind == "skeleton_flow":
        return _render_skeleton_flow(fig, styler, measure, lane_labels, warnings)
    return _render_presentation(fig, styler, measure, lane_labels, warnings)


def _infer_kind(fig: dict) -> str:
    if fig.get("bars"):
        return "grouped_bars"
    if fig.get("stages") and fig.get("connectors"):
        return "skeleton_flow"
    return "presentation"


def _canvas_size(fig: dict, styler: Styler) -> tuple[float, float]:
    w = float(fig.get("width") or (styler.t.get("canvas") or {}).get("default_width", 820))
    return w, 0.0  # 高度按内容算


def _title_block(doc: SvgDoc, fig: dict, styler: Styler, measure: Measurer,
                 x_left: float, x_right: float, y: float) -> float:
    """图题 + 面板号。返回内容区起始 y。"""
    m = styler.margin
    title = fig.get("title") or ""
    panel = fig.get("panel_tag") or ""
    y_cur = y
    if title or panel:
        size = styler.size("title")
        role = "sans_cjk_bold" if styler.font_ref("sans_cjk_bold")["path"] else "sans_cjk"
        fref = styler.font_ref(role)
        panel_w = 0.0
        if panel:
            psize = styler.size("panel_tag")
            pf = styler.font_ref("sans_cjk_bold")
            doc.text(x_left, y_cur + size, panel, pf["family"], psize,
                     fill=styler.color("ink_primary"), weight="bold",
                     extra={"data-role": "panel_tag"})
            panel_w = measure.width("sans_cjk_bold", panel, psize) + 10
        if title:
            doc.text(x_left + panel_w, y_cur + size, title, fref["family"], size,
                     fill=styler.color("ink_primary"), weight="bold",
                     extra={"data-role": "title"})
        y_cur += size * 1.15 + float((styler.t.get("canvas") or {}).get("title_gap", 12))
        doc.line(x_left, y_cur - 6, x_right, y_cur - 6, styler.color("rule"),
                 styler.width("thin"), extra={"data-role": "title_rule"})
        y_cur += 8
    return y_cur


def _node_box(label: str, styler: Styler, measure: Measurer, icon: bool = True,
              min_w: float = 96, pad: float = 12) -> tuple[float, float, float]:
    """按文字实测宽度算节点框宽，保证"文字不被裁"而不是"框宽拍脑袋"。"""
    fsize = styler.size("node_label")
    role = "sans_cjk"
    ratio = float((styler.t.get("objects") or {}).get("node", {})
                  .get("headroom_ratio", 2.6))
    tw = measure.width(role, label, fsize)
    body = tw * ratio  # 给加宽（如后续追加说明）留余量，同系列图一律同规则
    w = max(min_w, body + 2 * pad)
    line_h = fsize * float((styler.t.get("type_scale") or {}).get("line_height_ratio", 1.22))
    icon_s = float((styler.mapping.get("defaults") or {}).get("icon_size", 20))
    h = pad * 2 + fsize * 1.1 + (icon_s + 8 if icon else 0)
    h = max(h, line_h + pad * 2 + (icon_s + 8 if icon else 0))
    return round(w, 2), round(h, 2), fsize


def _draw_icon(doc: SvgDoc, styler: Styler, name: str, cx: float, cy: float,
               size: float, color: str, role_tag: str) -> None:
    prims, _src = styler.icon_prims(name)
    k = size / 24.0
    ox, oy = cx - size / 2.0, cy - size / 2.0
    # 线宽固定用 token 值，不随图标尺寸缩放：整套图里所有描边粗细必须一致
    sw = styler.width("base")
    for p in prims:
        t = p.get("t")
        fill = color if p.get("fill") == "dot" else "none"
        if t == "circle":
            doc.circle(ox + p["cx"] * k, oy + p["cy"] * k, p["r"] * k,
                       fill=fill, stroke=None if fill != "none" else color,
                       sw=sw, extra={"data-role": role_tag, "data-icon": name})
        elif t == "path":
            doc.path(_scale_path(p["d"], k, ox, oy), fill=fill,
                     stroke=None if fill != "none" else color, sw=sw,
                     extra={"data-role": role_tag, "data-icon": name})
        elif t == "rect":
            doc.rect(ox + p["x"] * k, oy + p["y"] * k, p["w"] * k, p["h"] * k,
                     fill="none", stroke=color, sw=sw,
                     extra={"data-role": role_tag, "data-icon": name})


def _scale_path(d: str, k: float, ox: float, oy: float) -> str:
    """把 24×24 图标坐标缩放到目标框。只处理 M/L/A/C/Q/Z 的绝对坐标。"""
    import re
    out: list[str] = []
    for tok in re.findall(r"[MLACQZmlacqz]|-?\d+(?:\.\d+)?", d):
        if tok.isalpha():
            out.append(tok)
        else:
            out.append(_n(float(tok) * k))
    # 把 x/y 对平移：按命令参数结构重排（SVG path 参数顺序固定）
    return _translate_path(out, ox, oy)


def _translate_path(tokens: list[str], ox: float, oy: float) -> str:
    """按 SVG path 各命令的参数结构，把坐标对逐个平移。"""
    arity = {"M": 2, "L": 2, "Q": 4, "C": 6, "A": 7, "Z": 0}
    out: list[str] = []
    i = 0
    cmd = "M"
    coords: list[float] = []
    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            if cmd and coords:
                out.append(_emit(cmd, coords, ox, oy))
            cmd = tok.upper()
            coords = []
            i += 1
            if tok.upper() == "Z":
                out.append("Z")
                coords = []
            continue
        coords.append(float(tok))
        i += 1
        n = arity.get(cmd, 2)
        if n and len(coords) % n == 0:
            out.append(_emit(cmd, coords, ox, oy))
            coords = []
    if coords:
        out.append(_emit(cmd, coords, ox, oy))
    return " ".join(x for x in out if x)


def _emit(cmd: str, vals: list[float], ox: float, oy: float) -> str:
    arity = {"M": 2, "L": 2, "Q": 4, "C": 6, "A": 7, "Z": 0}.get(cmd, 2)
    parts = []
    for i in range(0, len(vals), arity):
        chunk = vals[i:i + arity]
        if cmd == "A":
            # rx ry rot large sweep x y —— 只有最后两个是坐标
            parts.append(" ".join(
                [_n(v) for v in chunk[:-2]] + [_n(chunk[-2] + ox), _n(chunk[-1] + oy)])
            )
        else:
            pairs = []
            for j in range(0, len(chunk) - 1, 2):
                pairs.append(f"{_n(chunk[j] + ox)},{_n(chunk[j + 1] + oy)}")
            parts.append(" ".join(pairs))
    return f"{cmd} " + " ".join(parts)


# ---------------------------------------------------------------- 骨架流程
def _render_skeleton_flow(fig, styler, measure, lane_labels, warnings) -> dict:
    m = styler.margin
    W, _ = _canvas_size(fig, styler)
    x_left = float(m.get("left", 26))
    x_right = W - float(m.get("right", 26))
    doc = SvgDoc(W, 10, {"figure_id": fig.get("figure_id", ""),
                         "layout": "skeleton_flow"})
    y = _title_block(doc, fig, styler, measure, x_left, x_right, float(m.get("top", 34)))
    y = max(y, float(m.get("top", 34)))

    lane_w = 0.0
    for st in fig.get("stages") or []:
        lab = _lane_label(st, lane_labels)
        if lab:
            lane_w = max(lane_w, measure.width("sans_cjk", lab, styler.size("axis")))
    lane_w = lane_w + 18 if lane_w else 0
    node_x = x_left + lane_w

    records = []
    arrow_marker = None
    slot_h = 0.0
    for st in fig.get("stages") or []:
        nodes = st.get("nodes") or []
        slot_h = 0.0
        for nd in nodes:
            _, h, _ = _node_box(nd.get("label", ""), styler, measure)
            slot_h = max(slot_h, h)
        slot_h += float((styler.t.get("spacing") or {}).get("loose", 16))
    gap_v = float((styler.t.get("spacing") or {}).get("loose", 16))

    # 先算节点框，再做水平均分（节点数守恒：输入几个就画几个）
    flat = [(st, nd) for st in (fig.get("stages") or []) for nd in (st.get("nodes") or [])]
    n = max(1, len(flat))
    avail = x_right - node_x
    step = avail / n if n else avail
    boxes: dict[str, dict] = {}
    cx = node_x + step / 2
    for st, nd in flat:
        lab = nd.get("label", "")
        bw, bh, fs = _node_box(lab, styler, measure)
        boxes[nd.get("node_id")] = {"x": cx - bw / 2, "y": y, "w": bw, "h": bh, "fs": fs,
                                    "label": lab, "stage": st.get("stage_id"),
                                    "asset": nd.get("asset")}
        cx += step

    content_end = y
    for st, nd in flat:
        bx = boxes[nd.get("node_id")]
        st_id = st.get("stage_id")
        if st_id not in [r["stage"] for r in records]:
            lab = _lane_label(st, lane_labels)
            if lane_w and lab:
                doc.text(x_left, bx["y"] + bx["h"] / 2 + styler.size("axis") / 3, lab,
                         styler.font_ref("sans_cjk")["family"], styler.size("axis"),
                         fill=styler.color("ink_secondary"),
                         extra={"data-role": "stage_label"})
                records.append({"stage": st_id, "label": lab, "y": bx["y"]})
            else:
                records.append({"stage": st_id, "label": "", "y": bx["y"]})
        content_end = max(content_end, bx["y"] + bx["h"])

    # 连接线（先画线后画框，避免线压到框里）
    if arrow_marker is None:
        arrow_marker = doc.add_marker_arrow("m_arrow", styler.color("ink_secondary"),
                                            float((styler.t.get("arrow") or {}).get("head", 7.5)))
    for cn in fig.get("connectors") or []:
        a, b = boxes.get(cn.get("from")), boxes.get(cn.get("to"))
        if not a or not b:
            warnings.append({"figure": fig.get("figure_id"), "why": "connector_endpoint_missing",
                             "detail": f"{cn.get('from')} -> {cn.get('to')}"})
            continue
        x1 = a["x"] + a["w"]
        y1 = a["y"] + a["h"] / 2
        x2 = b["x"]
        y2 = b["y"] + b["h"] / 2
        if x2 < x1:
            x1, y1, x2, y2 = a["x"] + a["w"] / 2, a["y"] + a["h"], b["x"] + b["w"] / 2, b["y"]
        _draw_connector(doc, styler, (x1, y1), (x2, y2), arrow_marker)
        lab = cn.get("label") or ""
        if lab:
            mid = (x1 + x2) / 2
            ly = (y1 + y2) / 2 - 6 if abs(y1 - y2) > 2 else y1 - 7
            role = styler.font_role_for_text(lab)
            doc.text(mid, ly, lab, styler.font_ref(role)["family"], styler.size("axis"),
                     fill=styler.color("ink_secondary"), anchor="middle",
                     extra={"data-role": "connector_label"})

    # 节点（统一走 _draw_node_card，保证同一对象在所有图里同一画法）
    for st, nd in flat:
        _draw_node_card(doc, styler, boxes[nd.get("node_id")], nd)

    legend_base = content_end + (34 if fig.get("legend") else 0)
    doc.height = round(legend_base + float(m.get("bottom", 58)), 2)
    _draw_legend(doc, fig, styler, measure, x_left, legend_base)
    return _finish(doc, fig, records, boxes)


def _draw_node_card(doc: SvgDoc, styler: Styler, box: dict, node: dict) -> dict:
    """画一个节点卡（框 + 图标 + 标签）。所有 renderer 共用，保证同一对象同一画法。"""
    asset = styler.resolve_asset(node.get("asset"), box.get("label") or node.get("label") or "")
    shape = asset.get("shape") or "node_tinted"
    spec = styler.object_spec(shape)
    fill_role = spec.get("fill", "<semantic>_soft")
    stroke_role = spec.get("stroke_role", "<semantic>")
    fill = (styler.sem_color(asset["semantic"], soft=True)
            if str(fill_role).startswith("<semantic>") else styler.color(fill_role))
    stroke = (styler.sem_color(asset["semantic"])
              if str(stroke_role).startswith("<semantic>") else styler.color(stroke_role))
    doc.rect(box["x"], box["y"], box["w"], box["h"], fill=fill, stroke=stroke,
             sw=styler.width(spec.get("stroke_width", "node")),
             rx=float(styler.radii.get("node", 8)),
             extra={"data-role": "node", "data-node": node.get("node_id"),
                    "data-asset": asset.get("asset_id") or ""})
    icon_size = float((styler.mapping.get("defaults") or {}).get("icon_size", 22))
    label_h = styler.size("node_label") * 1.35
    icon_cy = box["y"] + max(14.0, (box["h"] - label_h) / 2)
    _draw_icon(doc, styler, asset.get("icon") or "sample",
               box["x"] + box["w"] / 2, icon_cy, icon_size, stroke, "node_icon")
    role = styler.font_role_for_text(box.get("label") or "")
    doc.text(box["x"] + box["w"] / 2, box["y"] + box["h"] - 12, box.get("label") or "",
             styler.font_ref(role)["family"], box.get("fs") or styler.size("node_label"),
             fill=styler.color(spec.get("label_color", "ink_primary")),
             anchor="middle",
             extra={"data-role": "node_label", "data-node": node.get("node_id")})
    return asset


def _draw_connector(doc: SvgDoc, styler: Styler, p1, p2, marker: str,
                    gap: float = 7.0) -> None:
    """连接线：末端留出 gap，让箭头不被目标节点框压住；共线画直线，折线画圆角肘。"""
    x1, y1 = p1
    x2, y2 = p2
    dx, dy = x2 - x1, y2 - y1
    ln = math.hypot(dx, dy)
    if ln > gap + 2:
        x2 -= dx / ln * gap
        y2 -= dy / ln * gap
    if abs(y1 - y2) < 0.5 or abs(x1 - x2) < 0.5:
        d = f"M{_n(x1)},{_n(y1)} L{_n(x2)},{_n(y2)}"
    else:
        mid = (x1 + x2) / 2
        d = rounded_path([(x1, y1), (mid, y1), (mid, y2), (x2, y2)],
                         float((styler.t.get("radii") or {}).get("flow", 10)))
    doc.path(d, stroke=styler.color("ink_secondary"), sw=styler.width("thin"),
             extra={"marker-end": marker, "data-role": "connector"})


def _render_presentation(fig, styler, measure, lane_labels, warnings) -> dict:
    m = styler.margin
    W, _ = _canvas_size(fig, styler)
    x_left = float(m.get("left", 26))
    x_right = W - float(m.get("right", 26))
    doc = SvgDoc(W, 10, {"figure_id": fig.get("figure_id", ""),
                         "layout": "presentation"})
    y = _title_block(doc, fig, styler, measure, x_left, x_right, float(m.get("top", 34)))
    gutter = float((styler.t.get("canvas") or {}).get("gutter", 26))
    flat = [(st, nd) for st in (fig.get("stages") or []) for nd in (st.get("nodes") or [])]
    n = max(1, len(flat))
    records, boxes = [], {}
    if not flat:
        doc.height = max(200.0, float((styler.t.get("canvas") or {}).get("min_height", 300)))
        _draw_legend(doc, fig, styler, measure, x_left, doc.height - 26)
        return _finish(doc, fig, records, boxes)

    stage_h = styler.size("panel_tag") + 20
    box_w = (x_right - x_left - gutter * (n - 1)) / n
    max_h = 0.0
    for st, nd in flat:
        lab = nd.get("label", "")
        bw, bh, fs = _node_box(lab, styler, measure, min_w=min(box_w, 120))
        bw = min(bw, box_w)
        max_h = max(max_h, bh)
        boxes[nd.get("node_id")] = {"x": 0, "y": y + stage_h, "w": bw, "h": bh,
                                    "fs": fs, "label": lab, "asset": nd.get("asset")}
    i = 0
    for st in fig.get("stages") or []:
        for nd in st.get("nodes") or []:
            bx = boxes[nd.get("node_id")]
            bx["x"] = x_left + i * (box_w + gutter) + (box_w - bx["w"]) / 2
            i += 1
        lab = _lane_label(st, lane_labels)
        if lab:
            doc.text(x_left, y + styler.size("panel_tag"), lab,
                     styler.font_ref("sans_cjk_bold")["family"],
                     styler.size("panel_tag"), fill=styler.color("ink_primary"),
                     weight="bold", extra={"data-role": "stage_label"})
            records.append({"stage": st.get("stage_id"), "label": lab, "y": y})

    arrow = doc.add_marker_arrow("m_arrow", styler.color("ink_secondary"),
                                 float((styler.t.get("arrow") or {}).get("head", 7.5)))
    for cn in fig.get("connectors") or []:
        a, b = boxes.get(cn.get("from")), boxes.get(cn.get("to"))
        if not a or not b:
            warnings.append({"figure": fig.get("figure_id"),
                             "why": "connector_endpoint_missing",
                             "detail": f"{cn.get('from')} -> {cn.get('to')}"})
            continue
        y1 = a["y"] + a["h"] / 2
        y2 = b["y"] + b["h"] / 2
        if abs(y1 - y2) < 2 and b["x"] > a["x"]:
            attach = ((a["x"] + a["w"], y1), (b["x"], y2))
        else:
            attach = ((a["x"] + a["w"] / 2, a["y"] + a["h"]),
                      (b["x"] + b["w"] / 2, b["y"]))
        _draw_connector(doc, styler, attach[0], attach[1], arrow)

    for nd_id, bx in boxes.items():
        nd = next(x for _s, x in flat if x.get("node_id") == nd_id)
        _draw_node_card(doc, styler, bx, nd)

    content_end = max(b["y"] + b["h"] for b in boxes.values())
    legend_base = content_end + (34 if fig.get("legend") else 0)
    doc.height = round(legend_base + float(m.get("bottom", 58)), 2)
    _draw_legend(doc, fig, styler, measure, x_left, legend_base)
    return _finish(doc, fig, records, boxes)


def _render_grouped_bars(fig, styler, measure, lane_labels, warnings) -> dict:
    m = styler.margin
    W, _ = _canvas_size(fig, styler)
    x_left = float(m.get("left", 26))
    x_right = W - float(m.get("right", 26))
    doc = SvgDoc(W, 10, {"figure_id": fig.get("figure_id", ""),
                         "layout": "grouped_bars"})
    y = _title_block(doc, fig, styler, measure, x_left, x_right, float(m.get("top", 34)))
    bars = fig.get("bars") or []
    records, boxes = [], {}
    if not bars:
        doc.height = max(200.0, float((styler.t.get("canvas") or {}).get("min_height", 300)))
        return _finish(doc, fig, records, boxes)

    # 若该图同时声明了 stage 节点，先把节点行画出来——不允许"因为选了柱状版式
    # 就把输入里声明的节点丢掉"，那是篡改科学内容。
    flat_nodes = [(st, nd) for st in (fig.get("stages") or [])
                  for nd in (st.get("nodes") or [])]
    node_band_h = 0.0
    if flat_nodes:
        gutter = float((styler.t.get("canvas") or {}).get("gutter", 26))
        n = len(flat_nodes)
        band_w = (x_right - x_left - gutter * (n - 1)) / n
        max_h = 0.0
        node_boxes = []
        for st, nd in flat_nodes:
            bw, bh, fs = _node_box(nd.get("label", ""), styler, measure,
                                   min_w=min(band_w, 120))
            max_h = max(max_h, min(bh, 96))
            node_boxes.append((nd, min(bw, band_w), fs))
        for i, (nd, bw, fs) in enumerate(node_boxes):
            bx = x_left + i * (band_w + gutter) + (band_w - bw) / 2
            box = {"x": bx, "y": y + 4, "w": bw, "h": max(max_h, 56.0), "fs": fs,
                   "label": nd.get("label", "")}
            _draw_node_card(doc, styler, box, nd)
            boxes[nd.get("node_id")] = box
        node_band_h = max(max_h, 56.0) + 24
        # 节点之间用统一箭头的连接线串起来
        arrow = doc.add_marker_arrow("m_arrow", styler.color("ink_secondary"),
                                     float((styler.t.get("arrow") or {}).get("head", 7.5)))
        prev = None
        for nd, _bw, _fs in node_boxes:
            cur = boxes[nd.get("node_id")]
            if prev is not None:
                _draw_connector(doc,
                                styler,
                                (prev["x"] + prev["w"], prev["y"] + prev["h"] / 2),
                                (cur["x"], cur["y"] + cur["h"] / 2), arrow)
            prev = cur

    y += node_band_h
    label_w = max(measure.width("sans_cjk", b.get("label", ""), styler.size("node_label"))
                  for b in bars) + 22
    value_w = 64.0
    bar_x = x_left + label_w
    bar_max = x_right - value_w - bar_x
    vmax = max(float(b.get("value") or 0) for b in bars) or 1.0
    row_h = 34.0
    for i, b in enumerate(bars):
        by = y + i * row_h
        val = float(b.get("value") or 0)
        w_bar = bar_max * (val / vmax)
        sem = b.get("semantic") or "accent"
        doc.rect(bar_x, by + 6, w_bar, row_h - 14, fill=styler.sem_color(sem),
                 opacity=0.85, rx=float(styler.radii.get("chip", 4)),
                 extra={"data-role": "bar", "data-node": b.get("node_id")})
        blabel = b.get("label", "")
        brole = styler.font_role_for_text(blabel)
        doc.text(bar_x - 10, by + row_h / 2 + styler.size("node_label") / 3,
                 blabel, styler.font_ref(brole)["family"],
                 styler.size("node_label"), fill=styler.color("ink_primary"),
                 anchor="end", extra={"data-role": "bar_label"})
        doc.text(bar_x + w_bar + 8, by + row_h / 2 + styler.size("axis") / 3,
                 _fmt_value(val), styler.font_ref("math_symbol")["family"],
                 styler.size("axis"), fill=styler.color("ink_secondary"),
                 extra={"data-role": "bar_value", "data-node": b.get("node_id")})
        boxes[b.get("node_id")] = {"x": bar_x, "y": by + 6, "w": max(w_bar, 1),
                                   "h": row_h - 14, "fs": styler.size("node_label"),
                                   "label": blabel, "asset": b.get("asset")}
        records.append({"stage": b.get("node_id"), "label": blabel, "y": by})
    axis_y = y + len(bars) * row_h + 6
    doc.line(bar_x, axis_y, bar_x + bar_max, axis_y, styler.color("ink_secondary"),
             styler.width("thin"), extra={"data-role": "axis"})
    legend_base = axis_y + (34 if fig.get("legend") else 0)
    doc.height = round(legend_base + float(m.get("bottom", 58)), 2)
    _draw_legend(doc, fig, styler, measure, x_left, legend_base)
    return _finish(doc, fig, records, boxes)


def _fmt_value(v: float) -> str:
    s = f"{v:.4g}"
    return s


def _draw_legend(doc: SvgDoc, fig: dict, styler: Styler, measure: Measurer,
                 x: float, y: float) -> None:
    """图例：色块按**对象自身的 object spec** 取色，与节点卡同源，不会两套颜色。"""
    legend = fig.get("legend") or []
    if not legend:
        return
    cx = x
    size = styler.size("legend")
    for item in legend:
        label = item.get("text") or item.get("label") or ""
        key = item.get("asset") or item.get("icon") or ""
        resolved = styler.resolve_asset(item.get("asset"), label)
        semantic = item.get("semantic") or resolved.get("semantic") or "accent"
        shape = resolved.get("shape") or "node_tinted"
        spec = styler.object_spec(shape)
        fill_role = spec.get("fill", "<semantic>_soft")
        stroke_role = spec.get("stroke_role", "<semantic>")
        fill = (styler.sem_color(semantic, soft=True)
                if str(fill_role).startswith("<semantic>") else styler.color(fill_role))
        stroke = (styler.sem_color(semantic)
                  if str(stroke_role).startswith("<semantic>") else styler.color(stroke_role))
        box = size * 0.9
        doc.rect(cx, y - box, box, box, fill=fill, stroke=stroke,
                 sw=styler.width("hair"), rx=2,
                 extra={"data-role": "legend_swatch", "data-legend-key": key})
        role = styler.font_role_for_text(label)
        doc.text(cx + box + 6, y, label, styler.font_ref(role)["family"], size,
                 fill=styler.color("ink_secondary"), extra={"data-role": "legend_label"})
        cx += box + 6 + measure.width("sans_cjk", label, size) + 22


def _lane_label(stage: dict, lane_labels: dict) -> str:
    """阶段名：只认输入给的，不给就留空——绝不把内部 id（s1/s2）当标签画出来。"""
    sid = stage.get("stage_id") or ""
    return (lane_labels.get(sid)
            or stage.get("label")
            or stage.get("name")
            or stage.get("title")
            or "")


def _finish(doc: SvgDoc, fig: dict, records: list, boxes: dict) -> dict:
    svg = doc.to_string(title=fig.get("title") or fig.get("figure_id") or "figure")
    return {
        "svg_text": svg,
        "elements": extract_elements(svg),
        "records": records,
        "boxes": boxes,
        "width": doc.width,
        "height": doc.height,
    }
