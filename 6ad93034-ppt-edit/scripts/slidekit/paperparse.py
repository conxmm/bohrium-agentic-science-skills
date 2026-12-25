"""论文解析：把"一份研究材料"读成可引用的结构化单元。

输入形态不确定（这是真实场景的常态）：
  * 纯文本 .txt / .md  → 直接读
  * PDF               → 若装了 PDF 文本工具（fitz / pdf-text-tool CLI / pdftotext）就抽文本；
                         抽不到就标记 text_extraction="unavailable"，交给上层降级
  * .json             → 视为已结构化的论文包（title / abstract / sections / figures / tables）
  * .docx             → python-docx 抽段落
  * 其他/缺失         → 抛 SourceError，让脚本写出 status=failed 而不是 traceback

**不编造原则**：
  本模块只做"抽取 + 定位"，绝不生成论文里没有的数字/图号/结论。
  所有返回的 Evidence 都带 `source_locator`（章节名 + 行号 / 图号 / 表号），
  上层写 PPT 时必须引用这些 locator，不能凭印象写"图 3 显示……"。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


class SourceError(RuntimeError):
    """源材料缺失/无法读取。上层据此写 status=failed 或 partial。"""


# ---------------------------------------------------------------- 结构

@dataclass
class Evidence:
    """一条可被页级证据映射表引用的证据。"""

    claim: str                  # 这条证据支持的主张（会出现在页面上）
    quote: str                  # 原文句子（不改写）
    source_locator: str         # "Sec.3 Results, L128" / "Fig. 3" / "Table 2"
    kind: str                   # figure | table | section | citation | equation
    unit: str | None = None     # 若含数字，记录单位
    numbers: list = field(default_factory=list)   # 原文中出现的数字串，逐字保留

    def to_dict(self) -> dict:
        return {
            "claim": self.claim,
            "quote": self.quote,
            "source_locator": self.source_locator,
            "kind": self.kind,
            "unit": self.unit,
            "numbers_preserved_verbatim": self.numbers,
            "quote_verbatim": True,
        }


@dataclass
class FigureRef:
    label: str          # "Fig. 3" / "图 3" / "Table 2"
    caption: str        # 原文图注（逐字）
    locator: str        # 行号
    kind: str = "figure"  # figure | table
    is_schematic: bool = False   # 判断是不是示意图（不能当实验数据）
    page: int | None = None

    def to_dict(self) -> dict:
        return {
            "label": self.label, "caption": self.caption, "locator": self.locator,
            "kind": self.kind, "is_schematic": self.is_schematic, "page": self.page,
        }


@dataclass
class Paper:
    title: str | None = None
    abstract: str | None = None
    sections: list = field(default_factory=list)   # [{"heading":..., "text":..., "line":n}]
    figures: list = field(default_factory=list)    # [FigureRef]
    tables: list = field(default_factory=list)
    raw_text: str = ""
    source_path: str = ""
    source_type: str = ""
    text_extraction: str = "ok"     # ok | partial | unavailable
    warnings: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "abstract_chars": len(self.abstract or ""),
            "section_count": len(self.sections),
            "sections": [{"heading": s["heading"], "line": s["line"],
                          "chars": len(s["text"])} for s in self.sections],
            "figures": [f.to_dict() for f in self.figures],
            "tables": [t.to_dict() for t in self.tables],
            "source_path": self.source_path,
            "source_type": self.source_type,
            "text_extraction": self.text_extraction,
            "warnings": self.warnings,
            "raw_chars": len(self.raw_text),
        }


# ---------------------------------------------------------------- 读取

def _read_pdf_text(path: Path) -> tuple[str, str]:
    """返回 (text, status)。依次尝试多种 PDF 文本抽取后端，全部真实执行。"""
    # 1) PyMuPDF
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        chunks = []
        for page in doc:
            chunks.append(page.get_text("text"))
        doc.close()
        txt = "\n".join(chunks)
        if txt.strip():
            return txt, "ok"
    except Exception:
        pass
    # 2) pdfminer / pypdf
    for mod in ("pypdf", "PyPDF2"):
        try:
            m = __import__(mod)
            reader = m.PdfReader(str(path))
            txt = "\n".join((p.extract_text() or "") for p in reader.pages)
            if txt.strip():
                return txt, "ok"
        except Exception:
            continue
    # 3) CLI
    for exe, args in (("pdftotext", ["-layout", str(path), "-"]),
                      ("pdf-text-tool", ["--input", str(path)])):
        p = shutil.which(exe)
        if not p:
            continue
        try:
            r = subprocess.run([p] + args, capture_output=True, timeout=120)
            txt = (r.stdout or b"").decode("utf-8", "ignore")
            if txt.strip():
                return txt, "ok"
        except Exception:
            continue
    return "", "unavailable"


def _read_docx_text(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _paper_from_json(data: dict, path: str) -> Paper:
    """接受几种常见"结构化论文包"形状，缺字段就留空而不是瞎编。"""
    p = Paper(source_path=path, source_type="json")
    p.title = data.get("title") or data.get("paper_title")
    p.abstract = data.get("abstract")
    for s in data.get("sections") or []:
        if isinstance(s, dict):
            p.sections.append({
                "heading": str(s.get("heading") or s.get("title") or ""),
                "text": str(s.get("text") or s.get("content") or ""),
                "line": int(s.get("line") or 0),
            })
        elif isinstance(s, str):
            p.sections.append({"heading": "", "text": s, "line": 0})
    for f in data.get("figures") or []:
        if not isinstance(f, dict):
            continue
        p.figures.append(FigureRef(
            label=str(f.get("label") or f.get("id") or ""),
            caption=str(f.get("caption") or ""),
            locator=str(f.get("locator") or f.get("page") or ""),
            kind="figure",
            is_schematic=bool(f.get("is_schematic", False)),
            page=f.get("page"),
        ))
    for t in data.get("tables") or []:
        if not isinstance(t, dict):
            continue
        p.tables.append(FigureRef(
            label=str(t.get("label") or t.get("id") or ""),
            caption=str(t.get("caption") or ""),
            locator=str(t.get("locator") or t.get("page") or ""),
            kind="table",
        ))
    p.raw_text = json.dumps(data, ensure_ascii=False)
    if not p.sections and not p.abstract:
        p.text_extraction = "partial"
        p.warnings.append("JSON 输入里没有 abstract/sections 字段，只能依赖 figures/tables")
    return p


# ---------------------------------------------------------------- 分节

_HEADING_PATTERNS = [
    # 1. Introduction / 2 Method / 3 Results ...
    re.compile(r"^\s{0,3}(?:\d+(?:\.\d+)*)[\.\s]\s*([A-Z\u4e00-\u9fff][^\n]{1,80})$"),
    # Abstract / Introduction / Methods / Results / Discussion / Conclusion
    re.compile(r"^\s{0,3}(Abstract|Introduction|Background|Related Work|Methods?|Materials and Methods|"
               r"Experiments?|Results?|Results and Discussion|Discussion|Conclusions?|Limitations?|"
               r"References|Acknowledg\w*)\s*$", re.I),
    # 中文
    re.compile(r"^\s{0,3}(摘要|引言|前言|背景|相关工作|方法|材料与方法|实验|结果|结果与讨论|"
               r"讨论|结论|局限|参考文献|致谢)\s*$"),
]


def split_sections(text: str) -> list[dict]:
    """按行切章节，保留起始行号，供 evidence.locator 使用。

    同时兼容 Markdown 标题（`# `, `## `, `### `）与纯文本编号标题（`1. Intro`）。
    """
    lines = text.splitlines()
    sections: list[dict] = []
    cur = {"heading": "__preamble__", "text": "", "line": 1}
    buf: list[str] = []
    for i, ln in enumerate(lines, start=1):
        probe = ln
        # 去掉 markdown 的 # 前缀与列表符号，再匹配标题
        stripped = re.sub(r"^\s{0,3}#{1,6}\s*", "", probe)
        if stripped != probe:
            probe = stripped
        stripped = re.sub(r"^\s{0,3}[-*+]\s+", "", probe)
        hit = None
        for pat in _HEADING_PATTERNS:
            m = pat.match(probe)
            if m:
                hit = (m.group(1) if m.groups() and m.group(1) else probe.strip())
                break
        if hit and len(probe.strip()) <= 90:
            if buf:
                cur["text"] = "\n".join(buf).strip()
                if cur["text"]:
                    sections.append(cur)
            cur = {"heading": hit.strip(), "text": "", "line": i}
            buf = []
        else:
            buf.append(ln)
    if buf:
        cur["text"] = "\n".join(buf).strip()
        if cur["text"]:
            sections.append(cur)
    return sections


_CAPTION_RE = re.compile(
    r"^\s*((?:Fig(?:ure)?\.?|图|Table|表)\s*[0-9]+[A-Za-z]?)\s*[\.:：|]?\s*(.{0,300})$",
    re.I,
)


def extract_figures(text: str) -> tuple[list[FigureRef], list[FigureRef]]:
    """抽取图/表编号与图注（逐字保留）。

    图注常跨行（Fig. 3 往往占 2~3 行），所以命中标题行后**继续吸收后续非空行**，
    直到遇到下一个图注、章节标题或已收满 360 字。只拼接原文，不改写。
    """
    figs: list[FigureRef] = []
    tabs: list[FigureRef] = []
    seen: set[str] = set()
    lines = text.splitlines()
    for i, ln in enumerate(lines, start=1):
        s = ln.strip()
        if not s or len(s) > 320:
            continue
        m = _CAPTION_RE.match(s)
        if not m:
            continue
        label = m.group(1).strip()
        caption = m.group(2).strip()
        key = label.lower().replace(" ", "")
        if key in seen:
            continue
        seen.add(key)

        # 吸收续行
        cont = []
        for j in range(i, min(i + 4, len(lines))):
            nxt = lines[j].strip()
            if not nxt:
                break
            if _CAPTION_RE.match(nxt) or any(p.match(nxt) for p in _HEADING_PATTERNS):
                break
            cont.append(nxt)
        if cont:
            caption = (caption + " " + " ".join(cont)).strip()
        caption = caption[:360]

        kind = "table" if re.match(r"^(table|表)", label, re.I) else "figure"
        is_schematic = bool(re.search(
            r"(schematic|diagram|workflow|overview|framework|illustration|示意图|流程|框架|概览)",
            caption, re.I))
        ref = FigureRef(label=label, caption=caption, locator=f"L{i}", kind=kind,
                        is_schematic=is_schematic)
        (tabs if kind == "table" else figs).append(ref)
    return figs, tabs


_NUM_RE = re.compile(r"[-+]?\d[\d,]*\.?\d*(?:\s*[eE][-+]?\d+)?\s*%?")
_UNIT_RE = re.compile(r"\b(mg|g|kg|ml|mL|L|M|mM|µM|μm|um|nm|mm|cm|m|s|ms|ns|min|h|Hz|kHz|MHz|"
                      r"eV|keV|MeV|K|°C|Pa|kPa|MPa|GPa|bar|atm|mol|mmol|µmol|mA|A|V|mV|W|kW|"
                      r"J|kJ|d|rpm|Da|kDa|x|×)\b")


def extract_numbers(sentence: str) -> list[str]:
    """逐字抽取句子里的数字串，用于"未按印象取整"的自查。"""
    return [m.group(0).strip() for m in _NUM_RE.finditer(sentence)]


def pick_sentences(text: str, keywords: list[str], limit: int = 40) -> list[dict]:
    """按关键词找句子，返回原始句子 + 行号。**不改写句子**。"""
    out = []
    for i, raw in enumerate(text.splitlines(), start=1):
        for sent in re.split(r"(?<=[.!?。！？])\s+", raw):
            s = sent.strip()
            if len(s) < 12:
                continue
            low = s.lower()
            score = sum(1 for k in keywords if k.lower() in low)
            if score:
                out.append({"sentence": s, "line": i, "score": score})
    out.sort(key=lambda x: (-x["score"], x["line"]))
    return out[:limit]


# ---------------------------------------------------------------- 入口

def load_paper(path: str | Path | None) -> Paper:
    """读一份论文材料。失败抛 SourceError（上层写 status=failed）。"""
    if not path:
        raise SourceError("case.json 未给出论文/材料路径 (paper_path / source 为空)")
    p = Path(path)
    if not p.is_file():
        raise SourceError(f"论文/材料文件不存在: {p}")

    suffix = p.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"JSON 论文包解析失败: {exc}") from exc
        if not isinstance(data, dict):
            raise SourceError("JSON 论文包顶层不是对象")
        return _paper_from_json(data, str(p))

    if suffix == ".pdf":
        text, status = _read_pdf_text(p)
        paper = Paper(source_path=str(p), source_type="pdf", text_extraction=status)
        if status != "ok":
            paper.warnings.append(
                "PDF 文本层不可用（可能为扫描件/加密/无文本抽取后端）："
                "未抽取正文；请改用 OCR 或提供文本版材料。")
            return paper
        paper.raw_text = text
        _fill_structure(paper)
        return paper

    if suffix == ".docx":
        try:
            text = _read_docx_text(p)
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"docx 读取失败: {exc}") from exc
        paper = Paper(source_path=str(p), source_type="docx")
        paper.raw_text = text
        _fill_structure(paper)
        return paper

    # 文本类
    if suffix in (".txt", ".md", ".markdown", ".tex", ""):
        for enc in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
            try:
                text = p.read_text(encoding=enc)
                paper = Paper(source_path=str(p), source_type=f"text/{enc}")
                paper.raw_text = text
                if not text.strip():
                    paper.text_extraction = "unavailable"
                    paper.warnings.append("材料文件为空（0 字符）")
                    return paper
                _fill_structure(paper)
                return paper
            except UnicodeDecodeError:
                continue
            except OSError as exc:
                raise SourceError(f"材料文件读取失败: {exc}") from exc
        raise SourceError(f"材料文件编码无法识别（试过 utf-8/gbk/latin-1）: {p}")

    raise SourceError(f"不支持的材料类型: {suffix}（支持 .txt/.md/.pdf/.docx/.json）")


def _fill_structure(paper: Paper) -> None:
    text = paper.raw_text
    paper.sections = split_sections(text)
    figs, tabs = extract_figures(text)
    paper.figures, paper.tables = figs, tabs
    # 标题：优先 markdown 一级标题，其次第一行非空
    for ln in text.splitlines()[:40]:
        s = ln.strip()
        if s.startswith("# "):
            paper.title = s[2:].strip()
            break
    if not paper.title:
        for ln in text.splitlines()[:15]:
            s = ln.strip()
            if s and len(s) <= 200:
                paper.title = s
                break
    # 摘要
    for sec in paper.sections:
        if sec["heading"].lower().startswith(("abstract", "摘要")):
            paper.abstract = sec["text"]
            break
    if not paper.abstract:
        m = re.search(r"(?is)\babstract\b[\s:：\-]*(.{80,2000}?)(?:\n\s*\n|\b1\s+introduction\b)",
                      text)
        if m:
            paper.abstract = m.group(1).strip()
