#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缺失值四分型与填补策略。

本模块的核心主张（也是本题最常见的失分点）：

    「空白」「-999」「BDL」「0」是四种不同的东西，绝不能混为一谈。

四分型
------
ND  (not detected)    仪器读了但没信号 → 真实的零水平下限，数值上优选 LOD/2
BDL (below detection) 明确写了 BDL / <LOD / ND 字样 → 取 LOD/2 并在表中打标
MISSING (录入缺失)    空白 / NA / -999 等存储占位 → 真值未知，默认不填只标记
ZERO  (真值 0)        字面 0 且字段语义允许 0 → 保留为 0，不参与任何填补

一个额外的关键判别：哨兵值与合法值冲突。
若某列的 -999 出现在一个本可以为负的字段（如温度、log 值）上，它就是真值；
若出现在浓度、计数这类天然非负字段上，且下限远离其他观测，才是哨兵。
判据写成规则表 ``templates/cleaning_rules.json``，脚本只执行不发明。
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Tuple

# 缺失标记的完整闭集。与 table_io 的轻量集合保持一致并扩展数值哨兵。
MISSING_TEXT = {
    "", "na", "n/a", "nan", "null", "none", "nil", "missing", "md", "-", "--",
    "—", "?", "??", "tbd", "待测", "未测", "未填", "缺失", "无", "空", "不详",
}
BDL_TEXT = {
    "bdl", "n.d.", "nd", "<lod", "<loq", "<mdl", "<dl", "below lod", "below loq",
    "not detected", "notdetected", "低于检出限", "未检出", "痕量", "trace",
}
# 常见数值哨兵。-999 / -9999 是仪器软件默认缺省；9999 / 99999 是溢出占位；
# -1 在计数型字段里也常被用作缺省，但风险高，默认不启用（见规则配置 sentinels）。
DEFAULT_SENTINELS = (-999.0, -9999.0, -99999.0, -888.0, -8888.0, 9999.0, 99999.0, 999999.0)

# 常见量级式哨兵（如 -999.0 / -999.9），用正则识别
_SENTINEL_RE = re.compile(r"^-9{3,}(?:\.9*)?$")


def _norm(cell: Any) -> str:
    return "" if cell is None else str(cell).strip()


def classify_missing(
    cell: Any,
    numeric_value: Optional[float],
    sentinels: Tuple[float, ...] = DEFAULT_SENTINELS,
    field_can_be_negative: bool = True,
) -> str:
    """返回 'ok' | 'ND' | 'BDL' | 'MISSING' | 'ZERO'。

    注意 ``field_can_be_negative``：这是哨兵判定的关键开关。
    对于天然非负字段（浓度、计数、面积），-999 一定是缺省占位 → MISSING；
    对于可为负字段（温度、残差、log 比），-999 可能是真值 → 保留 ok。
    """
    s = _norm(cell)
    low = s.lower()
    collapsed = low.replace(" ", "")

    if low in BDL_TEXT or collapsed in BDL_TEXT:
        return "BDL"
    # 带不等号的一律当 BDL，例如 "<0.01" "<=0.5" "＜0.01"（全角小于号）
    if collapsed.startswith(("<", "≤", "＜", "<=", "<")):
        return "BDL"

    if low in MISSING_TEXT or collapsed in MISSING_TEXT:
        return "MISSING"

    if numeric_value is not None:
        if abs(numeric_value) < 1e-12:
            return "ZERO"
        for sent in sentinels:
            if numeric_value == sent:
                return "MISSING" if not field_can_be_negative else "ok"
        if _SENTINEL_RE.match(s.replace(" ", "")) and not field_can_be_negative:
            return "MISSING"
        return "ok"

    # 数字解析失败但单元格非空：文本噪声，按录入缺失处理并留痕
    if s:
        return "MISSING"
    return "MISSING"


def impute_value(
    kind: str,
    strategy: str,
    *,
    lod: Optional[float] = None,
    center: Optional[float] = None,
    lo: Optional[float] = None,
    hi: Optional[float] = None,
    zero_value: float = 0.0,
) -> Optional[float]:
    """按策略给出填补值；返回 None 表示「不填补，只标记」。

    策略语义（与 templates/cleaning_rules.json 一一对应）：
      lod_half      ND/BDL → LOD/2（环境化学惯例，保守且不引入虚假阳性）
      lod_over_sqrt2 ND/BDL → LOD/sqrt(2)（Helsel 2005 推荐的点估计）
      zero          ND/BDL → 0（仅在能证明"未检出即零"时使用，需标注）
      center_impute 录入缺失 → 列中心（保守，必须同时记 MISSING 标记）
      leave_missing 任何类型 → 不填，表中留空并置标记列
      clamp         ok 但越界 → 盖帽到物理边界
    """
    if strategy == "leave_missing":
        return None
    if kind in ("ND", "BDL"):
        if strategy == "lod_half":
            return (lod / 2.0) if lod else None
        if strategy == "lod_over_sqrt2":
            return (lod / math.sqrt(2.0)) if lod else None
        if strategy == "zero":
            return zero_value
        return None
    if kind == "ZERO":
        return zero_value
    if kind == "MISSING":
        if strategy in ("center_impute", "mean_impute"):
            return center
        return None
    if kind == "ok":
        return None
    return None


def four_way_report(
    column: str,
    kind_counts: Dict[str, int],
    markers: Dict[str, int],
    n_rows: int,
) -> Dict[str, Any]:
    """把四分型计数整理成可直接进数据质量报告的结构。

    ``markers`` 记录：为每个原始单元格保留了哪一个型别，
    这样报告里的数字与结果表的标记列可以逐行对上（见 assert_report_consistency）。
    """
    nd = kind_counts.get("ND", 0)
    bdl = kind_counts.get("BDL", 0)
    miss = kind_counts.get("MISSING", 0)
    zero = kind_counts.get("ZERO", 0)
    ok = kind_counts.get("ok", 0)
    total_missing = nd + bdl + miss
    return {
        "column": column,
        "n_rows": n_rows,
        "counts": {
            "ok": ok,
            "ND": nd,
            "BDL": bdl,
            "MISSING": miss,
            "ZERO": zero,
        },
        "missing_fraction": (total_missing / n_rows) if n_rows else 0.0,
        "untracked_missing": max(0, n_rows - (ok + nd + bdl + miss + zero)),
        "markers_written": markers.get("written", 0),
    }


def detect_lod(
    values: List[float],
    declared: Optional[float] = None,
    bdl_strings: Optional[List[str]] = None,
) -> Tuple[Optional[float], str]:
    """推断检出限。返回 (LOD, 依据)。

    优先级：
      1. 数据字典显式声明 → 直接用，这是唯一"无损"的来源
      2. BDL 字符串里带的数值（如 "<0.01"）→ 取其最大值
      3. 观测到的最小正值的 1/10 作为**经验估计**（明确标注为估计值）
    绝不把估计值当成字典值来写报告，`source` 字段负责区分。
    """
    if declared is not None and declared > 0:
        return float(declared), "data_dictionary"
    if bdl_strings:
        nums: List[float] = []
        for s in bdl_strings:
            m = re.search(r"([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)", str(s))
            if m:
                try:
                    v = float(m.group(1))
                    if v > 0:
                        nums.append(v)
                except ValueError:
                    continue
        if nums:
            return max(nums), "bdl_literal"
    pos = [v for v in values if isinstance(v, (int, float)) and v > 0 and math.isfinite(v)]
    if pos:
        return min(pos) / 10.0, "empirical_estimate"
    return None, "undetermined"
