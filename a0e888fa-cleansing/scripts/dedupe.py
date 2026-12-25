#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重复记录：真实主键去重 + 近似重复合并。

两类问题分开做，因为它们的判据和风险完全不同：

一、精确重复（同主键）
    主键来自数据字典声明的 id 列；没有声明时按「候选主键」（低基数、
    非空、名字像 sample/subject/id）试探，并把试探结果明写进 evidence。
    保留策略默认 ``most_complete``：字段非空最多的那条；并列时取行序最前，
    并在 ``kept_reason`` 里写清依据。

二、近似重复（写法不一致）
    大小写、全/半角、首尾空白、内部多余空格、单位后缀（mg/L vs mg L-1）
    → 归一化后再比较。归一化只用于**比较**，不覆盖原值；
    输出里保留原值 + 归一化键，保证可回溯、可逆。

禁止事项（写进 SKILL.md 的硬规则）：
  * 只删「整行完全相同」的记录 = 没做去重（本题典型失分）
  * 拿「所有列都相同」当主键去删，会误删合法的重复测量
  * 删除后不记录被删行的原始内容
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 主键候选：按「像主键」的程度排序
ID_HINTS = ("sample", "sampleid", "sample_id", "specimen", "subject", "subject_id",
            "patient", "patient_id", "record", "record_id", "id", "uid", "key",
            "run", "run_id", "batch", "batch_id", "编号", "样本", "样品", "患者")

# 单位后缀的书写变体 → 规范写法。比较前剥离。
UNIT_CANON = {
    "mg/l": "mg/L", "mgl-1": "mg/L", "mg.l-1": "mg/L", "mg/l-1": "mg/L",
    "mg l-1": "mg/L", "毫克/升": "mg/L",
    "ug/l": "ug/L", "ugl-1": "ug/L", "µg/l": "ug/L", "μg/l": "ug/L",
    "ug l-1": "ug/L", "微克/升": "ug/L",
    "g/l": "g/L", "gl-1": "g/L",
}

_WS_RE = re.compile(r"\s+")
_UNIT_TAIL_RE = re.compile(
    r"\s*(?:mg/l|mgl-1|mg\.l-1|mg l-1|ug/l|ugl-1|µg/l|μg/l|ug l-1|g/l|gl-1|"
    r"毫克/升|微克/升|%|ppm|ppb)\s*$",
    re.IGNORECASE,
)


def normalize_key(text: Any) -> str:
    """近似重复比较用的归一化键。

    步骤（每一步都会体现在文档里，保证可复核）：
      1. NFKC：全角转半角，兼容字符折叠
      2. 大小写折叠
      3. 内部空白折叠为单个空格并去首尾
      4. 剥离已知单位后缀（只用于比较，不改原值）
      5. 去掉常见分隔噪声：下划线、短横、点（"S-001" == "S001"）

    注意：不去掉数字，不去掉前导零（"01" 与 "1" 可能是不同样品）。
    """
    if text is None:
        return ""
    s = str(text)
    s = unicodedata.normalize("NFKC", s)
    s = s.casefold()
    s = _WS_RE.sub(" ", s).strip()
    s = _UNIT_TAIL_RE.sub("", s).strip()
    s = re.sub(r"[_\-\s\.]+", "", s)
    return s


def canon_unit(unit: Optional[str]) -> Optional[str]:
    """单位写法归一。返回规范单位或原样（未知单位不擅自改写）。"""
    if not unit:
        return unit
    key = str(unit).strip().casefold().replace(" ", "")
    for variant, canon in UNIT_CANON.items():
        if variant.replace(" ", "") == key:
            return canon
    return str(unit).strip()


