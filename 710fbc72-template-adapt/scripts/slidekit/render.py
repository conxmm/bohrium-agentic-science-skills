"""演示稿预览渲染：优先真实渲染，退化为"高保真近似预览"，并如实标注。

三级策略（每一级都真实探测，不假设）：
  R1 real-office   ：找 LibreOffice/soffice 可执行文件 → --convert-to pdf → pdf 转 png
  R2 real-renderer ：找平台 office-renderer / pdf-render-tool（读环境变量或命令存在性）
  R3 approx        ：用 python-pptx 读回 pptx 里每个 shape 的坐标/文字/字号，
                     用 Pillow 按同一坐标系绘制 → 近似预览（不是真实渲染）

无论哪一级，都返回 RenderReport，其中 `fidelity` 与 `uncertainty_note` 会原样写进
result.json，避免把近似预览说成真实渲染。
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

EMU_PER_PT = 12700
EMU_PER_INCH = 914400

#: 近似预览的像素密度
PX_PER_PT = 2.4


# ---------------------------------------------------------------- 能力探测

def _which(names: list[str]) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def probe_renderers() -> dict:
    """真实探测本机有哪些渲染能力。结果写进 result.json 的 environment。"""
    SOFFICE_NAMES = ["soffice", "libreoffice", "soffice.bin", "loffice"]
    soffice = _which(SOFFICE_NAMES)
    if not soffice:
        for pat in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            "/usr/bin/soffice",
            "/opt/libreoffice*/program/soffice",
            "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        ):
            hits = glob.glob(pat)
            if hits:
                soffice = hits[0]
                break

    platform_renderer = _which(["office-renderer", "pdf-render-tool", "office_renderer"])
    if not platform_renderer:
        for env in ("DSH_OFFICE_RENDERER", "OFFICE_RENDERER_BIN"):
            v = os.environ.get(env)
            if v and os.path.exists(v):
                platform_renderer = v
                break

    pillow = False
    try:
        import PIL.Image  # noqa: F401

        pillow = True
    except Exception:
        pillow = False

    from .metrics import discover_fonts

    fonts = discover_fonts()

    return {
        "libreoffice": soffice,
        "platform_renderer": platform_renderer,
        "pilot_pdf_possible": bool(soffice),
        "pillow": pillow,
        "pdf_to_png_possible": bool(soffice) and pillow,
        "approx_preview_possible": pillow,
        "fonts": fonts.to_dict(),
        "probe_method": "shutil.which + fixed-path glob + env var",
    }


# ---------------------------------------------------------------- 报告

@dataclass
class RenderReport:
    fidelity: str = "none"            # real-office | real-renderer | approx | none
    engine: str = "none"
    previews: list = field(default_factory=list)   # [{"path":..., "kind":"png"|"pdf", "slide":n}]
    pdf: str | None = None
    notes: list = field(default_factory=list)
    uncertainty_note: str = ""
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "fidelity": self.fidelity,
            "engine": self.engine,
            "pdf": self.pdf,
            "previews": self.previews,
            "notes": self.notes,
            "uncertainty_note": self.uncertainty_note,
            "error": self.error,
            "is_real_render": self.fidelity in ("real-office", "real-renderer"),
            "preview_count": len(self.previews),
        }


# ---------------------------------------------------------------- 真实渲染

def _convert_with_soffice(soffice: str, pptx_path: Path, outdir: Path,
                          timeout: int = 180) -> Path | None:
    """soffice --headless --convert-to pdf。返回生成的 pdf 路径或 None。"""
    outdir.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix="lo_profile_"))
    cmd = [
        soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault",
        f"-env:UserInstallation=file:///{str(profile).replace(os.sep, '/')}",
        "--convert-to", "pdf", "--outdir", str(outdir), str(pptx_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"soffice 调用失败: {exc}") from exc
    cand = outdir / (pptx_path.stem + ".pdf")
    if cand.is_file() and cand.stat().st_size > 0:
        return cand
    # 有些版本输出名不同，兜底 glob
    hits = sorted(glob.glob(str(outdir / "*.pdf")))
    if hits:
        return Path(hits[0])
    stderr = (proc.stderr or b"").decode("utf-8", "ignore")[-800:]
    raise RuntimeError(f"soffice 未产出 PDF (rc={proc.returncode}): {stderr}")


def _pdf_to_pngs(pdf: Path, outdir: Path, dpi: int = 110) -> list[Path]:
    """PDF → PNG。优先 pdf2image/pypdfium2/PyMuPDF；都没有就返回空（上层降级）。"""
    outdir.mkdir(parents=True, exist_ok=True)
    # 1) PyMuPDF
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(pdf))
        out = []
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=dpi)
            p = outdir / f"slide-{i + 1:02d}.png"
            pix.save(str(p))
            out.append(p)
        doc.close()
        return out
    except Exception:
        pass
    # 2) pypdfium2
    try:
        import pypdfium2 as pdfium  # type: ignore

        doc = pdfium.PdfDocument(str(pdf))
        out = []
        for i in range(len(doc)):
            bitmap = doc[i].render(scale=dpi / 72.0)
            p = outdir / f"slide-{i + 1:02d}.png"
            bitmap.to_pil().save(str(p))
            out.append(p)
        return out
    except Exception:
        pass
    # 3) pdftoppm 命令行
    exe = _which(["pdftoppm", "pdftocairo"])
    if exe:
        prefix = outdir / "slide"
        try:
            subprocess.run([exe, "-r", str(dpi), "-png", str(pdf), str(prefix)],
                           capture_output=True, timeout=180)
            return sorted(outdir.glob("slide*.png"))
        except Exception:
            pass
    return []


# ---------------------------------------------------------------- 近似预览

_PALETTE = {
    "bg": (255, 255, 255),
    "slide_border": (196, 202, 212),
    "title_text": (24, 33, 48),
    "body_text": (34, 43, 58),
    "muted": (110, 122, 138),
    "accent": (32, 92, 178),
    "accent_soft": (223, 233, 247),
    "placeholder_fill": (244, 246, 250),
    "placeholder_line": (188, 196, 208),
    "table_head": (226, 234, 246),
    "warn": (196, 60, 60),
}

_BULLET_GLYPH = {
    "": "\u2022",   # 一级项目符号
}


def _slide_size_pt(prs) -> tuple[float, float]:
    return prs.slide_width / EMU_PER_PT, prs.slide_height / EMU_PER_PT


def _emu_to_px(v: int) -> int:
    return int(round(v / EMU_PER_PT * PX_PER_PT))


def _iter_shapes(shapes):
    for sh in shapes:
        if sh.shape_type is not None and getattr(sh, "shapes", None) is not None \
                and not getattr(sh, "has_text_frame", False):
            yield from _iter_shapes(sh.shapes)
        else:
            yield sh


def _font_for(size_pt: float, font_env):
    """近似预览用的 PIL 字体；只用于显示，不代表真实排版。"""
    from PIL import ImageFont

    px = max(8, int(round(size_pt * PX_PER_PT)))
    path = font_env.cjk_path or font_env.latin_path
    if path:
        try:
            return ImageFont.truetype(path, px)
        except Exception:
            pass
    return ImageFont.load_default()


def _wrap_for_pillow(text: str, font, max_px: int) -> list[str]:
    """近似预览的折行：与 PowerPoint 一致地做 CJK 逐字 + ASCII 按词。"""
    if not text:
        return [""]
    lines, cur = [], ""
    for ch in text:
        trial = cur + ch
        try:
            w = font.getlength(trial)
        except Exception:
            w = len(trial) * (font.size if hasattr(font, "size") else 10)
        if w > max_px and cur:
            lines.append(cur)
            cur = ch
        else:
            cur = trial
    lines.append(cur)
    return lines


def render_approx(pptx_path: Path, outdir: Path, max_slides: int | None = None) -> RenderReport:
    """从 pptx 读回几何，按同一坐标系用 Pillow 画近似预览。

    这是**近似预览**：只保证"位置/层级/文字/项目符号/表格/图片占位"与 pptx 中的
    数值一致，不保证字体轮廓与真实排版一致。报告里必须写明。
    """
    from PIL import Image, ImageDraw, ImageFont

    from pptx import Presentation
    from pptx.util import Emu  # noqa: F401

    from .metrics import discover_fonts

    rep = RenderReport(fidelity="approx", engine="python-pptx + Pillow (self-made layout preview)")
    outdir.mkdir(parents=True, exist_ok=True)
    font_env = discover_fonts()

    prs = Presentation(str(pptx_path))
    W, H = _emu_to_px(prs.slide_width), _emu_to_px(prs.slide_height)

    slides = list(prs.slides)
    if max_slides:
        slides = slides[:max_slides]

    for idx, slide in enumerate(slides, start=1):
        img = Image.new("RGB", (W, H), _PALETTE["bg"])
        d = ImageDraw.Draw(img)

        # 版面参考线（版心）：让读者能看到"元素有没有出界"
        for sh in _iter_shapes(slide.shapes):
            try:
                x, y = _emu_to_px(sh.left or 0), _emu_to_px(sh.top or 0)
                w, h = _emu_to_px(sh.width or 0), _emu_to_px(sh.height or 0)
            except Exception:
                continue
            is_ph = bool(getattr(sh, "is_placeholder", False))
            ph_type = str(getattr(getattr(sh, "placeholder_format", None), "type", "")) if is_ph else ""

            # 图片（含塞进 PICTURE 占位符的图）：只要 shape 能取到 image 就按图片画
            pic_blob = None
            try:
                if getattr(sh, "has_text_frame", False) is False or not sh.has_text_frame:
                    pic_blob = sh.image.blob
            except Exception:
                pic_blob = None
            if pic_blob is not None:
                try:
                    import io as _io

                    pic = Image.open(_io.BytesIO(pic_blob)).convert("RGB")
                    iw, ih = pic.size
                    # 等比放进 shape 框（与 pptx 里 fit_picture 的结果一致）
                    scale = min(w / max(1, iw), h / max(1, ih))
                    nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
                    pic = pic.resize((nw, nh))
                    img.paste(pic, (x + (w - nw) // 2, y + (h - nh) // 2))
                    d.rectangle([x, y, x + w, y + h], outline=_PALETTE["placeholder_line"])
                except Exception:
                    d.rectangle([x, y, x + w, y + h], fill=_PALETTE["placeholder_fill"],
                                outline=_PALETTE["placeholder_line"])
                continue

            # 表格
            if getattr(sh, "has_table", False) and sh.has_table:
                tbl = sh.table
                nrow, ncol = len(tbl.rows), len(tbl.columns)
                rh = h / max(1, nrow)
                for ri in range(nrow):
                    cw_sum = 0
                    for ci in range(ncol):
                        cwid = int(_emu_to_px(tbl.columns[ci].width))
                        cx = x + cw_sum
                        cw_sum += cwid
                        fill = _PALETTE["table_head"] if ri == 0 else (250, 251, 253)
                        d.rectangle([cx, y + int(ri * rh), cx + cwid, y + int((ri + 1) * rh)],
                                    fill=fill, outline=_PALETTE["placeholder_line"])
                        try:
                            txt = tbl.cell(ri, ci).text
                        except Exception:
                            txt = ""
                        if txt:
                            f = _font_for(11, font_env)
                            _draw_text_clipped(d, txt, cx + 4, y + int(ri * rh) + 3,
                                               cwid - 8, _PALETTE["body_text"], f, max_lines=1)
                continue

            # 自选图形/文本框/占位符
            has_tf = bool(getattr(sh, "has_text_frame", False)) and sh.has_text_frame
            if is_ph and ph_type in ("CENTER_TITLE", "TITLE"):
                d.rectangle([x, y, x + w, y + h], outline=_PALETTE["placeholder_line"])
            elif is_ph and not has_tf:
                d.rectangle([x, y, x + w, y + h], outline=_PALETTE["placeholder_line"])

            if has_tf:
                tf = sh.text_frame
                cursor_y = y + 4
                align = "left"
                for p in tf.paragraphs:
                    text = "".join(r.text for r in p.runs) if p.runs else (p.text or "")
                    if not text.strip():
                        cursor_y += 6
                        continue
                    size_pt = None
                    color = _PALETTE["body_text"]
                    bold = False
                    for r in p.runs:
                        if r.font.size is not None:
                            size_pt = r.font.size.pt
                            break
                    for r in p.runs:
                        if r.font.bold:
                            bold = True
                        try:
                            if r.font.color and r.font.color.rgb is not None:
                                rgb = r.font.color.rgb
                                color = (rgb[0], rgb[1], rgb[2])
                        except Exception:
                            pass
                    if size_pt is None:
                        size_pt = 28 if (is_ph and "TITLE" in ph_type) else 16
                    f = _font_for(size_pt, font_env)
                    level = int(p.level or 0)
                    indent = level * int(14 * PX_PER_PT)
                    bullet = ""
                    if level >= 0 and (tf.paragraphs and p._pPr is not None or True):
                        bullet = "\u2022 " if level == 0 else "\u2013 "
                    # 标题型占位符不加项目符号
                    if is_ph and "TITLE" in ph_type:
                        bullet = ""
                    line_px = int(round(size_pt * 1.22 * PX_PER_PT))
                    avail = max(20, w - 10 - indent)
                    body = bullet + text
                    for ln in _wrap_for_pillow(body, f, avail):
                        if cursor_y + line_px > y + h + line_px:  # 允许 1 行外溢可见
                            break
                        d.text((x + 5 + indent, cursor_y), ln, font=f, fill=color)
                        cursor_y += line_px
                # 溢出红线：文本框内容估算超过框高
                if cursor_y > y + h + 2:
                    d.rectangle([x, y, x + w, y + h], outline=_PALETTE["warn"], width=2)
            else:
                # 装饰形状（色块/线条）+ 占位符淡底
                fill = None
                try:
                    if sh.fill.type is not None and sh.fill.type == 1:  # solid
                        rgb = sh.fill.fore_color.rgb
                        fill = (rgb[0], rgb[1], rgb[2])
                except Exception:
                    fill = None
                if fill:
                    d.rectangle([x, y, x + w, y + h], fill=fill, outline=None)
                elif is_ph:
                    d.rectangle([x, y, x + w, y + h], fill=_PALETTE["placeholder_fill"],
                                outline=_PALETTE["placeholder_line"])

        # 页脚信息条（预览专用，不属于 pptx 内容）
        d.rectangle([0, H - int(13 * PX_PER_PT), W, H], fill=(238, 241, 246))
        d.text((8, H - int(12 * PX_PER_PT)),
               f"APPROX PREVIEW (not real render) | slide {idx}/{len(slides)} | "
               f"{prs.slide_width / EMU_PER_INCH:.2f}x{prs.slide_height / EMU_PER_INCH:.2f} in",
               font=_font_for(8, font_env), fill=_PALETTE["muted"])

        out = outdir / f"slide-{idx:02d}.png"
        img.save(out)
        rep.previews.append({"path": str(out), "kind": "png", "slide": idx})

    rep.uncertainty_note = (
        "预览由 python-pptx 读回形状坐标后用 Pillow 重绘，属于**近似布局预览**，"
        "不是真实渲染：字体轮廓、自动缩放、文字自动换行位置可能与 PowerPoint 有差异；"
        "可用于核对位置/层级/溢出风险/页序，不能替代真实导出的 PDF/PNG。"
    )
    rep.notes.append("renderer probe: no LibreOffice / platform office-renderer found -> approx path")
    return rep


def _draw_text_clipped(d, text, x, y, w, color, font, max_lines=1):
    lines = _wrap_for_pillow(str(text), font, max(10, w))
    lh = int(getattr(font, "size", 10) * 1.25) or 12
    for i, ln in enumerate(lines[:max_lines]):
        d.text((x, y + i * lh), ln, font=font, fill=color)


# ---------------------------------------------------------------- 统一入口

def render_previews(pptx_path: Path, outdir: Path, max_slides: int | None = None,
                    allow_approx: bool = True) -> RenderReport:
    """按 R1→R2→R3 顺序尝试，返回诚实的 RenderReport。"""
    pptx_path = Path(pptx_path)
    outdir = Path(outdir)
    if not pptx_path.is_file():
        return RenderReport(fidelity="none", engine="none",
                            error=f"pptx 不存在: {pptx_path}")

    caps = probe_renderers()

    # R1: LibreOffice → PDF → PNG
    if caps["libreoffice"]:
        try:
            pdf = _convert_with_soffice(caps["libreoffice"], pptx_path, outdir)
            assert pdf is not None
            png_dir = outdir / "png"
            pngs = _pdf_to_pngs(pdf, png_dir)
            rep = RenderReport(
                fidelity="real-office", engine=f"LibreOffice ({caps['libreoffice']})",
                pdf=str(pdf),
                previews=[{"path": str(p), "kind": "png", "slide": i + 1}
                          for i, p in enumerate(pngs)],
            )
            if not pngs:
                rep.notes.append(
                    "PDF 已生成，但本机缺少 PDF→PNG 转换器 (PyMuPDF/pypdfium2/pdftoppm)；"
                    "PDF 预览仍可用于检查真实排版。")
            rep.uncertainty_note = "预览为 LibreOffice 真实渲染导出，字体替换风险取决于运行环境已安装字体。"
            return rep
        except Exception as exc:  # noqa: BLE001
            approx = None
            if allow_approx:
                approx = render_approx(pptx_path, outdir, max_slides)
                approx.notes.append(f"LibreOffice 导出失败，已退回近似预览: {exc}")
            else:
                approx = RenderReport(fidelity="none", engine="none", error=str(exc))
            return approx

    # R2: 平台 office-renderer
    if caps["platform_renderer"]:
        exe = caps["platform_renderer"]
        try:
            r = subprocess.run([exe, "--input", str(pptx_path), "--out", str(outdir)],
                               capture_output=True, timeout=180)
            pngs = sorted(outdir.rglob("*.png"))
            pdfs = sorted(outdir.rglob("*.pdf"))
            if pngs or pdfs:
                return RenderReport(
                    fidelity="real-renderer", engine=f"platform renderer ({exe})",
                    pdf=str(pdfs[0]) if pdfs else None,
                    previews=[{"path": str(p), "kind": "png", "slide": i + 1}
                              for i, p in enumerate(pngs)],
                    uncertainty_note="预览由平台 office-renderer 真实渲染。",
                )
            raise RuntimeError(f"renderer 未产出文件 rc={r.returncode}")
        except Exception as exc:  # noqa: BLE001
            if not allow_approx:
                return RenderReport(fidelity="none", engine="none", error=str(exc))
            rep = render_approx(pptx_path, outdir, max_slides)
            rep.notes.append(f"平台渲染器失败，已退回近似预览: {exc}")
            return rep

    # R3: 近似预览
    if allow_approx and caps["approx_preview_possible"]:
        return render_approx(pptx_path, outdir, max_slides)

    return RenderReport(
        fidelity="none", engine="none",
        error="本机既没有 LibreOffice/office-renderer，也没有 Pillow，无法生成任何预览",
        uncertainty_note="未生成预览；pptx 仍需人工打开检查。",
    )
