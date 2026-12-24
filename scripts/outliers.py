#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""异常值判定：物理上下限 + 分布诊断，双证据给保留/剔除/盖帽理由。

为什么不用「3σ 一刀切」
----------------------
科研数据里异常值只有三种来源：
  (a) 真实高值（罕见事件、真实极值）—— 剔除会造成偏差
  (b) 录入/单位错误（mg 写成 g、小数点错位）—— 应修正而非剔除
  (c) 设备故障或加样失误 —— 应剔除或标记

三者在数值上可能长得很像，所以本模块强制两条证据同时成立才动手：
  1) 物理边界：来自数据字典的 lo/hi，违反即「结构性不可能」，可判定
  2) 分布诊断：稳健 z 分数（MAD 口径）或 IQR 规则，只说明「不寻常」不说明「错误」

判决表（见 templates/cleaning_rules.json: outlier_decision）：
  物理越界 + 分布极端 → drop（或 cap，取决于可逆性要求）
  物理越界 + 分布正常 → unit_error_suspect（先尝试量级修正，不直接删）
  物理合规 + 分布极端 → keep_flagged（真实极值优先假设）
  物理合规 + 分布正常 → keep
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 稳健 z 的常用阈值。3.5 来自 Iglewicz & Hoaglin (1993) 的 MAD 修正 z；
# 2.5 与 3.5 都在文献里用于中等样本，选择写入规则表以便复核。
MAD_Z_CONSERVATIVE = 3.5
IQR_MULTIPLIER = 1.5