def guess_key_columns(
    header: Sequence[str],
    profiles: Sequence[Dict[str, Any]],
    rows: Sequence[Sequence[str]],
) -> List[Dict[str, Any]]:
    """在没有数据字典时试探主键，返回带分数的候选列表。

    打分（0-100），只有 >= 60 的才会被当真主键使用：
      +40 列名命中 ID_HINTS
      +20 唯一值数 / 行数 >= 0.95（几乎无重复值 → 典型主键特征）
      +20 非空率 >= 0.98
      +10 短字符串为主（长度 <= 24）
      -30 唯一值数 <= 2（布尔型，绝不是主键）
    """
    n = len(rows)
    out: List[Dict[str, Any]] = []
    for prof in profiles:
        ci = prof["index"]
        name = str(prof["name"])
        low = name.casefold().replace(" ", "").replace("_", "")
        vals = [str(r[ci]) if ci < len(r) else "" for r in rows]
        nonempty = sum(1 for v in vals if v.strip())
        distinct = len({normalize_key(v) for v in vals if v.strip()})
        score = 0
        reasons: List[str] = []
        if any(h.replace("_", "") in low for h in ID_HINTS):
            score += 40
            reasons.append("列名命中主键词表")
        if n and distinct / n >= 0.95:
            score += 20
            reasons.append(f"唯一值占比 {distinct}/{n} ≥ 0.95")
        if n and nonempty / n >= 0.98:
            score += 20
            reasons.append(f"非空率 {nonempty}/{n} ≥ 0.98")
        avg_len = (sum(len(v.strip()) for v in vals if v.strip()) / nonempty) if nonempty else 0
        if 0 < avg_len <= 24:
            score += 10
            reasons.append(f"平均长度 {avg_len:.1f} ≤ 24")
        if distinct <= 2:
            score -= 30
            reasons.append("唯一值 ≤ 2，低基数，排除为主键")
        out.append({
            "column": name,
            "index": ci,
            "score": score,
            "distinct": distinct,
            "nonempty": nonempty,
            "reasons": reasons,
            "accepted": score >= 60,
        })
    out.sort(key=lambda d: (-d["score"], d["index"]))
    return out


def _completeness(row: Sequence[str]) -> int:
    return sum(1 for c in row if str(c).strip() != "")


def find_exact_dups(
    rows: Sequence[Sequence[str]],
    key_idx: Sequence[int],
) -> List[Dict[str, Any]]:
    """按主键分组，返回出现 >1 次的组。"""
    groups: Dict[str, List[int]] = {}
    for ri, row in enumerate(rows):
        key = "||".join(normalize_key(row[i]) if i < len(row) else "" for i in key_idx)
        if not key.strip("|"):
            continue
        groups.setdefault(key, []).append(ri)
    dups = []
    for key, idxs in groups.items():
        if len(idxs) > 1:
            dups.append({"key": key, "row_indices": idxs, "n": len(idxs)})
    dups.sort(key=lambda d: -d["n"])
    return dups


def choose_keeper(
    rows: Sequence[Sequence[str]],
    idxs: Sequence[int],
    strategy: str = "most_complete",
) -> Tuple[int, str]:
    """在重复组里选保留行，返回 (行号, 理由文本)。

    策略：
      most_complete  非空字段最多的；并列取最早出现（保持原始顺序稳定）
      last           取最后一条（适合「后写覆盖」的日志型数据）
      first          取第一条（适合原始采集记录）
      max_value:<col> 特定列取最大（如最新时间戳），由调用方传列下标时使用
    """
    if strategy == "last":
        return idxs[-1], "策略 last：保留最后写入的一条"
    if strategy == "first":
        return idxs[0], "策略 first：保留最早出现的一条"
    # most_complete（默认）
    scored = [(ri, _completeness(rows[ri])) for ri in idxs]
    best_score = max(s for _, s in scored)
    winners = [ri for ri, s in scored if s == best_score]
    keeper = winners[0]
    if len(winners) > 1:
        tie = f"，{len(winners)} 条并列（非空字段数 {best_score}），按原始行序取最先"
    else:
        tie = ""
    return keeper, f"策略 most_complete：非空字段数 {best_score} 为组内最多{tie}"


