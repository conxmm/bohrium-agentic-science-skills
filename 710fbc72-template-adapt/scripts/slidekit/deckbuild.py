"""按内容计划把页面填进**真实占位符**，并做字号阶梯 / 溢出 / 页脚一致性处理。

关键点（决定 710fbc72 与 c7b80f0d 的"模板是否被真实套用"）：
  * 文本一律写入 `slide.placeholders[idx]`，不新建浮动文本框；
    这样 slide 的 sp 里带 <p:ph idx=...>，版式继承链在 XML 里可查。
  * 字号不在 layout 里硬改，而是在**具体 run 上**按阶梯取值，并把每次取值记进
    `font_decisions`，供 result.json 的 rules_applied 与自查表使用。
  * 图/表优先塞进占位符（insert_picture / insert_table）；占位符不存在时
    才退回显式形状，并在 `fallback_used` 里记录，绝不静默降级。
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from lxml import etree
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Pt

from . import metrics
from .footers import set_slide_number

EMU_PER_PT = 12700
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def _pt(v) -> float:
    return round(float(v or 0) / EMU_PER_PT, 1)


@dataclass
class SlotFill:
    slot: str
    idx: int | None
    method: str          # placeholder | explicit-shape | skipped
    font_pt: float | None = None
    overflow: bool = False
    lines: int = 0
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "slot": self.slot, "placeholder_idx": self.idx, "method": self.method,
            "font_pt": self.font_pt, "overflow": self.overflow,
            "lines": self.lines, "note": self.note,
        }


@dataclass
class SlideBuild:
    index: int
    role: str
    layout: str
    title: str
    slots: list = field(default_factory=list)
    fallback_used: bool = False
    notes_written: bool = False
    note_chars: int = 0
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "index": self.index, "role": self.role, "layout": self.layout,
            "title": self.title,
            "slots": [s.to_dict() for s in self.slots],
            "fallback_used": self.fallback_used,
            "notes_written": self.notes_written,
            "note_chars": self.note_chars,
            "warnings": self.warnings,
        }


# ---------------------------------------------------------------- 文本写入

def _apply_run_font(run, size_pt: float, hex_color: str | None = None, bold: bool = False):
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    if hex_color:
        run.font.color.rgb = RGBColor.from_string(hex_color.lstrip("#").upper())


def fill_text_frame(text_frame, paragraphs: list[dict], ladder: list[float],
                    font_env, line_spacing: float = 1.0,
                    is_scaled: bool = False) -> dict:
    """把段落写进一个已有 text_frame，返回字号/行数/溢出结论。

    paragraphs: [{"text": str, "level": 0, "role_offset": 0, "bullet": bool}]
    """
    box_w_pt = _pt(text_frame._parent.width) if False else None
    # 用形状几何算可用宽高
    shape = text_frame._parent
    box_w = _pt(shape.width)
    box_h = _pt(shape.height)
    # 扣掉 bodyPr 内边距（默认左右各 0.1in / 91440EMU）
    ins_lr = 0.2 * 72
    ins_tb = 0.1 * 72
    avail_w = max(20.0, box_w - ins_lr)
    avail_h = max(12.0, box_h - ins_tb)

    tpl = [{"text": p.get("text", ""), "level": int(p.get("level", 0)),
            "bullet": p.get("bullet", int(p.get("level", 0)) <= 1),
            "role_offset": int(p.get("role_offset", 0))} for p in paragraphs]

    body_idx = ladder.index("__none__") if "__none__" in ladder else None  # 占位，实际不用
    start = 3  # 默认从 body 档（20pt）起
    if any(p.get("role_offset", 0) < 0 for p in tpl):
        start = 2

    res = metrics.fit_font_size(tpl, avail_w, avail_h, ladder, start,
                                font_env.cjk_path, line_spacing, space_before_pt=6.0)

    # 真正写入
    tf = text_frame
    tf.clear()
    tf.word_wrap = True
    first = True
    for i, p in enumerate(tpl):
        para = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        para.level = min(4, int(p["level"]))
        size = ladder[max(0, start - int(p["role_offset"]))] if not res["fits"] else None
        # 逐段字号：以 res["size_pt"] 为主档，按 role_offset 上移
        base_idx = ladder.index(res["size_pt"]) if res["size_pt"] in ladder else start
        para_size = ladder[max(0, base_idx - int(p["role_offset"]))]
        run = para.add_run()
        run.text = p["text"]
        _apply_run_font(run, para_size, None)
        if p.get("level", 0) == 0 and p.get("role_offset", 0) < 0:
            run.font.bold = True
    return {
        "main_pt": res["size_pt"], "fits": res["fits"], "overflow": res["overflow"],
        "lines": res["line_count"], "step": res["step"],
        "height_pt": res["height_pt"], "box_height_pt": res["box_height_pt"],
        "over_by_pt": res.get("over_by_pt", 0),
    }


def estimate_text_fit(text_frame, paragraphs: list[dict], font_env) -> dict:
    """只估算不写入（用于长标题检查、图表框内文字检查）。"""
    shape = text_frame._parent if text_frame is not None else None
    if shape is None:
        return {"fits": True, "lines": 0, "height_pt": 0}
    box_w = _pt(shape.width) - 0.2 * 72
    box_h = _pt(shape.height) - 0.1 * 72
    tpl = [{"text": p.get("text", ""), "level": int(p.get("level", 0)),
            "bullet": False, "size_pt": float(p.get("size_pt", 20))} for p in paragraphs]
    est = metrics.estimate_block_height_pt(tpl, box_w, font_env.cjk_path)
    return {"fits": est["height_pt"] <= box_h, "lines": est["line_count"],
            "height_pt": round(est["height_pt"], 1), "box_height_pt": round(box_h, 1),
            "over_by_pt": round(est["height_pt"] - box_h, 1)}


# ---------------------------------------------------------------- 图表等比缩放

def fit_picture(aspect_w: float, aspect_h: float, box_w: float, box_h: float) -> dict:
    """等比缩放到容器内，返回最终宽高与留白（绝不裁切、绝不拉伸）。"""
    if aspect_w <= 0 or aspect_h <= 0 or box_w <= 0 or box_h <= 0:
        return {"w": box_w, "h": box_h, "scale": 1.0, "letterbox": True}
    s = min(box_w / aspect_w, box_h / aspect_h)
    return {
        "w": round(aspect_w * s, 1), "h": round(aspect_h * s, 1), "scale": round(s, 4),
        "letterbox": (round(aspect_w * s, 1) < box_w - 1) or (round(aspect_h * s, 1) < box_h - 1),
    }


def _insert_picture_into_placeholder(ph, image_path: str, spec) -> dict:
    """塞进 PICTURE 占位符并按容器等比缩放；同时校正 cropped 状态。"""
    from PIL import Image

    with Image.open(image_path) as im:
        iw, ih = im.size
    box_w, box_h = _pt(ph.width), _pt(ph.height)
    fit = fit_picture(iw, ih, box_w, box_h)

    ph.insert_picture(image_path)
    # 让图片在占位符内居中、保持比例
    try:
        pic = ph.picture
    except Exception:
        pic = None
    if pic is not None:
        # insert_picture 已把图片填满占位符并设 crop；这里改成等比居中
        pic.crop_left = pic.crop_right = pic.crop_top = pic.crop_bottom = 0.0
        new_w = Emu(int(fit["w"] * EMU_PER_PT))
        new_h = Emu(int(fit["h"] * EMU_PER_PT))
        pic.width = new_w
        pic.height = new_h
        pic.left = Emu(int(ph.left + (ph.width - new_w) / 2))
        pic.top = Emu(int(ph.top + (ph.height - new_h) / 2))
    return {"source_px": [iw, ih], "box_pt": [box_w, box_h], **fit,
            "distorted": False, "cropped": False}


# ---------------------------------------------------------------- 页脚 / 页码

def _fill_global_placeholders(slide, footer_text: str, page: int, total: int,
                              spec) -> list[dict]:
    """统一填页脚 + 页码；这两个必须由母版占位符承载，才能"批量一致"。"""
    done = []
    want = {g["role"]: g for g in spec.GLOBAL_PLACEHOLDERS}
    for ph in slide.placeholders:
        tname = getattr(ph.placeholder_format.type, "name", "")
        if tname == "FOOTER" and "footer" in want:
            ph.text_frame.word_wrap = False
            r = ph.text_frame.paragraphs[0].add_run()
            r.text = footer_text
            r.font.size = Pt(spec.FONT_LADDER["size_pt"][-1])
            r.font.color.rgb = RGBColor.from_string(spec.PALETTE["muted"].lstrip("#"))
            done.append({"slot": "footer", "idx": ph.placeholder_format.idx,
                         "method": "placeholder"})
        elif tname == "SLIDE_NUMBER" and "page_number" in want:
            set_slide_number(ph, page, total, spec)
            done.append({"slot": "page_number", "idx": ph.placeholder_format.idx,
                         "method": "placeholder"})
    return done


__all__ = [
    "SlotFill", "SlideBuild", "fill_text_frame", "estimate_text_fit",
    "fit_picture", "_insert_picture_into_placeholder", "_fill_global_placeholders",
    "_apply_run_font", "_pt",
]
