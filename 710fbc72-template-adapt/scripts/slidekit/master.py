"""母版 / 版式 构建与检查。

两种用法：
  A. build_master_deck()   —— 从零构建一个**真实的** pptx 母版：
      16:9 画布、theme 的 major/minor 字体与 clrScheme 被改写、
      9 个命名 layout 按 deck_spec 的占位符几何布置到位。
  B. index_template(prs)   —— 读取**外部给定**的模板 pptx，把 layout / 占位符 /
      theme 抽成可查询的索引，供"角色 → layout → 槽位"的映射与降级使用。

为什么不用 .potx：
    提交包只收文本（SKILL_CONTRACT §3），二进制模板不能进仓库；
    所以模板 = deck_spec.py 的文本规格 + 本模块的生成代码，运行时现场生成。
    生成出来的 pptx 是**真的母版**：有 slideMaster part、每个 layout 有指向 master 的
    关系、slide 有指向 layout 的关系，PowerPoint / LibreOffice 打开时继承链完整。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.util import Emu, Pt

#: 命名空间
NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
_A = "{%s}" % NS["a"]
_P = "{%s}" % NS["p"]

EMU_PER_PT = 12700


def pt2emu(pt: float) -> int:
    return int(round(float(pt) * EMU_PER_PT))


# =====================================================================
# A. 从零构建模板
# =====================================================================

#: 目标 layout → 复用 python-pptx 默认模板里的哪个 layout 做"骨架"
#: 必须**两两不同**：同一 layout 对象被改两次名会互相覆盖（这是上一版踩到的坑）。
_LAYOUT_BASE = {
    "Cover": "Title Slide",
    "Section": "Section Header",
    "Claim": "Title and Content",
    "ClaimFigure": "Picture with Caption",
    "TwoColumn": "Two Content",
    "FullFigure": "Title Only",
    "Takeaway": "Content with Caption",
    "Table": "Comparison",
    "Blank": "Blank",
}

#: 从基础 layout 上保留、不重建的"全局"占位符类型（页脚带，母版继承）
_GLOBAL_PH_TYPES = {"DATE", "FOOTER", "SLIDE_NUMBER"}

#: 内容型占位符类型 → 具体 <p:ph type="..."> 属性值
#: 注意：TABLE 必须写成 tbl，否则 python-pptx 不会给出 TablePlaceholder，
#: 也就无法用 insert_table 真正写进占位符。
_PH_TYPE_ATTR = {
    "CENTER_TITLE": "ctrTitle", "TITLE": "title", "SUBTITLE": "subTitle",
    "BODY": "body", "OBJECT": "obj", "PICTURE": "pic",
    "TABLE": "tbl", "CHART": "chart",
}

#: 母版全局占位符的 idx：与现代模板一致用 10/11/12，避开标题 0 / 正文 1
_MASTER_GLOBAL_IDX = {"DATE": 10, "FOOTER": 11, "SLIDE_NUMBER": 12}


def _set_xfrm(sp, box: dict) -> None:
    """给 layout 里的 <p:sp> 写入显式 xfrm（否则会继承母版默认位置）。"""
    spPr = sp.find(_P + "spPr")
    if spPr is None:
        spPr = etree.SubElement(sp, _P + "spPr")
    for old in spPr.findall(_A + "xfrm"):
        spPr.remove(old)
    xfrm = etree.SubElement(spPr, _A + "xfrm")
    off = etree.SubElement(xfrm, _A + "off")
    off.set("x", str(pt2emu(box["x"])))
    off.set("y", str(pt2emu(box["y"])))
    ext = etree.SubElement(xfrm, _A + "ext")
    ext.set("cx", str(pt2emu(box["w"])))
    ext.set("cy", str(pt2emu(box["h"])))


def _set_ph(sp, ph_type, idx: int) -> None:
    nvPr = sp.find(f"{_P}nvSpPr/{_P}nvPr")
    if nvPr is None:
        return
    ph = nvPr.find(_P + "ph")
    if ph is None:
        ph = etree.SubElement(nvPr, _P + "ph")
    for attr in list(ph.attrib):
        del ph.attrib[attr]
    ph.set("idx", str(idx))
    name = getattr(ph_type, "name", str(ph_type))
    type_attr = _PH_TYPE_ATTR.get(name)
    if type_attr:
        ph.set("type", type_attr)


def _strip_content_placeholders(layout) -> dict:
    """移除 layout 上所有内容型占位符，保留页脚带；返回可复用的样板 sp。"""
    spTree = layout.element.find(f"{_P}cSld/{_P}spTree")
    donors = {"title": None, "body": None}
    for sp in list(spTree.findall(_P + "sp")):
        ph = sp.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph")
        if ph is None:
            continue
        t = (ph.get("type") or "body").lower()
        if t in ("dt", "ftr", "sldnum"):
            continue  # 全局页脚带保留
        if t in ("title", "ctrtitle") and donors["title"] is None:
            donors["title"] = copy.deepcopy(sp)
        if donors["body"] is None:
            donors["body"] = copy.deepcopy(sp)
        spTree.remove(sp)
    return donors


def _make_placeholder_sp(donor, ph_type_name: str, idx: int, box: dict, shape_id: int):
    """按样板 sp 造一个新的占位符 sp，改 type/idx/几何并清空文字。"""
    sp = copy.deepcopy(donor)
    nvPr = sp.find(f"{_P}nvSpPr/{_P}nvPr")
    if nvPr is None:
        return None
    for child in list(nvPr):
        if child.tag not in (_P + "cNvPr", _P + "cNvSpPr", _P + "nvPr"):
            nvPr.remove(child)
    ph = nvPr.find(_P + "ph")
    if ph is None:
        ph = etree.SubElement(nvPr, _P + "ph")
    for attr in list(ph.attrib):
        del ph.attrib[attr]
    ph.set("idx", str(idx))
    type_attr = _PH_TYPE_ATTR.get(ph_type_name, "body")
    ph.set("type", type_attr)

    cNvPr = nvPr.find(_P + "cNvPr")
    if cNvPr is not None:
        cNvPr.set("id", str(shape_id))
        cNvPr.set("name", f"{ph_type_name} {shape_id} {idx}")

    # 图片占位符需要 <a:prstGeom> 之外的东西吗？不需要；普通 sp + ph type="pic" 即可
    spPr = sp.find(_P + "spPr")
    if spPr is None:
        spPr = etree.SubElement(sp, _P + "spPr")
    for child in list(spPr):
        spPr.remove(child)
    xfrm = etree.SubElement(spPr, _A + "xfrm")
    off = etree.SubElement(xfrm, _A + "off")
    off.set("x", str(pt2emu(box["x"])))
    off.set("y", str(pt2emu(box["y"])))
    ext = etree.SubElement(xfrm, _A + "ext")
    ext.set("cx", str(pt2emu(box["w"])))
    ext.set("cy", str(pt2emu(box["h"])))
    geom = etree.SubElement(spPr, _A + "prstGeom")
    geom.set("prst", "rect")
    etree.SubElement(geom, _A + "avLst")

    txBody = sp.find(_P + "txBody")
    if txBody is not None:
        for child in list(txBody):
            if child.tag != _A + "bodyPr" and child.tag != _A + "lstStyle":
                txBody.remove(child)
        etree.SubElement(txBody, _A + "p")
    return sp


def _max_shape_id(spTree) -> int:
    m = 1
    for e in spTree.iter():
        v = e.get("id")
        if v and v.isdigit():
            m = max(m, int(v))
    return m


def _next_shape_id(spTree) -> int:
    return _max_shape_id(spTree) + 1



def _apply_theme(prs, spec) -> dict:
    """真实改写 theme：major/minor 的 latin/ea 字体 + clrScheme。

    改的是 ppt/theme/theme1.xml，因此所有继承主题色的形状都会跟着变——
    这才是"主题色被继承"，而不是逐形状硬编码 RGB。
    """
    master = prs.slide_masters[0]
    theme_part = None
    for rel in master.part.rels.values():
        if rel.reltype.endswith("/theme"):
            theme_part = rel.target_part
            break
    if theme_part is None:
        return {"applied": False, "reason": "母版未找到 theme part"}

    root = etree.fromstring(theme_part.blob)
    fp = spec.FONT_PAIR
    sc = spec.THEME_COLOR_SCHEME

    changed = {"fonts": [], "colors": []}
    for tag, latin_key, cjk_key in (("majorFont", "latin_major", "cjk_major"),
                                    ("minorFont", "latin_minor", "cjk_minor")):
        el = root.find(f".//{_A}{tag}")
        if el is None:
            continue
        latin = el.find(_A + "latin")
        if latin is not None:
            latin.set("typeface", fp[latin_key])
            changed["fonts"].append(f"{tag}.latin={fp[latin_key]}")
        ea = el.find(_A + "ea")
        if ea is not None:
            ea.set("typeface", fp[cjk_key])
            changed["fonts"].append(f"{tag}.ea={fp[cjk_key]}")
        # 简体中文脚本槽位也指到同一字体，避免不同机器回退到宋体
        for f in el.findall(_A + "font"):
            if f.get("script") == "Hans":
                f.set("typeface", fp[cjk_key])
                changed["fonts"].append(f"{tag}.Hans={fp[cjk_key]}")

    cs = root.find(f".//{_A}clrScheme")
    if cs is not None:
        cs.set("name", "Academic-Textbook")
        for slot, hexv in sc.items():
            el = cs.find(f"{_A}{slot}")
            if el is None:
                continue
            for child in list(el):
                el.remove(child)
            srgb = etree.SubElement(el, _A + "srgbClr")
            srgb.set("val", hexv)
            changed["colors"].append(f"{slot}=#{hexv}")

    theme_part._blob = etree.tostring(root, xml_declaration=True,
                                      encoding="UTF-8", standalone=True)
    return {"applied": True, "changed": changed, "part": str(theme_part.partname)}


def _drop_unused_layouts(prs, keep_names: set[str]) -> list[str]:
    """删除骨架模板里用不到、几何仍是 4:3 的 layout，避免整册版式不一致。

    只删"没有被任何 slide 使用"且不在 keep_names 里的 layout。
    """
    dropped = []
    for master in prs.slide_masters:
        lst = master.element.find(_P + "sldLayoutIdLst")
        if lst is None:
            continue
        for sldLayoutId in list(lst):
            rid = sldLayoutId.get("{%s}id" % NS["r"])
            if not rid:
                continue
            try:
                part = master.part.rels[rid].target_part
            except Exception:
                continue
            name = getattr(part, "name", None)
            if name in keep_names:
                continue
            # 有 slide 在用就不删
            in_use = False
            for slide in prs.slides:
                try:
                    if slide.slide_layout is part:
                        in_use = True
                        break
                except Exception:
                    continue
            if in_use:
                continue
            lst.remove(sldLayoutId)
            try:
                master.part.drop_rel(rid)
            except Exception:
                pass
            dropped.append(name or rid)
    return dropped


def build_master_deck(spec=None):
    """构建一个带真实母版/版式/theme 的 pptx Presentation（尚未加任何内容页）。

    做法：
      1. 取 python-pptx 自带的 Office 模板作为母版骨架（它自带 1 master + 11 layout
         + notesMaster，比手搓 OOXML 稳）；
      2. 给每个目标 layout 指定**互不相同**的骨架 layout 并改名；
      3. 清掉骨架上的内容型占位符（只保留 date/footer/sldNum 的页脚带），
         再按 deck_spec 的几何与类型**逐个重建**占位符 —— 这样 layout 的占位符
         idx / 类型 / 位置完全由规格决定，不会因为骨架差异而漂移；
      4. 母版上把 date/footer/sldNum 的 idx 改成 10/11/12（现代模板惯例），
         与各 layout 的页脚带 idx 对齐；
      5. 改写 theme 的 major/minor 字体与 clrScheme。
    """
    if spec is None:
        import deck_spec as spec  # type: ignore

    prs = Presentation()  # 默认模板提供 1 master + 11 layouts + notesMaster
    prs.slide_width = pt2emu(spec.CANVAS["width_pt"])
    prs.slide_height = pt2emu(spec.CANVAS["height_pt"])

    master = prs.slide_masters[0]
    base_by_name = {l.name: l for l in master.slide_layouts}
    spec_by_name = {ls["name"]: ls for ls in spec.LAYOUT_SPECS}

    made: dict[str, object] = {}
    layout_report: dict[str, list] = {}
    for target_name, base_name in _LAYOUT_BASE.items():
        base = base_by_name.get(base_name)
        if base is None:
            continue
        base.name = target_name
        made[target_name] = base

    # 重建每个目标 layout 的内容型占位符
    for name, layout in made.items():
        ls = spec_by_name.get(name)
        if ls is None:
            layout_report[name] = [{"info": "spec 未定义该 layout，保留骨架原样"}]
            continue
        spTree = layout.element.find(f"{_P}cSld/{_P}spTree")
        donors = _strip_content_placeholders(layout)
        donor = donors["title"]
        if donor is None:
            donor = donors["body"]
        if donor is None:
            # 空 layout（如 Blank）没有样板 → 借母版标题占位符做样板
            if master.placeholders:
                donor = copy.deepcopy(master.placeholders[0]._element)
            else:
                layout_report[name] = [{"error": "无可复用占位符样板"}]
                continue
        if not ls.get("placeholders"):
            layout_report[name] = []   # 如 Blank：本就不该有内容占位符
            continue
        rows = []
        for wp in ls.get("placeholders", []):
            sid = _next_shape_id(spTree)
            sp = _make_placeholder_sp(donor, wp["type"], wp["idx"], wp["box"], sid)
            if sp is None:
                continue
            spTree.append(sp)
            rows.append({"idx": wp["idx"], "type": wp["type"], "role": wp["role"],
                         "box": wp["box"], "rebuilt": True})
        layout_report[name] = rows

    # 母版全局占位符：统一 idx 10/11/12 + 统一几何
    gbox = {g["role"]: g["box"] for g in spec.GLOBAL_PLACEHOLDERS}
    for ph in master.placeholders:
        tname = getattr(ph.placeholder_format.type, "name", "")
        if tname not in _MASTER_GLOBAL_IDX:
            continue
        ph._element.find(f"{_P}nvSpPr/{_P}nvPr/{_P}ph").set(
            "idx", str(_MASTER_GLOBAL_IDX[tname]))
        role = {"DATE": "date", "FOOTER": "footer", "SLIDE_NUMBER": "page_number"}[tname]
        if role in gbox:
            _set_xfrm(ph._element, gbox[role])

    theme_report = _apply_theme(prs, spec)

    # 删掉骨架里没用到的 4:3 layout，保证整册版式一致
    dropped = _drop_unused_layouts(prs, set(made.keys()))

    prs._slidekit_meta = {  # type: ignore[attr-defined]
        "canvas_pt": [spec.CANVAS["width_pt"], spec.CANVAS["height_pt"]],
        "layout_bases": dict(_LAYOUT_BASE),
        "layouts": layout_report,
        "dropped_layouts": dropped,
        "theme": theme_report,
    }
    return prs


# =====================================================================
# B. 读取外部模板
# =====================================================================

@dataclass
class PlaceholderInfo:
    idx: int
    type: str
    role: str
    box: dict
    name: str


@dataclass
class LayoutInfo:
    index: int
    name: str
    used_by_slides: int
    placeholders: list = field(default_factory=list)

    def roles(self) -> dict:
        return {p.role: p for p in self.placeholders}

    def to_dict(self) -> dict:
        return {
            "index": self.index, "name": self.name,
            "used_by_slides": self.used_by_slides,
            "placeholders": [
                {"idx": p.idx, "type": p.type, "role": p.role, "box": p.box}
                for p in self.placeholders
            ],
        }


#: 占位符类型 → 语义角色
_TYPE_TO_ROLE = {
    "CENTER_TITLE": "title", "TITLE": "title",
    "SUBTITLE": "subtitle",
    "BODY": "body", "OBJECT": "body", "TABLE": "table",
    "PICTURE": "figure", "CHART": "figure",
    "SLIDE_NUMBER": "page_number", "FOOTER": "footer", "DATE": "date",
}


def _box_of(ph) -> dict:
    """拿到占位符的几何（pt）。layout 上可能没有显式 xfrm，此时回退母版同一 idx。"""
    def conv(v):
        return round((v or 0) / EMU_PER_PT, 1)
    return {"x": conv(ph.left), "y": conv(ph.top), "w": conv(ph.width), "h": conv(ph.height)}


def index_template(prs) -> dict:
    """把模板 pptx 的 master/layout/placeholder/theme 抽成可查询索引。"""
    report = {
        "slide_size_pt": [round(prs.slide_width / EMU_PER_PT, 1),
                          round(prs.slide_height / EMU_PER_PT, 1)],
        "masters": [],
        "layouts": [],
        "theme": {},
        "slide_count": len(prs.slides),
    }
    for mi, master in enumerate(prs.slide_masters):
        mrec = {"index": mi, "layouts": [], "placeholders": []}
        for ph in master.placeholders:
            tname = getattr(ph.placeholder_format.type, "name", "UNKNOWN")
            mrec["placeholders"].append(
                {"idx": ph.placeholder_format.idx, "type": tname,
                 "role": _TYPE_TO_ROLE.get(tname, "other"), "box": _box_of(ph)})
        # theme
        for rel in master.part.rels.values():
            if rel.reltype.endswith("/theme"):
                blob = rel.target_part.blob.decode("utf-8", "ignore")
                m = re.search(r'<a:majorFont><a:latin typeface="([^"]*)"', blob)
                n = re.search(r'<a:minorFont><a:latin typeface="([^"]*)"', blob)
                ea = re.search(r'<a:minorFont>.*?<a:ea typeface="([^"]*)"', blob, re.S)
                report["theme"] = {
                    "part": str(rel.target_part.partname),
                    "major_latin": m.group(1) if m else None,
                    "minor_latin": n.group(1) if n else None,
                    "minor_ea": ea.group(1) if ea else None,
                }
                break
        report["masters"].append(mrec)

    # layout 被多少张 slide 使用（真实统计，用于"继承关系可查"）
    usage: dict[str, int] = {}
    for slide in prs.slides:
        try:
            usage[slide.slide_layout.name] = usage.get(slide.slide_layout.name, 0) + 1
        except Exception:
            pass

    for master in prs.slide_masters:
        for li, layout in enumerate(master.slide_layouts):
            linfo = LayoutInfo(index=li, name=layout.name,
                               used_by_slides=usage.get(layout.name, 0))
            for ph in layout.placeholders:
                tname = getattr(ph.placeholder_format.type, "name", "UNKNOWN")
                linfo.placeholders.append(PlaceholderInfo(
                    idx=ph.placeholder_format.idx, type=tname,
                    role=_TYPE_TO_ROLE.get(tname, "other"),
                    box=_box_of(ph), name=ph.name))
            report["layouts"].append(linfo.to_dict())
    return report


# =====================================================================
# C. 角色 → layout → 槽位 的匹配与降级
# =====================================================================

@dataclass
class SlotPlan:
    """一页的落位计划：用哪个 layout、各槽位用哪个 idx、缺什么。"""

    role: str
    layout_name: str
    layout_index: int | None
    slots: dict = field(default_factory=dict)      # role -> idx
    missing: list = field(default_factory=list)    # ["figure"] 等
    fallback_used: bool = False
    resolved: bool = True
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "role": self.role, "layout": self.layout_name,
            "layout_index": self.layout_index,
            "slots": {k: v for k, v in self.slots.items()},
            "missing_slots": self.missing,
            "fallback_used": self.fallback_used,
            "resolved": self.resolved,
            "note": self.note,
        }


#: 内容角色需要哪些槽位
ROLE_SLOTS = {
    "cover": ["title", "subtitle"],
    "outline": ["title", "body"],
    "problem": ["title", "body"],
    "method": ["title", "body"],
    "method_fig": ["title", "body", "figure"],
    "result_fig": ["title", "figure", "footnote"],
    "result_table": ["title", "table", "footnote"],
    "claim": ["title", "body"],
    "discussion": ["title", "body"],
    "limitation": ["title", "body"],
    "takeaway": ["title", "body"],
    "section": ["title", "body"],
}

#: layout 名/几何特征 → 更可能承载什么角色（用于外部模板的启发式匹配）
_CAPACITY_RANK = ["Cover", "Section", "FullFigure", "ClaimFigure", "TwoColumn",
                  "Table", "Takeaway", "Claim", "Blank"]


def _score_layout_for_role(layout: dict, role: str, need: list[str]) -> int:
    have = {p["role"] for p in layout["placeholders"]}
    score = 0
    for n in need:
        if n == "figure":
            if "figure" in have:
                score += 6
        elif n in have:
            score += 5
    # 有图需求但 layout 无图槽 → 明显扣分
    if "figure" in need and "figure" not in have:
        score -= 4
    # 名称里带线索再加分
    nm = layout["name"].lower()
    hints = {
        "cover": ["cover", "title slide", "封面"],
        "section": ["section", "过渡"],
        "result_fig": ["figure", "picture", "image", "图"],
        "method_fig": ["figure", "picture", "image"],
        "result_table": ["table", "表"],
    }.get(role, [])
    if any(h in nm for h in hints):
        score += 4
    # 内容型页不要用只有标题的 layout（除非只需要标题）
    body_count = sum(1 for p in layout["placeholders"]
                     if p["role"] in ("body", "table", "figure"))
    if role not in ("cover", "section") and body_count == 0:
        score -= 3
    return score


def plan_layout(role: str, layout_index: dict, preferred: list[str]) -> SlotPlan:
    """为内容角色挑 layout 与槽位；找不到图槽时给出明确降级方案。"""
    need = ROLE_SLOTS.get(role, ["title", "body"])
    layouts = layout_index["layouts"]
    by_name = {l["name"]: l for l in layouts}

    # 1) 优先按名字命中 preferred 顺序
    for want in preferred:
        cand = by_name.get(want)
        if cand is not None:
            slots = {}
            missing = []
            for n in need:
                hit = next((p for p in cand["placeholders"] if p["role"] == n), None)
                if hit:
                    slots[n] = hit["idx"]
                elif n == "footnote":
                    hit = next((p for p in cand["placeholders"] if p["role"] == "body"), None)
                    if hit:
                        slots[n] = hit["idx"]
                    else:
                        missing.append(n)
                else:
                    missing.append(n)
            if "body" in need and "body" not in slots:
                # 允许用 title 以外的任意文本占位符顶替（并记录）
                hit = next((p for p in cand["placeholders"]
                            if p["role"] in ("body", "table", "figure")), None)
                if hit:
                    slots["body"] = hit["idx"]
                else:
                    missing.append("body")
            return SlotPlan(role=role, layout_name=cand["name"],
                            layout_index=cand["index"], slots=slots, missing=missing,
                            note="按模板首选布局名命中")

    # 2) 按几何/类型评分挑最优
    scored = sorted((( _score_layout_for_role(l, role, need), l) for l in layouts),
                    key=lambda t: -t[0])
    if scored and scored[0][0] > 0:
        cand = scored[0][1]
        slots, missing = {}, []
        for n in need:
            hit = next((p for p in cand["placeholders"] if p["role"] == n), None)
            if hit:
                slots[n] = hit["idx"]
            elif n == "footnote":
                hit = next((p for p in cand["placeholders"] if p["role"] == "body"), None)
                if hit:
                    slots[n] = hit["idx"]
                else:
                    missing.append(n)
            else:
                missing.append(n)
        if "body" in need and "body" not in slots:
            hit = next((p for p in cand["placeholders"]
                        if p["role"] in ("body", "table", "figure")), None)
            if hit:
                slots["body"] = hit["idx"]
        return SlotPlan(role=role, layout_name=cand["name"], layout_index=cand["index"],
                        slots=slots, missing=missing, fallback_used=True,
                        note="模板无同名布局，按占位符类型评分匹配（降级）")

    # 3) 完全找不到 → 用 Blank/第一个布局 + 显式文本框替代
    fallback = by_name.get("Blank") or (layouts[0] if layouts else None)
    if fallback is None:
        return SlotPlan(role=role, layout_name="(none)", layout_index=None,
                        resolved=False, note="模板里没有任何版式")
    return SlotPlan(role=role, layout_name=fallback["name"],
                    layout_index=fallback["index"], slots={}, missing=need,
                    fallback_used=True,
                    note="无可用布局：改用 Blank 版式 + 按版心坐标的显式文本框（替代方案）")



def read_theme_fonts(pptx_path) -> dict:
    """读回主题里实际写入的字体名（latin / ea），用于校验继承是否真的生效。"""
    import re as _re
    import zipfile

    out = {"latin": None, "ea": None, "font_scheme": None}
    try:
        with zipfile.ZipFile(str(pptx_path)) as z:
            names = [n for n in z.namelist()
                     if n.startswith("ppt/theme/theme") and n.endswith(".xml")]
            if not names:
                return out
            xml = z.read(sorted(names)[0]).decode("utf-8", "replace")
    except Exception:
        return out
    m = _re.search(r"<a:majorFont>.*?</a:majorFont>", xml, _re.S)
    if m:
        blk = m.group(0)
        lm = _re.search(r'<a:latin typeface="([^"]*)"', blk)
        em = _re.search(r'<a:ea typeface="([^"]*)"', blk)
        out["font_scheme"] = "major"
        if lm:
            out["latin"] = lm.group(1)
        if em:
            out["ea"] = em.group(1)
    return out


def compare_to_spec(pptx_path, spec=None) -> dict:
    """把一份 deck 的结构与 spec 对比：版式名、主题字体、页面尺寸。"""
    if spec is None:
        import deck_spec as spec  # type: ignore
    from pptx import Presentation as _P
    info = index_template(_P(str(pptx_path)))
    names = [l["name"] for l in info["layouts"]]
    want = [ls["name"] for ls in spec.LAYOUT_SPECS]
    fonts = read_theme_fonts(pptx_path)
    want_latin = (spec.FONT_PAIR.get("latin_major")
                  or spec.FONT_PAIR.get("latin_minor") or "")
    got_ea = (fonts.get("ea") or "")
    want_ea = (spec.FONT_PAIR.get("cjk_major")
               or spec.FONT_PAIR.get("cjk_minor") or "")
    return {
        "layout_names": names,
        "expected_layout_names": want,
        "layout_names_match": names == want,
        "layouts_missing": [n for n in want if n not in names],
        "layouts_extra": [n for n in names if n not in want],
        "theme_fonts": fonts,
        "expected_latin": want_latin,
        "expected_ea": want_ea,
        "theme_fonts_match": (
            (not want_latin or fonts.get("latin") == want_latin)
            and (not want_ea or got_ea == want_ea)),
        "slide_size_pt": info["slide_size_pt"],
        "expected_slide_size_pt": [spec.CANVAS["width_pt"], spec.CANVAS["height_pt"]],
        "slide_size_match": [
            round(info["slide_size_pt"][0], 1),
            round(info["slide_size_pt"][1], 1)] == [
            round(spec.CANVAS["width_pt"], 1),
            round(spec.CANVAS["height_pt"], 1)],
    }


def verify_inheritance(pptx_path: str | Path) -> dict:
    """检查每张 slide 是否真的挂在某个 layout 上（版式继承关系可查）。

    返回：{"slides":[{"slide":n,"layout":name,"layout_index":i,
                      "layout_has_master":bool,"placeholder_chain_ok":bool,
                      "placeholders":[{"idx","type","layout_idx","inherited"}]}]}
    """
    prs = Presentation(str(pptx_path))
    out = {"slide_count": len(prs.slides), "slides": [], "all_inherited": True}
    for i, slide in enumerate(prs.slides, start=1):
        layout = slide.slide_layout
        try:
            lidx = list(layout.slide_master.slide_layouts).index(layout)
        except Exception:
            lidx = -1
        layout_idx_set = {ph.placeholder_format.idx: getattr(ph.placeholder_format.type, "name", "")
                          for ph in layout.placeholders}
        try:
            master_ok = layout.slide_master is not None
        except Exception:
            master_ok = False
        phs = []
        for ph in slide.placeholders:
            idx = ph.placeholder_format.idx
            phs.append({
                "idx": idx,
                "type": getattr(ph.placeholder_format.type, "name", ""),
                "in_layout": idx in layout_idx_set,
                "inherited": idx in layout_idx_set,
            })
        ok = master_ok and (len(phs) == 0 or all(p["inherited"] for p in phs))
        if not ok:
            out["all_inherited"] = False
        out["slides"].append({
            "slide": i, "layout": layout.name, "layout_index": lidx,
            "layout_has_master": master_ok,
            "placeholder_chain_ok": ok,
            "placeholders": phs,
        })
    return out