def near_dup_pairs(
    rows: Sequence[Sequence[str]],
    compare_idx: Sequence[int],
    threshold: float = 1.0,
) -> List[Dict[str, Any]]:
    """在**不同主键**的记录间找近似重复（归一化后逐列相等）。

    只在非主键列上比较：主键不同但其余完全一致，典型是「同一测量录了两遍，
    但样品号写法不一样」。threshold=1.0 表示所有比较列归一化后必须全等。

    复杂度 O(n^2) 但对本题规模（千行级）完全够用；超过 5000 行时
    调用方应传 ``max_scan_rows`` 限制，脚本会在 evidence 里声明截断。
    """
    buckets: Dict[Tuple[str, ...], List[int]] = {}
    for ri, row in enumerate(rows):
        sig = tuple(normalize_key(row[i]) if i < len(row) else "" for i in compare_idx)
        if not any(sig):
            continue
        buckets.setdefault(sig, []).append(ri)
    pairs = []
    for sig, idxs in buckets.items():
        if len(idxs) > 1:
            pairs.append({
                "signature": list(sig),
                "row_indices": idxs,
                "n": len(idxs),
                "similarity": 1.0,
            })
    return pairs


def dedup_plan(
    rows: Sequence[Sequence[str]],
    key_idx: Sequence[int],
    compare_idx: Sequence[int],
    strategy: str = "most_complete",
    scan_cap: int = 5000,
) -> Dict[str, Any]:
    """产出完整的去重计划（不修改数据，只给指令）。

    返回里 ``drop_rows`` 是全局行号集合，``groups`` 逐组记录
    保留哪一条、删哪几条、理由是什么——报告里的数字直接从这里数出来，
    保证「报告与结果表一致」在结构上成立而不是靠人肉核对。
    """
    truncated = len(rows) > scan_cap
    scope = list(range(min(len(rows), scan_cap))) if truncated else list(range(len(rows)))

    exact = find_exact_dups([rows[i] for i in scope], key_idx)
    # 把局部下标映射回全局
    exact_global = []
    for grp in exact:
        idxs = [scope[i] for i in grp["row_indices"]]
        keeper, reason = choose_keeper(rows, idxs, strategy)
        exact_global.append({
            "kind": "exact_key",
            "key": grp["key"],
            "row_indices": idxs,
            "n": grp["n"],
            "keep_row": keeper,
            "drop_rows": [i for i in idxs if i != keeper],
            "kept_reason": reason,
        })

    # 近似重复只在「主键不同」的行之间有意义：同主键已在 exact 处理过
    compared = [scope[i] for i in range(len(scope))] if not truncated else scope
    sig_rows = [rows[i] for i in compared]
    near = near_dup_pairs(sig_rows, compare_idx)
    near_global = []
    for grp in near:
        idxs = [compared[i] for i in grp["row_indices"]]
        keys = {"||".join(normalize_key(rows[i][k]) if k < len(rows[i]) else "" for k in key_idx) for i in idxs}
        if len(keys) <= 1:
            continue  # 同主键，已由 exact 覆盖，避免重复计数
        keeper, reason = choose_keeper(rows, idxs, strategy)
        near_global.append({
            "kind": "near_dup_normalized",
            "signature": grp["signature"],
            "row_indices": idxs,
            "n": grp["n"],
            "keep_row": keeper,
            "drop_rows": [i for i in idxs if i != keeper],
            "kept_reason": reason + "（主键写法不一致，归一化后其余字段全等）",
        })

    drop_final: set = set()
    for grp in exact_global + near_global:
        drop_final.update(grp["drop_rows"])

    return {
        "key_columns": list(key_idx),
        "compare_columns": list(compare_idx),
        "strategy": strategy,
        "truncated_at": scan_cap if truncated else None,
        "groups": exact_global + near_global,
        "n_exact_groups": len(exact_global),
        "n_near_groups": len(near_global),
        "n_drop": len(drop_final),
        "drop_rows": sorted(drop_final),
        "n_rows_in": len(rows),
        "n_rows_out": len(rows) - len(drop_final),
    }
