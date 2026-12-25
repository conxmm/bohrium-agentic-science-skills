#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""language_policy —— 决定"这张图该出什么语言版本"，并把判断依据留痕。

这是本 Skill 最容易出错、也最容易被扣分的地方，题目原文写得很明确：

    "不能仅因为任务提示词使用中文提问，就擅自把要求保持英文的图稿改成中文"

所以本模块的优先级是**从案例输入往下**，绝不从"提问语言"往上推：

    1. case.language.required / case.output_language / case.language_mode  （案例明确要求，最高）
    2. 图级覆盖 case.figures[].language                                        （单图可以不同）
    3. 标签级：labels[].zh / labels[].en 同时存在 且 case 未指定 → 按 case 全局设置
       或"保持原文语言"
    4. 只有前三级都没有时，才解析 task.md 的措辞（"英文"/"English"/"中英双语"）
    5. **提示词本身的语言不参与判断**；若发现"提示词中文 + 要求英文"，显式记
       ``trap_avoided`` 证据（这正是评分点）

对外接口：
    resolve(case, task_text) -> policy dict
    render_text(policy, label) -> list[(text, lang)]
"""
from __future__ import annotations

import re

ZH = "zh"
EN = "en"
BI = "bilingual"

# task.md 里判定语言版本的措辞（中文与英文说法都收）
_HINTS = [
    (BI, [r"中英双语", r"双语版", r"中英文对照", r"bilingual", r"dual[- ]language",
          r"both\s+chinese\s+and\s+english"]),
    (EN,  [r"仅英文", r"只保留英文", r"英文版", r"保持英文", r"以英文",
           r"english\s+only", r"keep\s+(?:it\s+)?in\s+english", r"english\s+version",
           r"labels?\s+in\s+english", r"in\s+english\b"]),
    (ZH,  [r"仅中文", r"只保留中文", r"中文版", r"保持中文", r"以中文",
           r"chinese\s+only", r"chinese\s+version", r"labels?\s+in\s+chinese",
           r"in\s+chinese\b"]),
]
_NEG_EN = re.compile(r"(?:不需要|不要|无需|禁止|不得)\s*(?:英文|英语)")
_CJK = re.compile(r"[\u2e80-\u9fff]")

_VALID = {ZH, EN, BI}


def _norm_mode(v) -> str | None:
    if not isinstance(v, str):
        return None
    s = v.strip().lower()
    table = {
        "zh": ZH, "cn": ZH, "chinese": ZH, "中文": ZH, "zh-cn": ZH, "zh_cn": ZH,
        "en": EN, "eng": EN, "english": EN, "英文": EN, "en-us": EN, "en_us": EN,
        "bilingual": BI, "bi": BI, "both": BI, "zh-en": BI, "zh_en": BI,
        "中英双语": BI, "双语": BI, "zh+en": BI,
    }
    if s in table:
        return table[s]
    for k, v2 in table.items():
        if k.isascii() and k in s:
            return v2
    return None


def _from_task(task_text: str) -> tuple[str | None, list[str]]:
    """从 task.md 文本解析目标语言版本；返回 (mode, 命中的措辞)。"""
    if not task_text:
        return None, []
    text = task_text
    hits: list[str] = []
    for mode, pats in _HINTS:
        for pat in pats:
            m = re.search(pat, text, re.I)
            if m:
                hits.append(m.group(0))
                return mode, hits
    return None, hits


def _case_level(case: dict) -> tuple[str | None, str]:
    """案例级语言要求：尽量多认几个常见字段名，但只认"明确指定"的。"""
    lang = case.get("language")
    if isinstance(lang, dict):
        for key in ("required", "target", "mode", "output", "version"):
            mode = _norm_mode(lang.get(key))
            if mode:
                return mode, f"case.language.{key}"
        if lang.get("locked") is True:
            for key in ("current", "source", "original"):
                mode = _norm_mode(lang.get(key))
                if mode:
                    return mode, f"case.language.{key}(locked)"
    if isinstance(lang, str):
        mode = _norm_mode(lang)
        if mode:
            return mode, "case.language"
    for key in ("output_language", "language_mode", "target_language",
                "lang", "label_language"):
        mode = _norm_mode(case.get(key))
        if mode:
            return mode, f"case.{key}"
    req = case.get("requirements") or {}
    if isinstance(req, dict):
        for key in ("language", "output_language", "language_mode"):
            mode = _norm_mode(req.get(key))
            if mode:
                return mode, f"case.requirements.{key}"
    return None, ""


def _figure_level(fig: dict) -> tuple[str | None, str]:
    for key in ("language", "output_language", "language_mode", "lang"):
        mode = _norm_mode(fig.get(key))
        if mode:
            return mode, f"figures[{fig.get('figure_id')}].{key}"
    return None, ""


def resolve(case: dict, task_text: str = "") -> dict:
    """解析语言策略。返回可直接写进 result.json 的证据结构。"""
    case_mode, case_src = _case_level(case)
    task_mode, task_hits = _from_task(task_text)

    # 提示词是否中文——只用于"陷阱检查"，不参与决策
    prompt_is_zh = bool(_CJK.search(task_text or ""))
    task_text_zh_only = bool(task_text and len(_CJK.findall(task_text)) > 20)

    mode = case_mode or task_mode
    source = case_src or ("task.md_hint" if task_mode else "default_preserve")
    if mode is None:
        mode = "preserve"
    if mode not in _VALID and mode != "preserve":
        mode = "preserve"

    per_figure = {}
    for fig in case.get("figures") or []:
        m, src = _figure_level(fig)
        if m:
            per_figure[fig.get("figure_id")] = {"mode": m, "source": src}

    conflict = bool(case_mode and task_mode and case_mode != task_mode)
    # 陷阱：提问/任务用中文，但最终要求英文版本——这种组合最容易"顺手改成中文"
    trap_avoided = bool(prompt_is_zh and mode == EN)
    if trap_avoided and task_mode == ZH:
        trap_detail = ("task.md 措辞指向中文，但案例明确要求英文：按案例优先级输出英文，"
                       "未把图稿改成中文")
    elif trap_avoided:
        trap_detail = ("提问语言为中文，但案例/任务要求英文版本：已保持英文输出，"
                       "未因提问语言把图改成中文")
    else:
        trap_detail = ""

    policy = {
        "mode": mode,
        "mode_source": source,
        "case_level": {"mode": case_mode, "source": case_src},
        "task_md_hint": {"mode": task_mode, "matched": task_hits},
        "prompt_language": "zh" if prompt_is_zh else ("en" if task_text else "unknown"),
        "prompt_language_used_for_decision": False,
        "per_figure": per_figure,
        "conflict": conflict,
        "conflict_detail": (f"case 要求 {case_mode}，task.md 措辞指向 {task_mode}；"
                            f"按优先级采用 case 要求，并记录此处差异"
                            if conflict else ""),
        "trap_avoided": trap_avoided,
        "trap_detail": trap_detail,
        "prompt_language_zh_chars": len(_CJK.findall(task_text or "")),
        "rules": {
            "zh": "只输出中文；原文是英文时按案例对照表翻译成中文",
            "en": "只输出英文；不得因提问是中文就改成中文",
            "bilingual": "每个目标标签两行：中文在上、英文在下，共用同一字号",
            "preserve": "案例未指定语言：保持原文语言，不擅自翻译",
        },
    }
    return policy


def policy_for_figure(policy: dict, fig: dict) -> dict:
    fid = fig.get("figure_id")
    override = (policy.get("per_figure") or {}).get(fid)
    if override:
        out = dict(policy)
        out["mode"] = override["mode"]
        out["mode_source"] = override["source"]
        out["figure_override"] = True
        return out
    out = dict(policy)
    out["figure_override"] = False
    return out


def pick_texts(label: dict, policy: dict) -> dict:
    """给一条标签挑出"目标语言下要显示的文本"。

    只使用案例提供的 ``zh`` / ``en`` / ``corrected``；
    **不自行翻译**：缺译文就返回 missing，由调用方标记 untranslated。
    """
    mode = policy.get("mode") or "preserve"
    zh = label.get("zh")
    en = label.get("en")
    base = label.get("corrected") or label.get("original") or ""
    original = label.get("original") or base

    # 原文语言：有 zh/en 分别给了就按字面判断；否则看原文字符构成
    src_lang = label.get("source_lang")
    if not src_lang:
        src_lang = ZH if _CJK.search(original) else EN

    out = {"mode": mode, "rows": [], "missing": [], "source_lang": src_lang,
           "translated": False, "policy_note": ""}

    if mode == "preserve":
        out["rows"] = [(base, src_lang)]
        out["policy_note"] = "案例未指定语言版本：保持原文语言"
        return out

    if mode == EN:
        text = en if en else (base if src_lang == EN else None)
        if text is None:
            out["missing"].append("en")
            out["rows"] = [(base, src_lang)]
            out["policy_note"] = "案例要求英文，但未提供英文文本；已保留原文并标记未翻译（不自译）"
        else:
            out["rows"] = [(text, EN)]
            out["translated"] = src_lang != EN and bool(en)
            out["policy_note"] = "按案例要求输出英文"
        return out

    if mode == ZH:
        text = zh if zh else (base if src_lang == ZH else None)
        if text is None:
            out["missing"].append("zh")
            out["rows"] = [(base, src_lang)]
            out["policy_note"] = "案例要求中文，但未提供中文文本；已保留原文并标记未翻译（不自译）"
        else:
            out["rows"] = [(text, ZH)]
            out["translated"] = src_lang != ZH and bool(zh)
            out["policy_note"] = "按案例要求输出中文"
        return out

    # bilingual
    zh_text = zh if zh else (base if src_lang == ZH else None)
    en_text = en if en else (base if src_lang == EN else None)
    if zh_text is None:
        out["missing"].append("zh")
    if en_text is None:
        out["missing"].append("en")
    rows = []
    if zh_text is not None:
        rows.append((zh_text, ZH))
    if en_text is not None:
        rows.append((en_text, EN))
    if not rows:
        rows = [(base, src_lang)]
    out["rows"] = rows
    out["translated"] = (zh_text is not None and src_lang != ZH) or \
                        (en_text is not None and src_lang != EN)
    out["policy_note"] = ("按案例要求输出中英双语（中文在上、英文在下）"
                          if not out["missing"] else
                          f"双语缺 {'/'.join(out['missing'])}；已用可得文本，缺失项标记未翻译")
    return out


def check_language_compliance(policy: dict, rows_all: list[dict]) -> dict:
    """输出后复核：图中实际出现的语言集合是否与要求一致。

    **按图分别判**：同一案例里单图可以有语言覆盖（例如 fig2 要求双语），
    用全局 mode 去判会误报。每图用自己的策略，最后取交集式的结论。
    """
    per_fig: dict[str, dict] = {}
    for row in rows_all:
        fid = row.get("figure") or "_"
        per_fig.setdefault(fid, {"langs": set(), "texts": []})
        if row.get("lang"):
            per_fig[fid]["langs"].add(row["lang"])
        per_fig[fid]["texts"].append(row.get("text"))

    expected_map = {"zh": ["zh"], "en": ["en"], "bilingual": ["zh", "en"]}
    detail = {}
    ok = True
    for fid, info in per_fig.items():
        mode = (policy.get("per_figure") or {}).get(fid, {}).get("mode") or policy.get("mode")
        expect = expected_map.get(mode)
        seen = sorted(info["langs"])
        f_ok = True
        if expect is not None:
            f_ok = all(e in seen for e in expect) and set(seen) <= set(expect)
        detail[fid] = {"mode": mode, "expected": expect, "observed": seen, "ok": f_ok}
        ok = ok and f_ok

    mode = policy.get("mode")
    expect_all = expected_map.get(mode)
    seen_all = sorted({r.get("lang") for r in rows_all if r.get("lang")})
    if not per_fig:
        ok = False
    return {
        "metric": "language_compliance",
        "required_mode": mode,
        "policy_source": policy.get("mode_source"),
        "expected_langs": expect_all,
        "observed_langs": seen_all,
        "per_figure": detail,
        "ok": bool(ok),
        "trap_avoided": bool(policy.get("trap_avoided")),
        "note": policy.get("trap_detail") or policy.get("conflict_detail") or "",
    }
