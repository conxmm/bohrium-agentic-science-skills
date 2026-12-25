#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""label_rules —— 把"文字/符号/单位是否规范"拆成可枚举、可追溯的规则。

三条硬约束（对应题目要求）：

1. **案例给的对照表永远优先**：只要 case 提供了 ``correction_table`` / ``labels[].corrected``，
   就用它，内置规则不再插手（避免"自作聪明改掉作者原意"）。
2. **内置规则只做"缺陷修复"**，不做改写：错字替换、缺失符号补齐、单位写法规范化、
   全角半角统一。每条规则都有 id，命中就写进核对表（label checklist）的 ``basis``。
3. **绝不删减科学限定语**：所谓限定语 = 数字+单位、±误差、括号内条件（如 ``at 25 °C``、
   ``dry basis``、``n = 3``）、化学式角标。规则只替换字符形态，不删 token；
   另外有 ``qualifier_guard`` 独立核对"修正后是否丢了限定语"，丢了就报警。

对外接口：
    RuleEngine(unit_cfg)                 # 载入 templates/units_and_symbols.json
    engine.fix(text, case_table) -> dict # {text, hits[], notes[]}
    qualifier_tokens(text) -> set
    qualifier_guard(original, corrected) -> list[dict]
"""
from __future__ import annotations

import re
import unicodedata


# --------------------------------------------------------------------------- #
# 限定语抽取：用于"修正后不许丢内容"的独立核对
# --------------------------------------------------------------------------- #
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_UNIT_TOKEN_RE = re.compile(
    r"[°℃][CF]?"
    r"|[a-zA-ZμµΩ][a-zA-ZμµΩ]*"
    r"(?:[⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+|-?\d+)?"
    r"(?:\s*[/·]\s*[a-zA-ZμµΩ°][a-zA-Z0-9μµΩ⁻¹²³⁴°]*)*"
)
_PAREN_RE = re.compile(r"[（(][^（）()]{1,40}[)）]")
_PM_RE = re.compile(r"±\s*[\d.]+")
_COND_RE = re.compile(
    r"(?i)\b(?:at|under|in|on|with|without|dry basis|wet basis|ambient|"
    r"room temperature|STP|n\s*=\s*\d+)\b"
)
_CJK_COND_RE = re.compile(r"(?:常温|室温|标况|干基|湿基|条件下|±\s*[\d.]+)")
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻", "0123456789-")
_MICRO_ALIAS = {"u": "μ", "µ": "μ"}
_UNIT_ALIAS = {"ohm": "ω", "ohms": "ω", "degc": "°c", "kelvin": "k"}


def _canon_base(base: str) -> str:
    b = base.lower()
    if b in _UNIT_ALIAS:
        return _UNIT_ALIAS[b]
    if b.startswith("u") or b.startswith("µ"):
        return "μ" + b[1:]
    return b


def canon_components(unit: str, known: set[str] | None = None) -> list[str]:
    """把单位写法拆成 (基单位, 幂次) 分量列表，例如 ``m·s⁻¹`` → ['m^1', 's^-1']。

    比较时按**分量**比，而不是整串比：否则 ``m s-1``（两个 token）与
    ``m·s⁻¹``（一个 token）会被误判成不同单位。
    """
    if not unit:
        return []
    u = unicodedata.normalize("NFKC", unit).replace("µ", "μ").strip()
    u = u.translate(_SUPERSCRIPT)
    parts: list[str] = []
    for tok in re.split(r"[·/\s]+", u):
        if not tok:
            continue
        if tok in ("%", "‰", "°C", "°"):
            parts.append(tok)
            continue
        m = re.match(r"([°]?[a-zA-ZμΩ℃]+)(-?\d+)?$", tok)
        if not m:
            continue
        base, exp = _canon_base(m.group(1)), m.group(2)
        if known is not None and base not in known:
            continue
        e = -int(exp) if exp and exp.startswith("-") else int(exp or 1)
        parts.append(f"{base}^{e}")
    return parts


def canon_unit(unit: str, known: set[str] | None = None) -> str:
    """单位的整体维度签名（分量排序后拼接），用于展示与兼容旧调用。"""
    parts = canon_components(unit, known)
    return "·".join(sorted(parts))


def _known_units(cfg: dict | None) -> set[str] | None:
    if not cfg:
        return None
    units = (cfg.get("units") or {}).get("known")
    if not units:
        return None
    out = set()
    for u in units:
        for part in canon_components(u, None):
            base = part.rsplit("^", 1)[0]
            if base:
                out.add(base)
    return out or None


def qualifier_tokens(text: str, cfg: dict | None = None) -> dict[str, int]:
    """抽出"科学限定语"——这些 token 一旦在修正版里消失，就必须报警。

    只收**语义不变量**：数值、已知单位的维度签名、括号内容、统计/条件用语。
    纯排版差异（空格、连字符、µ/μ、上标写法、x 与 ×）在比较前已归一，不会误报。
    """
    if not text:
        return {}
    t = unicodedata.normalize("NFKC", text).replace("µ", "μ")
    t = t.replace("−", "-").replace("–", "-").replace("—", "-")
    known = _known_units(cfg)
    toks: dict[str, int] = {}

    def bump(key: str) -> None:
        toks[key] = toks.get(key, 0) + 1

    for m in _NUM_RE.finditer(t):
        bump("num=" + m.group(0))
    for m in _UNIT_TOKEN_RE.finditer(t):
        for part in canon_components(m.group(0), known):
            bump("unit=" + part)
    for m in _PM_RE.finditer(t):
        bump("pm=" + re.sub(r"\s+", "", m.group(0)))
    for m in _PAREN_RE.finditer(t):
        bump("paren=" + _norm(m.group(0)))
    for m in _COND_RE.finditer(t):
        bump("cond=" + _norm(m.group(0)))
    for m in _CJK_COND_RE.finditer(t):
        bump("cond=" + _norm(m.group(0)))
    return toks


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.replace("−", "-").replace("–", "-").replace("—", "-")
    s = re.sub(r"\s+", "", s)
    return s.lower()


def qualifier_guard(original: str, corrected: str,
                    cfg: dict | None = None) -> list[dict]:
    """返回 original 有、corrected 缺失的限定语（按出现次数比较）。

    语言切换场景由调用方跳过（中英互译必然改 token 形态），
    这里只用于"同语言修正"——那才是真可能被删掉限定语的地方。
    """
    orig = qualifier_tokens(original, cfg)
    corr = qualifier_tokens(corrected, cfg)
    lost: list[dict] = []
    for tok, n in orig.items():
        have = corr.get(tok, 0)
        if have < n:
            kind, _, val = tok.partition("=")
            lost.append({"token": val, "kind": kind, "expected": n, "found": have,
                         "why": "修正后文本中缺失该限定语（数值/单位/条件/括号内容）"})
    return lost


# --------------------------------------------------------------------------- #
# 规则引擎
# --------------------------------------------------------------------------- #
class RuleEngine:
    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        self.units = self.cfg.get("units") or {}
        self.symbols = self.cfg.get("symbols") or {}
        self.rules = [r for r in (self.cfg.get("rules") or []) if r.get("enabled", True)]

    # ---------------- 内置规则 ----------------
    def builtin_fix(self, text: str) -> tuple[str, list[dict], list[dict]]:
        """按规则顺序套用。返回 (新文本, 命中列表, 备注列表)。"""
        hits: list[dict] = []
        notes: list[dict] = []
        out = text or ""

        for rule in self.rules:
            kind = rule.get("kind")
            rid = rule.get("id")
            before = out
            try:
                if kind == "literal":
                    for bad, good in (rule.get("map") or {}).items():
                        if bad in out:
                            out = out.replace(bad, good)
                elif kind == "regex":
                    for item in rule.get("patterns") or []:
                        flags = item.get("flags") or 0
                        pat = re.compile(item["find"], flags) if flags else re.compile(item["find"])
                        repl = item["replace"]
                        if pat.search(out):
                            out = pat.sub(repl, out)
                elif kind == "unit_symbol":
                    out, sub_hits = self._unit_symbol_fix(out, rule)
                    if sub_hits:
                        notes.extend(sub_hits)
                elif kind == "unit_spacing":
                    out = self._unit_spacing(out, rule)
                elif kind == "char_map":
                    out = self._char_map(out, rule)
                elif kind == "nfkc":
                    if rule.get("apply_nfkc", True):
                        out = unicodedata.normalize("NFKC", out)
                else:
                    notes.append({"rule": rid, "why": f"未知规则类型 {kind}，已跳过"})
                    continue
            except (re.error, TypeError, KeyError) as exc:
                notes.append({"rule": rid, "why": f"规则执行失败已跳过：{type(exc).__name__}: {exc}"})
                continue
            if out != before:
                hits.append({"rule": rid, "why": rule.get("why") or rid,
                             "before": before, "after": out})

        # 收尾：连续空格、首尾空白
        squeezed = re.sub(r"[ \t]{2,}", " ", out).strip()
        if squeezed != out:
            hits.append({"rule": "normalize_whitespace",
                         "why": "合并多余空格", "before": out, "after": squeezed})
            out = squeezed
        return out, hits, notes

    def _unit_symbol_fix(self, text: str, rule: dict):
        """把 ASCII 近似写法改成规范科学符号（μ、Ω、±、°C、×、⁻¹…）。"""
        hits = []
        for item in rule.get("patterns") or []:
            pat = re.compile(item["find"])
            good = item["replace"]
            if pat.search(text):
                text = pat.sub(good, text)
                hits.append({"rule": rule.get("id"), "detail": item.get("note", ""),
                             "target": item.get("find", "")})
        return text, hits

    def _char_map(self, text: str, rule: dict) -> str:
        """全角字母数字 → 半角（保留中文全角标点），以及 ^n → 上标。"""
        out = text
        if rule.get("map_fullwidth_alnum"):
            table = {}
            for code in range(0xFF10, 0xFF1A):      # ０-９
                table[code] = code - 0xFF10 + ord("0")
            for code in range(0xFF21, 0xFF3B):      # Ａ-Ｚ
                table[code] = code - 0xFF21 + ord("A")
            for code in range(0xFF41, 0xFF5B):      # ａ-ｚ
                table[code] = code - 0xFF41 + ord("a")
            out = out.translate(table)
        for item in rule.get("regex_map") or []:
            try:
                pat = re.compile(item["find"])
            except re.error:
                continue
            repl = item["replace"]
            if "⁻\\1" in repl:
                # 把 ^-N / ^N 变成真正的上标字符
                def sub(m):
                    digits = m.group(1)
                    sup = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
                    return digits.translate(sup)
                out = pat.sub(sub, out)
            else:
                out = pat.sub(repl, out)
        return out

    def _unit_spacing(self, text: str, rule: dict) -> str:
        """数值与单位之间加空格（% 与 ° 除外），符合 SI/ISO 80000 习惯。"""
        no_space = set(self.units.get("no_space_before") or ["%", "‰", "°", "′", "″"])
        # 数字紧跟单位 -> 加空格
        def repl(m):
            num, unit = m.group(1), m.group(2)
            if unit[0] in no_space:
                return f"{num}{unit}"
            return f"{num} {unit}"
        pattern = rule.get("pattern") or r"(?<![\w.])(\d+(?:\.\d+)?)([a-zA-ZμµΩ°‰%][a-zA-ZμµΩ°0-9⁻¹²³⁴/·]*)"
        if rule.get("emphasis"):
            # 仅对已知单位生效，避免误改 "Figure2" 这类文本
            known = "|".join(sorted(map(re.escape, self.units.get("known") or []), key=len,
                                    reverse=True))
            pattern = (rf"(?<![\w.])(\d+(?:\.\d+)?)((?:{known})"
                       rf"(?:\s*[·/]\s*(?:{known}))*(?:\s*[⁻⁰¹²³⁴⁵⁶⁷⁸⁹]{{1,3}})?)")
        return re.sub(pattern, repl, text)

    # ---------------- 对外：修一条标签 ----------------
    def fix(self, text: str, case_entry: dict | None = None,
            allow_builtin: bool = True) -> dict:
        """修一条标签。

        ``case_entry`` 若给了 ``corrected``，直接采用并记录 basis=case_table，
        内置规则一律不参与——案例给的对照表优先级最高。
        """
        original = text or ""
        if case_entry and case_entry.get("corrected") is not None:
            corrected = str(case_entry["corrected"])
            hits = []
            if corrected != original:
                hits.append({"rule": "case_correction_table",
                             "why": case_entry.get("reason") or "案例给定的修正表",
                             "before": original, "after": corrected})
            return {
                "original": original, "corrected": corrected,
                "basis": "case_table", "hits": hits, "notes": [],
                "changed": corrected != original,
            }
        if not allow_builtin:
            return {"original": original, "corrected": original, "basis": "preserved",
                    "hits": [], "notes": [], "changed": False}
        corrected, hits, notes = self.builtin_fix(original)
        return {
            "original": original, "corrected": corrected,
            "basis": "builtin_rules" if hits else "already_correct",
            "hits": hits, "notes": notes, "changed": corrected != original,
        }


# --------------------------------------------------------------------------- #
# 单位/符号一致性检查（写进核对表，作为"依据"）
# --------------------------------------------------------------------------- #
def detect_defects(text: str, cfg: dict) -> list[str]:
    """不修改文本，只报告"这条标签存在哪些类型的缺陷"，用于 checklist 的 defect 列。"""
    out: list[str] = []
    if not text:
        return out
    for item in cfg.get("defect_probes") or []:
        try:
            if re.search(item["find"], text):
                out.append(item["label"])
        except re.error:
            continue
    return out
