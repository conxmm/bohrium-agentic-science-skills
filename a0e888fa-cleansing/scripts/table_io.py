#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读入层：编码嗅探、分隔符判定、单元格分型。只读不判。

这一层的唯一目标是**如实重建原始表结构**，并把「表头那一行到底是表头还是数据」
「第 3 行是不是分隔线」「这个单元格是数字还是文本」这类判断记录下来，供
清洗层引用。任何"看起来像脏数据就顺手删掉"的行为都不在这里发生——
原始快照必须和清洗结果可比对。
"""
from __future__ import annotations

import codecs
import csv
import io
import math
import os
import re
from typing import Any, Dict, List, Optional, Tuple

# 编码嗅探优先级。
#  - utf-8-sig 放最前：中文 Excel 导出常带 BOM，若不先剥掉，第一列表头会带 \ufeff
#  - gb18030 是 GBK/GB2312 的超集，能覆盖简体中文表格里最常见的乱码来源
#  - cp1252 / latin-1 是最后兜底，latin-1 永不失败，所以一定放最后
ENCODING_ORDER = ("utf-8-sig", "utf-8", "gb18030", "big5", "cp1252", "latin-1")

# 分隔符候选。tab 优先于逗号：仪器导出常是 TSV 而引号处理很差。
DELIMITER_CANDIDATES = (",", "\t", ";", "|")

# 数字识别：允许 1,234.5 / 1.23e-4 / ±inf / 前后空白 / 全角减号
_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")

# 常见「缺失」的文本书面值 —— 注意：这里只做候选标注，最终四分型在 clean_fields.py
MISSING_LITERALS = {
    "", "na", "n/a", "nan", "null", "none", "nil", "missing", "md", "-", "--",
    "—", "?", "??", "待测", "未测", "未检测", "无", "空", "未填", "缺失",
}

# 常见「低于检出限」写法
BDL_LITERALS = {
    "bdl", "nd", "n.d.", "<lod", "< loq", "<loq", "<mdl", "below lod",
    "not detected", "notdetected", "低于检出限", "未检出", "痕量", "trace",
}


def sniff_encoding(raw: bytes) -> Tuple[str, List[str]]:
    """返回 (编码名, notes)。永不抛异常。"""
    notes: List[str] = []
    if raw.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", ["检测到 UTF-8 BOM，已剥离（否则首列名会带 \\ufeff）"]
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        enc = "utf-16"
        notes.append("检测到 UTF-16 BOM")
        return enc, notes

    # 严格 UTF-8 能解开就是 UTF-8，这是最强的信号
    try:
        raw.decode("utf-8")
        return "utf-8", notes
    except UnicodeDecodeError:
        pass

    # 非 UTF-8：用替换字符占比挑一个最干净的编码
    best_enc, best_bad = "latin-1", None
    for enc in ENCODING_ORDER:
        if enc == "utf-8-sig":
            continue
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        # 判据：解码后是否还残留 U+FFFD 或大量控制字符
        bad = text.count("\ufffd")
        ctrl = sum(1 for ch in text if ord(ch) < 32 and ch not in "\t\r\n")
        score = bad * 100 + ctrl
        if best_bad is None or score < best_bad:
            best_enc, best_bad = enc, score
        if score == 0:
            break
    notes.append(f"字节流不是合法 UTF-8，按替换字符评分选择 {best_enc}（异常分 {best_bad}）")
    return best_enc, notes


def decode_bytes(raw: bytes) -> Tuple[str, str, List[str]]:
    """解码整份文件，返回 (文本, 编码, notes)。latin-1 兜底保证不失败。"""
    enc, notes = sniff_encoding(raw)
    try:
        text = raw.decode(enc)
    except (UnicodeDecodeError, LookupError) as exc:
        notes.append(f"{enc} 解码失败（{exc.__class__.__name__}），降级 latin-1")
        text = raw.decode("latin-1", errors="replace")
        enc = "latin-1"
    if text.count("\ufffd"):
        notes.append(f"解码后仍含 {text.count(chr(0xFFFD))} 个替换字符，疑似不可恢复的字节损坏")
    return text, enc, notes


def _score_delimiter(text: str, delim: str, sample_lines: int = 40) -> float:
    """用「每行列数一致性」给分隔符打分。稳定多列 > 稳定单列。"""
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    except csv.Error:
        return -1.0
    rows = [r for r in rows if r and not _is_blank_row(r)][:sample_lines]
    if not rows:
        return -1.0
    counts = [len(r) for r in rows]
    mode = max(set(counts), key=counts.count)
    if mode <= 1:
        return 0.0
    consistency = counts.count(mode) / len(counts)
    return mode * consistency


def sniff_delimiter(text: str) -> Tuple[str, List[str]]:
    notes: List[str] = []
    best, best_score = ",", -1.0
    for delim in DELIMITER_CANDIDATES:
        score = _score_delimiter(text, delim)
        if score > best_score:
            best, best_score = delim, score
    label = {",": "逗号", "\t": "制表符", ";": "分号", "|": "竖线"}.get(best, repr(best))
    notes.append(f"分隔符判定为{label}（一致性得分 {best_score:.2f}）")
    if best_score <= 1.0:
        notes.append("未发现稳定多列结构，表可能只有一列或分隔符异常")
    return best, notes


def _is_blank_row(row: List[str]) -> bool:
    return all((c is None or str(c).strip() == "") for c in row)


def _looks_like_separator(line: str) -> bool:
    """识别 ---- / ==== / **** 这类装饰性分隔线（转录表里很常见）。"""
    s = line.strip()
    if len(s) < 3:
        return False
    stripped = s.replace("|", "").replace("+", "").replace(" ", "")
    if not stripped:
        return True
    return len(set(stripped)) <= 1 and stripped[0] in "-=*_#~"


def parse_numeric(cell: Any) -> Optional[float]:
    """尽最大努力把一个单元格解析为 float。

    支持：前后空白、千分位逗号、全角符号、科学计数法、Unicode 减号、
    常见单位后缀被**忽略但不静默丢弃**——调用方通过返回 None 区分失败。
    """
    if cell is None:
        return None
    if isinstance(cell, bool):
        return None
    if isinstance(cell, (int, float)):
        f = float(cell)
        return f if math.isfinite(f) else None
    s = str(cell).strip()
    if not s:
        return None
    # 全角 → 半角，Unicode 减号 → ASCII
    s = s.replace("\u2212", "-").replace("\uff0b", "+").replace("\uff0d", "-")
    s = s.replace("\u3000", " ").strip()
    # 去掉成对括号表示的负数（会计写法）
    neg_paren = s.startswith("(") and s.endswith(")")
    if neg_paren:
        s = s[1:-1].strip()
    s_no_units = s.replace(" ", "")
    if _THOUSANDS_RE.match(s_no_units):
        s_no_units = s_no_units.replace(",", "")
    if not _NUM_RE.match(s_no_units):
        return None
    try:
        val = float(s_no_units)
    except ValueError:
        return None
    if neg_paren:
        val = -val
    return val if math.isfinite(val) else None


def classify_cell(cell: Any) -> str:
    """单元格粗分型，供字段级推断使用。

    返回: empty | numeric | missing_literal | bdl_literal | text
    """
    if cell is None:
        return "empty"
    s = str(cell).strip()
    if s == "":
        return "empty"
    low = s.lower()
    if low in BDL_LITERALS or low.replace(" ", "") in BDL_LITERALS:
        return "bdl_literal"
    if low in MISSING_LITERALS:
        return "missing_literal"
    if parse_numeric(s) is not None:
        return "numeric"
    return "text"


def read_table(
    path: Optional[str] = None,
    inline: Optional[str] = None,
) -> Dict[str, Any]:
    """读表并返回结构化记录。永不抛异常。

    返回
    ----
    {
      "ok": bool, "path": str, "encoding": str, "delimiter": str,
      "header": [...], "rows": [[...]], "notes": [...], "errors": [...],
      "raw_sha256": str, "n_bytes": int, "dropped_lines": [...]
    }

    ``rows`` 是不含表头的原始数据行（已去掉全空行与装饰分隔线，
    被去掉的行完整记录在 ``dropped_lines`` 里，附行号，便于回查）。
    """
    out: Dict[str, Any] = {
        "ok": False, "path": path or "<inline>", "encoding": "", "delimiter": "",
        "header": [], "rows": [], "notes": [], "errors": [],
        "raw_sha256": "", "n_bytes": 0, "dropped_lines": [],
    }

    if inline is not None:
        raw_text = inline
        out["encoding"] = "utf-8"
        out["notes"].append("数据来自 case.json 内联表体")
        out["n_bytes"] = len(inline.encode("utf-8", errors="replace"))
        import hashlib
        out["raw_sha256"] = hashlib.sha256(inline.encode("utf-8", errors="replace")).hexdigest()
    else:
        if not path:
            out["errors"].append("read_table 既没有 path 也没有 inline")
            return out
        if not os.path.isfile(path):
            out["errors"].append(f"数据文件不存在: {path}")
            return out
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            out["errors"].append(f"数据文件读取失败: {exc.__class__.__name__}: {exc}")
            return out
        out["n_bytes"] = len(raw)
        import hashlib
        out["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        if not raw:
            out["errors"].append("数据文件为空（0 字节）")
            return out
        raw_text, enc, notes = decode_bytes(raw)
        out["encoding"] = enc
        out["notes"].extend(notes)

    if not raw_text or not raw_text.strip():
        out["errors"].append("数据表体为空白")
        return out

    delim, dnotes = sniff_delimiter(raw_text)
    out["delimiter"] = delim
    out["notes"].extend(dnotes)

    # 预处理：统一换行，逐行标记装饰线
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    parsed: List[Tuple[int, List[str]]] = []
    reader = csv.reader(iter(lines), delimiter=delim)
    try:
        for idx, row in enumerate(reader, start=1):
            if _is_blank_row(row):
                continue
            if len(row) == 1 and _looks_like_separator(row[0]):
                out["dropped_lines"].append({"line": idx, "reason": "decorative_separator", "content": row[0][:80]})
                continue
            parsed.append((idx, [c for c in row]))
    except csv.Error as exc:
        out["errors"].append(f"CSV 解析在第 {reader.line_num} 行失败: {exc}")
        if not parsed:
            return out

    if not parsed:
        out["errors"].append("数据表体解析后没有任何非空行")
        return out

    header_line, header = parsed[0]
    body = parsed[1:]

    # 表头判定：如果第一行绝大多数单元格是数值，说明没有表头
    numericish = sum(1 for c in header if classify_cell(c) == "numeric")
    has_header = not (len(header) >= 2 and numericish >= max(2, int(len(header) * 0.6)))
    if has_header:
        out["header"] = [str(c).strip() for c in header]
        out["notes"].append(f"第 {header_line} 行判定为表头（{len(header)} 列）")
    else:
        out["header"] = [f"col_{i+1}" for i in range(len(header))]
        body = [(header_line, header)] + body
        out["notes"].append(f"第 {header_line} 行更像数据行，自动生成列名 col_1..col_{len(header)}")

    # 列数对齐：以表头列为准；多出的记录，少出的补空并在 notes 记账
    ncol = len(out["header"])
    ragged = 0
    aligned: List[List[str]] = []
    for line_no, row in body:
        if len(row) != ncol:
            ragged += 1
            if ragged <= 5:
                out["notes"].append(f"第 {line_no} 行列数 {len(row)} != 表头 {ncol}，已截断/补空")
            if len(row) > ncol:
                row = row[:ncol]
            else:
                row = row + [""] * (ncol - len(row))
        aligned.append(["" if c is None else str(c) for c in row])
    if ragged:
        out["notes"].append(f"共 {ragged} 行列数与表头不一致")

    out["rows"] = aligned
    out["ok"] = True
    out["notes"].append(f"读入 {len(aligned)} 行 × {ncol} 列")
    if not aligned:
        out["errors"].append("只有表头没有数据行")
        out["ok"] = False
    return out


def column_profile(header: List[str], rows: List[List[str]]) -> List[Dict[str, Any]]:
    """逐列统计原始分型构成。清洗层的「分型」判断以此为基础。"""
    profiles: List[Dict[str, Any]] = []
    for ci, name in enumerate(header):
        counts = {"empty": 0, "numeric": 0, "missing_literal": 0, "bdl_literal": 0, "text": 0}
        samples: Dict[str, List[str]] = {}
        for row in rows:
            cell = row[ci] if ci < len(row) else ""
            kind = classify_cell(cell)
            counts[kind] += 1
            if kind in ("missing_literal", "bdl_literal", "text") and len(samples.get(kind, [])) < 5:
                samples.setdefault(kind, []).append(str(cell).strip()[:40])
        n = len(rows)
        numeric_like = counts["numeric"] + counts["empty"] + counts["missing_literal"] + counts["bdl_literal"]
        profiles.append({
            "name": name,
            "index": ci,
            "counts": counts,
            "n_rows": n,
            "numeric_share": (counts["numeric"] / n) if n else 0.0,
            "candidate_numeric": n > 0 and numeric_like / n >= 0.8 and counts["numeric"] > 0,
            "distinct": len({row[ci] if ci < len(row) else "" for row in rows}),
            "samples": samples,
        })
    return profiles
