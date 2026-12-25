"""图形处理：找到论文原图 / 从数据重绘 / 二者都做不到时**不造假图**。

规则（对应题目"能重绘的才重绘，否则引用原图"）：
  G1 材料目录里有图文件，且能对上图号      → 直接引用原图（记录 crop/scale，不裁切）
  G2 材料里有可解析的数据表（pipe/tsv 数值）→ 用 Pillow 重绘（标注"redrawn from data"）
  G3 只有图注文本没有图没有数据            → **不插入任何图**，改为"证据卡"（caption +
     source locator），并在 uncertainty 里写明"原图不可得，未重绘"。
     —— 绝不生成占位图或凭空曲线冒充图。
"""

from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass
from pathlib import Path

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".emf", ".wmf"}

#: 文件名里常见的"图号"写法
_FIG_STEM_RE = re.compile(
    r"(?:^|[^a-z])(?:fig(?:ure)?|图)[\s_\-.]*([0-9]+[a-z]?)", re.I)


def _label_key(label: str) -> str:
    """'Fig. 3' / '图3' / 'Figure 3a' → '3' / '3a'"""
    m = re.search(r"([0-9]+[a-z]?)", label or "", re.I)
    return m.group(1).lower() if m else ""


def discover_images(dirs: list[str | Path]) -> dict[str, str]:
    """扫描材料目录，把"图号 → 图片路径"建索引。只索引真的存在的文件。"""
    idx: dict[str, str] = {}
    seen: set[str] = set()
    for d in dirs:
        if not d:
            continue
        p = Path(d)
        if p.is_file() and p.suffix.lower() in IMAGE_EXT:
            m = _FIG_STEM_RE.search(p.stem)
            if m:
                idx.setdefault(m.group(1).lower(), str(p))
            continue
        if not p.is_dir():
            continue
        for f in sorted(p.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in IMAGE_EXT:
                continue
            if f.suffix.lower() in (".emf", ".wmf"):
                continue  # Pillow 与 python-pptx 读 EMF 会失败，先跳过并记录
            if str(f) in seen:
                continue
            seen.add(str(f))
            m = _FIG_STEM_RE.search(f.stem)
            if m:
                idx.setdefault(m.group(1).lower(), str(f))
            else:
                idx.setdefault(f.stem.lower(), str(f))
    return idx


def image_size(path: str) -> tuple[int, int] | None:
    try:
        from PIL import Image

        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


# ---------------------------------------------------------------- 数据表解析

_PIPE_SEP = re.compile(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$")


def parse_pipe_tables(text: str) -> list[dict]:
    """从 markdown / 制表符表格里抽数值表。只抽真有的，不推断。"""
    tables = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if "|" in ln and i + 1 < len(lines) and _PIPE_SEP.match(lines[i + 1].strip() or "|"):
            header = [c.strip() for c in ln.strip("|").split("|")]
            rows = []
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].count("|") >= len(header) - 1:
                cells = [c.strip() for c in lines[j].strip().strip("|").split("|")]
                if len(cells) == len(header):
                    rows.append(cells)
                j += 1
            if rows:
                tables.append({"header": header, "rows": rows,
                               "line_from": i + 1, "line_to": j})
            i = j
        else:
            i += 1
    return tables


_NUM_CELL_RE = re.compile(
    r"^\s*[-+]?(?:\d[\d,]*)(?:\.\d+)?(?:[eE][-+]?\d+)?\s*%?\s*"
    r"(?:ms|s|min|h|jobs/min|MB|GB|KB|%|x|×)?\s*$")


def _is_numeric_cell(c: str) -> bool:
    return bool(_NUM_CELL_RE.match(str(c).replace(",", "")))


def table_is_numeric(tbl: dict) -> bool:
    numeric_cells = 0
    total = 0
    for row in tbl["rows"]:
        for c in row[1:]:
            total += 1
            if _is_numeric_cell(c):
                numeric_cells += 1
    return total > 0 and numeric_cells / total >= 0.6


def associate_tables(paper, pipe_tables: list[dict]) -> dict:
    """把论文里的表号绑到**它自己那张**表格上。

    做法：表注行的 locator（L91）之后、下一个表注之前的第一个数值表，就是该表的表格。
    绝不按"第一个表格"乱绑 —— 张冠李戴比缺表更糟。
    """
    captions = sorted(
        [{"label": t.label, "line": int(re.sub(r"[^0-9]", "", t.locator) or 0)}
         for t in paper.tables],
        key=lambda c: c["line"])
    out: dict[str, dict] = {}
    for ci, cap in enumerate(captions):
        nxt = captions[ci + 1]["line"] if ci + 1 < len(captions) else 10 ** 9
        cands = [t for t in pipe_tables if cap["line"] < t["line_from"] < nxt]
        if not cands:
            cands = [t for t in pipe_tables if t["line_from"] > cap["line"]][:1]
        if cands:
            out[cap["label"].lower()] = cands[0]
    return out


def caption_for(paper, label: str) -> str:
    """按表号/图号取回**原文图注**（逐字）。"""
    key = (label or "").lower().strip()
    for f in list(paper.figures) + list(paper.tables):
        if f.label.lower().strip() == key:
            return f.caption or ""
    k = _label_key(label)
    for f in list(paper.figures) + list(paper.tables):
        if _label_key(f.label) == k:
            return f.caption or ""
    return ""


# ---------------------------------------------------------------- Pillow 重绘

_PAL = {
    "bg": (255, 255, 255),
    "ink": (22, 33, 58),
    "axis": (110, 122, 138),
    "grid": (216, 222, 231),
    "bar": (31, 92, 178),
    "bar2": (179, 69, 44),
    "series": [(31, 92, 178), (179, 69, 44), (46, 125, 107), (138, 109, 59)],
}


def _font(size: int, font_env):
    from PIL import ImageFont

    path = font_env.cjk_path or font_env.latin_path
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()


def draw_bar_chart(header: list[str], rows: list[list[str]], out_path: str,
                   font_env, title: str | None = None,
                   width: int = 1400, height: int = 900) -> dict:
    """用 Pillow 画分组柱状图（不依赖 matplotlib）。

    只画**解析出来的数值**，刻度自动取，不做平滑/拟合/插值——避免"看起来像数据"。
    """
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), _PAL)
    d = ImageDraw.Draw(img)
    f_title = _font(26, font_env)
    f_axis = _font(20, font_env)
    f_tick = _font(17, font_env)

    left, right, top, bottom = 120, width - 50, 110 if title else 60, height - 120
    plot_w, plot_h = right - left, bottom - top

    # 只取前两列（标签 + 数值），更多列会被并排
    cat_labels = [r[0] for r in rows]
    series = []
    for ci in range(1, len(header)):
        vals = []
        for r in rows:
            try:
                vals.append(float(r[ci].replace(",", "")))
            except Exception:
                vals.append(None)
        if any(v is not None for v in vals):
            series.append({"name": header[ci], "vals": vals})
    if not series:
        raise ValueError("表格没有可用数值列，无法重绘")

    all_v = [v for s in series for v in s["vals"] if v is not None]
    vmax = max(all_v) if all_v else 1.0
    vmin = min(0.0, min(all_v) if all_v else 0.0)
    span = (vmax - vmin) or 1.0

    def y_of(v):
        return bottom - (v - vmin) / span * plot_h

    # 网格 + y 轴刻度（5 条）
    for k in range(6):
        v = vmin + span * k / 5
        y = y_of(v)
        d.line([(left, y), (right, y)], fill=_PAL["grid"], width=1)
        txt = f"{v:g}"
        tw = d.textlength(txt, font=f_tick)
        d.text((left - 12 - tw, y - 9), txt, font=f_tick, fill=_PAL["axis"])
    d.line([(left, bottom), (right, bottom)], fill=_PAL["axis"], width=2)
    d.line([(left, top), (left, bottom)], fill=_PAL["axis"], width=2)

    n_cat = max(1, len(cat_labels))
    group_w = plot_w / n_cat
    n_ser = len(series)
    bar_w = max(4, group_w * 0.7 / n_ser)
    for ci, lab in enumerate(cat_labels):
        cx = left + group_w * (ci + 0.5)
        for si, s in enumerate(series):
            v = s["vals"][ci] if ci < len(s["vals"]) else None
            if v is None:
                continue
            x0 = cx - (n_ser * bar_w) / 2 + si * bar_w
            y0 = y_of(v)
            d.rectangle([x0, y0, x0 + bar_w - 2, bottom],
                        fill=_PAL["series"][si % len(_PAL["series"])])
        # x 轴标签（过长截断）
        txt = lab if len(lab) <= 12 else lab[:11] + "…"
        tw = d.textlength(txt, font=f_tick)
        d.text((cx - tw / 2, bottom + 10), txt, font=f_tick, fill=_PAL["ink"])

    # 图例
    lx = left
    for si, s in enumerate(series):
        d.rectangle([lx, height - 62, lx + 18, height - 46],
                    fill=_PAL["series"][si % len(_PAL["series"])])
        d.text((lx + 26, height - 64), s["name"][:26], font=f_axis, fill=_PAL["ink"])
        lx += 60 + d.textlength(s["name"][:26], font=f_axis)

    if title:
        d.text((left, 34), title, font=f_title, fill=_PAL["ink"])

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return {
        "rendered": True, "engine": "Pillow (no matplotlib)",
        "categories": len(cat_labels), "series": len(series),
        "value_range": [min(all_v) if all_v else None, vmax],
        "path": str(out_path), "size_px": [width, height],
        "note": "由解析出的数值直接绘制，未做平滑/拟合/插值",
    }