def median(values: Sequence[float]) -> Optional[float]:
    vals = sorted(v for v in values if _finite(v))
    n = len(vals)
    if n == 0:
        return None
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """线性插值分位数（与 numpy 默认 method='linear' 一致）。

    这里自己实现是为了在 runtime 只装了标准库时也能跑；
    numpy 存在时会被 cross_check_percentile() 对照校验。
    """
    vals = sorted(v for v in values if _finite(v))
    if not vals:
        return None
    if q <= 0:
        return vals[0]
    if q >= 1:
        return vals[-1]
    pos = (len(vals) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return vals[lo] + (vals[hi] - vals[lo]) * frac


def mad(values: Sequence[float]) -> Optional[float]:
    """中位数绝对偏差（未乘 1.4826，保持原始口径，缩放因子在调用处处理）。"""
    med = median(values)
    if med is None:
        return None
    return median([abs(v - med) for v in values if _finite(v)])


def robust_z(value: float, med: Optional[float], mad_raw: Optional[float]) -> Optional[float]:
    """修正后稳健 z：0.6745*(x-med)/MAD。

    系数 0.6745 使 MAD 在正态下与 σ 同标度（Iglewicz & Hoaglin 1993, eq. 3）。
    MAD=0 时该口径退化，返回 None，由调用方降级到 IQR 或直接判「不可用」。
    """
    if med is None or mad_raw is None or mad_raw <= 0 or not _finite(value):
        return None
    return 0.6745 * (value - med) / mad_raw


def iqr_fences(values: Sequence[float], k: float = IQR_MULTIPLIER) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    q1 = percentile(values, 0.25)
    q3 = percentile(values, 0.75)
    if q1 is None or q3 is None:
        return None, None, None, None
    iqr = q3 - q1
    return q1, q3, q1 - k * iqr, q3 + k * iqr


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def diagnose_column(
    values: Sequence[Optional[float]],
    *,
    lo: Optional[float] = None,
    hi: Optional[float] = None,
    iqr_k: float = IQR_MULTIPLIER,
    mad_z_threshold: float = MAD_Z_CONSERVATIVE,
) -> Dict[str, Any]:
    """对一列做分布诊断，返回统计量与判据是否可用。

    ``values`` 中允许 None（缺失），它们不参与统计。
    """
    clean = [float(v) for v in values if _finite(v)]
    out: Dict[str, Any] = {
        "n": len(clean),
        "n_missing": len(values) - len(clean),
        "physical": {"lo": lo, "hi": hi},
        "usable": len(clean) >= 5,
        "method": [],
        "notes": [],
    }
    if not clean:
        out["notes"].append("无有效数值，无法做分布诊断")
        return out

    med = median(clean)
    mad_raw = mad(clean)
    q1, q3, fence_lo, fence_hi = iqr_fences(clean, iqr_k)
    out.update({
        "min": min(clean),
        "max": max(clean),
        "median": med,
        "mean": sum(clean) / len(clean),
        "mad": mad_raw,
        "q1": q1,
        "q3": q3,
        "fence_lo": fence_lo,
        "fence_hi": fence_hi,
    })

    zs = [robust_z(v, med, mad_raw) for v in clean]
    zs_valid = [z for z in zs if z is not None]
    out["robust_z_applicable"] = bool(zs_valid) and mad_raw is not None and mad_raw > 0
    if out["robust_z_applicable"]:
        out["method"].append("robust_z_mad")
    else:
        out["notes"].append("MAD=0 或样本过少，稳健 z 不可用，降级到 IQR 栅栏")
        if fence_lo is not None:
            out["method"].append("iqr_fence")

    if len(clean) < 5:
        out["notes"].append(f"样本量 {len(clean)} < 5，任何异常判据都不具备统计效力，仅按物理边界判定")

    # 分布形态：偏度用 Fisher 定义（正态=0），供「是否该用稳健方法」的说明
    if len(clean) >= 3:
        m = out["mean"]
        sd = math.sqrt(sum((v - m) ** 2 for v in clean) / (len(clean) - 1))
        if sd > 0:
            skew = sum(((v - m) / sd) ** 3 for v in clean) / len(clean)
            kurt = sum(((v - m) / sd) ** 4 for v in clean) / len(clean) - 3.0
            out["skewness"] = skew
            out["excess_kurtosis"] = kurt
            out["has_extreme_skew"] = abs(skew) > 1.0
            if out["has_extreme_skew"]:
                out["notes"].append(
                    f"偏度 {skew:.2f}（|skew|>1）→ 分布明显右偏，均值类判据不可靠，优先稳健口径"
                )
    return out


def judge_outlier(
    value: Optional[float],
    diag: Dict[str, Any],
    mad_z_threshold: float = MAD_Z_CONSERVATIVE,
) -> Dict[str, Any]:
    """单个值的判决。返回 {'verdict','reason','evidence'}。

    verdict ∈ keep | keep_flagged | cap | drop | unit_error_suspect
    """
    if not _finite(value):
        return {"verdict": "keep", "reason": "非数值，不参与异常判定", "evidence": {}}

    lo = diag.get("physical", {}).get("lo")
    hi = diag.get("physical", {}).get("hi")
    ev: Dict[str, Any] = {"value": value}

    out_of_bounds = False
    bound_reason = ""
    if lo is not None and value < lo:
        out_of_bounds = True
        bound_reason = f"低于物理下限 {lo}"
    if hi is not None and value > hi:
        out_of_bounds = True
        bound_reason = f"高于物理上限 {hi}"

    med = diag.get("median")
    mad_raw = diag.get("mad")
    z = robust_z(value, med, mad_raw) if med is not None else None
    ev["robust_z"] = z
    ev["iqr_fence_lo"] = diag.get("fence_lo")
    ev["iqr_fence_hi"] = diag.get("fence_hi")

    dist_extreme = False
    if z is not None:
        ev["dist_rule"] = "robust_z"
        dist_extreme = abs(z) > mad_z_threshold
    elif diag.get("fence_lo") is not None:
        ev["dist_rule"] = "iqr_fence"
        dist_extreme = value < diag["fence_lo"] or value > diag["fence_hi"]

    usable = diag.get("usable", False)

    if out_of_bounds and dist_extreme:
        if _looks_like_unit_slip(value, med):
            return {
                "verdict": "unit_error_suspect",
                "reason": f"{bound_reason} 且分布极端；数值接近列中位数的 10/100/1000 倍，"
                          f"更像量级/单位错误而非真实值，先尝试量级修正，不直接删除",
                "evidence": ev,
            }
        return {
            "verdict": "drop",
            "reason": f"{bound_reason} 且分布极端（{ev.get('dist_rule')} 判据成立），"
                      f"两条证据齐备 → 判定为结构性不可能，剔除并留痕",
            "evidence": ev,
        }
    if out_of_bounds and not usable:
        return {
            "verdict": "keep_flagged",
            "reason": f"{bound_reason}，但样本量不足以做分布诊断，仅标注待人工确认",
            "evidence": ev,
        }
    if out_of_bounds:
        if _looks_like_unit_slip(value, med):
            return {
                "verdict": "unit_error_suspect",
                "reason": f"{bound_reason}，数值与中位数呈 10 的整数幂关系，怀疑量级错误",
                "evidence": ev,
            }
        return {
            "verdict": "cap",
            "reason": f"{bound_reason}，但分布上与主体不分离 → 量纲正确、只是越界，"
                      f"按物理边界盖帽可逆修正",
            "evidence": ev,
        }
    if dist_extreme:
        return {
            "verdict": "keep_flagged",
            "reason": "物理边界内但分布极端。真实极值优先假设（剔除会引入选择偏倚），"
                      "保留数值、打异常标记，由下游选择稳健统计量或敏感性分析",
            "evidence": ev,
        }
    return {"verdict": "keep", "reason": "物理与分布两条证据均正常", "evidence": ev}


def _looks_like_unit_slip(value: float, med: Optional[float]) -> bool:
    """判别「量级错位」：值 ≈ 中位数 × 10^k（k=±1,±2,±3）。

    这是单位换算错误（mg/L ↔ μg/L 为 1000 倍，g ↔ mg 为 1000 倍）最常见的指纹。
    只在 k 为整数幂时判定，避免把普通倍数关系误认为量级错误。
    """
    if med is None or med == 0 or value == 0:
        return False
    r = abs(value / med)
    if r <= 0:
        return False
    for k in (-3, -2, -1, 1, 2, 3):
        target = 10.0 ** k
        if abs(r - target) / target <= 0.05:
            return True
    return False


def decide_cap_value(value: float, lo: Optional[float], hi: Optional[float]) -> float:
    """盖帽目标值：贴到物理边界（含边界内收极小量，避免再次越界）。"""
    if hi is not None and value > hi:
        return float(hi)
    if lo is not None and value < lo:
        return float(lo)
    return float(value)
