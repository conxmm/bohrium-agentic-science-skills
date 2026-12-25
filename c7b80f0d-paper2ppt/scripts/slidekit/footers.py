"""页码 / 页脚：写进母版占位符，并用 OOXML 字段让页码在 PowerPoint 里自动更新。

为什么用 <a:fld type="slidenum"> 而不是写死数字：
    写死数字在用户增删页之后会全册错位，正是题目点名的"批量一致性"问题。
    字段形式让每页显示自身页码，并在没有渲染器时也能被读回核对（有 t 文本兜底）。
"""

from __future__ import annotations

from lxml import etree
from pptx.dml.color import RGBColor
from pptx.util import Pt

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"

FIELD_RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _clear_tf(tf):
    txBody = tf._txBody
    for p in txBody.findall(_A + "p"):
        txBody.remove(p)
    return etree.SubElement(txBody, _A + "p")


def set_slide_number(placeholder, page: int, total: int | None = None, spec=None) -> None:
    """把页码作为 slidenum 字段写入 SLIDE_NUMBER 占位符。"""
    tf = placeholder.text_frame
    p = _clear_tf(tf)
    pPr = etree.SubElement(p, _A + "pPr")
    pPr.set("algn", "r")

    rPr_attrs = {"lang": "en-US", "sz": "1100", "b": "0"}
    fld = etree.SubElement(p, _A + "fld")
    fld.set("id", "{B4F1E1A2-5C3D-4E8F-9A21-7D6C1E0B2A11}")
    fld.set("type", "slidenum")
    rPr = etree.SubElement(fld, _A + "rPr")
    for k, v in rPr_attrs.items():
        rPr.set(k, v)
    if spec is not None:
        sf = etree.SubElement(rPr, _A + "solidFill")
        clr = etree.SubElement(sf, _A + "srgbClr")
        clr.set("val", spec.PALETTE["muted"].lstrip("#").upper())
    t = etree.SubElement(fld, _A + "t")
    t.text = str(page)
    # 字段后的段落收尾属性，避免 PowerPoint 认为段落不完整
    etree.SubElement(p, _A + "endParaRPr").set("lang", "en-US")


def set_footer_text(placeholder, text: str, size_pt: float = 11.0,
                    hex_color: str = "6E7A8A") -> None:
    tf = placeholder.text_frame
    tf.word_wrap = True
    para = tf.paragraphs[0]
    for r in list(para.runs):
        r._r.getparent().remove(r._r)
    run = para.add_run()
    run.text = text
    run.font.size = Pt(size_pt)
    run.font.color.rgb = RGBColor.from_string(hex_color.lstrip("#").upper())


def audit_footers(pptx_path, spec=None) -> dict:
    """批量一致性检查：每页是否都有页码/页脚占位符，且几何一致。"""
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    emu_pt = 12700
    rows = []
    consistent = True
    ref = None
    for i, slide in enumerate(prs.slides, start=1):
        rec = {"slide": i, "footer": None, "page_number": None, "has_page_field": False}
        for ph in slide.placeholders:
            tname = getattr(ph.placeholder_format.type, "name", "")
            box = [round((ph.left or 0) / emu_pt, 1), round((ph.top or 0) / emu_pt, 1),
                   round((ph.width or 0) / emu_pt, 1), round((ph.height or 0) / emu_pt, 1)]
            if tname == "FOOTER":
                rec["footer"] = {"box": box, "text": ph.text_frame.text[:60]}
            elif tname == "SLIDE_NUMBER":
                rec["page_number"] = {"box": box, "text": ph.text_frame.text[:12]}
                rec["has_page_field"] = any(
                    e.get("type") == "slidenum" for e in ph._element.iter(_A + "fld"))
        rows.append(rec)
        if ref is None and rec["page_number"]:
            ref = rec["page_number"]["box"]
        elif rec["page_number"] and ref and rec["page_number"]["box"] != ref:
            consistent = False
    return {
        "slides": rows,
        "page_number_box_consistent": consistent,
        "reference_box": ref,
        "all_have_page_number": all(r["page_number"] is not None for r in rows),
        "all_have_footer": all(r["footer"] is not None for r in rows),
        "all_page_fields": all(r["has_page_field"] for r in rows),
    }