def draw_evidence_card(label: str, caption: str, source: str, out_path: str,
                       font_env, width: int = 900, height: int = 620,
                       target_aspect: float | None = None) -> dict:
    """证据卡：原图不可得时，用**图注原文 + 定位**占位，而不是伪造图形。

    明确写上 "SOURCE FIGURE NOT AVAILABLE IN TEXT INPUT"，避免被误认为真实图表。
    `target_aspect`（w/h）给出时按占位符比例出图，避免等比缩放后两侧留大片空白。
    """
    from PIL import Image, ImageDraw

    if target_aspect and target_aspect > 0.2:
        # 以 1600px 宽为基准，按目标比例定高（限制在 400..1100）
        width = 1600
        height = int(max(400, min(1100, width / target_aspect)))
    img = Image.new("RGB", (width, height), (247, 249, 252))
    d = ImageDraw.Draw(img)
    scale = max(1.0, height / 620.0)
    f1 = _font(int(28 * scale), font_env)
    f2 = _font(int(20 * scale), font_env)
    f3 = _font(int(17 * scale), font_env)
    d.rectangle([0, 0, width - 1, height - 1], outline=(188, 196, 208), width=3)
    d.text((36, 36), label or "(figure)", font=f1, fill=_PAL["ink"])
    d.text((36, 36 + int(48 * scale)), "SOURCE FIGURE NOT AVAILABLE IN TEXT INPUT",
           font=f2, fill=(179, 69, 44))
    d.text((36, 36 + int(86 * scale)),
           "未重绘：输入材料中没有该图的图像文件或可解析数据", font=f3,
           fill=_PAL["axis"])

    def wrap(s, font, max_w):
        out, cur = [], ""
        for ch in s:
            if d.textlength(cur + ch, font=font) > max_w and cur:
                out.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            out.append(cur)
        return out

    y = 36 + int(140 * scale)
    lh = int(26 * scale)
    for ln in wrap(caption or "(no caption extracted)", f3, width - 72)[:14]:
        d.text((36, y), ln, font=f3, fill=_PAL["ink"])
        y += lh
    y += lh
    for ln in wrap("source: " + (source or "n/a"), f3, width - 72)[:3]:
        d.text((36, y), ln, font=f3, fill=_PAL["axis"])
        y += lh

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return {"rendered": True, "engine": "Pillow evidence card", "path": str(out_path),
            "is_real_figure": False, "size_px": [width, height],
            "note": "原图不可得：只呈现图注与定位，未生成任何伪造图形"}


def make_table_image(header: list[str], rows: list[list[str]], out_path: str,
                     font_env, width: int = 1500) -> dict:
    """把真实表格画成图片（用于 PICTURE 槽位没有 table 占位符时可读性更好的场景）。"""
    from PIL import Image, ImageDraw

    ncol = len(header)
    col_w = width / ncol
    row_h = 54
    height = row_h * (len(rows) + 1) + 24
    img = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(img)
    f = _font(19, font_env)
    fh = _font(19, font_env)
    for ci, h in enumerate(header):
        d.rectangle([ci * col_w, 0, (ci + 1) * col_w, row_h], fill=(231, 238, 248))
        d.text((ci * col_w + 12, 16), str(h)[:24], font=fh, fill=_PAL["ink"])
    for ri, row in enumerate(rows):
        y = row_h * (ri + 1)
        fill = (250, 251, 253) if ri % 2 == 0 else (255, 255, 255)
        for ci in range(ncol):
            val = row[ci] if ci < len(row) else ""
            d.rectangle([ci * col_w, y, (ci + 1) * col_w, y + row_h],
                        fill=fill, outline=(216, 222, 231))
            d.text((ci * col_w + 12, y + 16), str(val)[:26], font=f, fill=_PAL["ink"])
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path)
    return {"rendered": True, "engine": "Pillow table", "path": str(out_path)}
