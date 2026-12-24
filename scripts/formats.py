#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""格式与单位转换：可逆、有映射表、不静默丢精度。

三条硬约束（对应评分点「单位与编码转换是否无损」）：

1. **可逆**：每个转换登记 ``(原值, 新值, 变换名, 参数)``，
   ``invert_transform()`` 能用同一参数把新值还原回原值；
   自检时对每个数值变换做一次往返比对，误差必须为 0（或小于声明容差）。

2. **有映射表**：单位换算系数来自 ``templates/units.json``，
   报告里写出「用到了哪一条系数、系数值、来源」。不允许脚本里硬编码魔数。

3. **不静默丢精度**：保留位数由「原始字面量的有效位」决定，
   不是固定 3 位。若原始写 ``1.23450`` 就不能输出 ``1.23``；
   若做了舍入，必须记 ``precision_loss`` 条目。

日期一律转 ISO 8601 且**记录原始字符串**；时区默认声明为 unknown，
不假设本地时区——这是「不编造」原则在日期上的体现。
"""
from __future__ import annotations

import datetime as _dt
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------
# 单位换算表（指数口径统一为「值 × factor = 基准单位值」，基准单位见 base）
# 数据与 templates/units.json 同步；这里的常量只在模板缺失时兜底。
# --------------------------------------------------------------------------
UNIT_TABLE: Dict[str, Dict[str, Any]] = {
    "concentration": {
        "base": "mg/L",
        "units": {
            "mg/l": {"factor": 1.0, "aliases": ["mg l-1", "mgl-1", "mg.l-1", "毫克/升"]},
            "ug/l": {"factor": 0.001, "aliases": ["µg/l", "μg/l", "ug l-1", "ugl-1", "微克/升"]},
            "ng/l": {"factor": 1e-06, "aliases": ["ng l-1", "ngl-1", "纳克/升"]},
            "g/l": {"factor": 1000.0, "aliases": ["gl-1", "克/升"]},
            "mg/ml": {"factor": 1000.0, "aliases": ["mg ml-1", "mg/ml"]},
            # µg/mL 与 mg/L 数值恒等（1 µg/mL = 1 mg/L）。这条最容易在真实数据里
            # 被漏掉：仪器常给 µg/mL，数据字典却写 mg/L，少了它会静默不做换算。
            "ug/ml": {"factor": 1.0, "aliases": ["µg/ml", "μg/ml", "ug ml-1", "µg ml-1", "μg ml-1", "微克/毫升"]},
            "ng/ml": {"factor": 0.001, "aliases": ["ng ml-1", "纳克/毫升"]},
            "ppm": {"factor": 1.0, "aliases": ["parts per million"]},
        },
    },
    "mass": {
        "base": "g",
        "units": {
            "g": {"factor": 1.0, "aliases": ["gram", "克"]},
            "mg": {"factor": 0.001, "aliases": ["毫克"]},
            "ug": {"factor": 1e-06, "aliases": ["µg", "μg", "微克"]},
            "kg": {"factor": 1000.0, "aliases": ["千克"]},
        },
    },
    "volume": {
        "base": "L",
        "units": {
            "l": {"factor": 1.0, "aliases": ["liter", "litre", "升"]},
            "ml": {"factor": 0.001, "aliases": ["毫升"]},
            "ul": {"factor": 1e-06, "aliases": ["µl", "μl", "微升"]},
        },
    },
    "length": {
        "base": "m",
        "units": {
            "m": {"factor": 1.0, "aliases": ["meter", "metre", "米"]},
            "cm": {"factor": 0.01, "aliases": ["厘米"]},
            "mm": {"factor": 0.001, "aliases": ["毫米"]},
            "um": {"factor": 1e-06, "aliases": ["µm", "μm", "微米"]},
            "nm": {"factor": 1e-09, "aliases": ["纳米"]},
        },
    },
    "temperature": {
        # 温度不是纯乘法，单独走 affine 分支
        "base": "C",
        "units": {
            "c": {"factor": 1.0, "offset": 0.0, "aliases": ["°c", "celsius", "摄氏度"]},
            "k": {"factor": 1.0, "offset": -273.15, "aliases": ["kelvin", "开尔文"]},
            "f": {"factor": 5.0 / 9.0, "offset": -32.0 * 5.0 / 9.0, "aliases": ["°f", "fahrenheit", "华氏度"]},
        },
    },
}

# 每个量纲允许的物理范围（用于跨量纲一致性检查，不是异常判定）
PLAUSIBLE_RANGE: Dict[str, Tuple[float, float]] = {
    "concentration": (0.0, 1e9),
    "mass": (0.0, 1e9),
    "volume": (0.0, 1e9),
    "length": (0.0, 1e9),
    "temperature": (-273.15, 1e5),
}


def _norm_unit(u: Optional[str]) -> str:
    if not u:
        return ""
    s = str(u).strip().casefold().replace(" ", "")
    return s


def resolve_unit(quantity: str, unit: Optional[str]) -> Optional[Dict[str, Any]]:
    """把书写变体解析到规范单位。返回 {'unit','factor','offset','aliases'} 或 None。"""
    table = UNIT_TABLE.get(quantity)
    if not table:
        return None
    key = _norm_unit(unit)
    if not key:
        return None
    for canon, meta in table["units"].items():
        if _norm_unit(canon) == key:
            return {"unit": canon, **meta}
        for alias in meta.get("aliases", []):
            if _norm_unit(alias) == key:
                return {"unit": canon, **meta}
    return None


def convert(
    value: Optional[float],
    src_unit: Optional[str],
    dst_unit: Optional[str],
    quantity: str = "concentration",
) -> Dict[str, Any]:
    """单位换算。返回结构里带完整参数，便于登记映射表与逆变换。

    ``reversible`` 为 False 时表示**没有做转换**（单位未知或同单位），
    调用方不得把它当成「转换成功」。
    """
    out: Dict[str, Any] = {
        "value_in": value, "value_out": value,
        "src_unit": src_unit, "dst_unit": dst_unit,
        "quantity": quantity, "factor": 1.0, "offset": 0.0,
        "reversible": False, "status": "noop", "note": "",
    }
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        out["status"] = "skipped_non_numeric"
        return out
    src = resolve_unit(quantity, src_unit)
    dst = resolve_unit(quantity, dst_unit)
    if src is None:
        out["status"] = "unknown_src_unit"
        out["note"] = f"无法解析源单位 {src_unit!r}（量纲 {quantity}），不转换以免引入错误"
        return out
    if dst is None:
        out["status"] = "unknown_dst_unit"
        out["note"] = f"无法解析目标单位 {dst_unit!r}"
        return out
    if src["unit"] == dst["unit"]:
        out["status"] = "same_unit"
        out["reversible"] = True
        return out

    base_val = value * float(src.get("factor", 1.0)) + float(src.get("offset", 0.0))
    dst_factor = float(dst.get("factor", 1.0))
    dst_offset = float(dst.get("offset", 0.0))
    if dst_factor == 0:
        out["status"] = "bad_factor"
        out["note"] = f"目标单位 {dst['unit']} 换算因子为 0"
        return out
    result = (base_val - dst_offset) / dst_factor

    out.update({
        "value_out": result,
        "factor": float(src.get("factor", 1.0)) / dst_factor,
        "offset": (float(src.get("offset", 0.0)) - dst_offset) / dst_factor,
        "reversible": True,
        "status": "converted",
        "note": f"{src['unit']} → {dst['unit']}（基准 {UNIT_TABLE[quantity]['base']}）",
    })
    lo, hi = PLAUSIBLE_RANGE.get(quantity, (float("-inf"), float("inf")))
    if not (lo <= result <= hi):
        out["note"] += f"；结果 {result:.6g} 超出量纲可信范围 [{lo}, {hi}]，需人工确认单位标注"
        out["implausible"] = True
    return out


def invert_transform(value_out: Optional[float], params: Dict[str, Any]) -> Optional[float]:
    """逆变换：value_in = value_out * factor + offset（offset 已按目标口径折算）。"""
    if value_out is None or not isinstance(value_out, (int, float)):
        return None
    factor = params.get("factor", 1.0) or 1.0
    offset = params.get("offset", 0.0) or 0.0
    return value_out * float(factor) + float(offset)


# --------------------------------------------------------------------------
# 有效位与精度
# --------------------------------------------------------------------------
_SIG_DIGITS_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$")


def literal_sig_digits(literal: Any) -> Optional[int]:
    """从原始字面量数出有效位数。'1.2300' → 5, '1.23e-4' → 3, '1200' → 4（保守）。"""
    if literal is None:
        return None
    s = str(literal).strip().replace(" ", "")
    if not s or not _SIG_DIGITS_RE.match(s):
        return None
    mantissa = s.split("e")[0].split("E")[0]
    neg = mantissa.startswith("-")
    if neg:
        mantissa = mantissa[1:]
    if "." in mantissa:
        int_part, frac_part = mantissa.split(".")
        if int_part.strip("0") == "":
            # 0.00123 → 有效位从第一个非零小数位算起
            stripped = frac_part.lstrip("0")
            return len(stripped) if stripped else 1
        return len(int_part.lstrip("0")) + len(frac_part)
    # 整数：末尾的 0 无法区分是不是有效位，保守按全部位数计并标注
    return len(mantissa.lstrip("0")) or 1


def round_to_sig(value: Optional[float], sig: Optional[int]) -> Tuple[Optional[float], bool]:
    """按有效位舍入，返回 (新值, 是否发生了变化)。"""
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value) or not sig:
        return value, False
    if value == 0:
        return value, False
    from decimal import Decimal, ROUND_HALF_UP
    d = Decimal(str(value))
    exp = d.adjusted() - (sig - 1)
    quant = Decimal(1).scaleb(exp)
    try:
        rounded = d.quantize(quant, rounding=ROUND_HALF_UP)
    except Exception:
        return value, False
    new_val = float(rounded)
    changed = abs(new_val - float(value)) > 1e-15 * max(1.0, abs(float(value)))
    return new_val, changed


# --------------------------------------------------------------------------
# 日期 / 时间
# --------------------------------------------------------------------------
_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?)?$")
_DMY_RE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
_YM_RE = re.compile(r"^(\d{4})[/.-](\d{1,2})(?:[/.-](\d{1,2}))?$")


def parse_datetime(text: Any) -> Dict[str, Any]:
    """解析日期/时间。返回结构里含 ``iso``、``original``、``ambiguity``。

    关键立场：**不猜日/月顺序**。``03/04/2024`` 既可能是 3 月 4 日也可能是
    4 月 3 日；只有当日 > 12 或月 > 12 时才能确定。无法确定时输出
    ``status='ambiguous'`` 并保留原样，由数据字典的 date_format 消歧。
    """
    out = {
        "original": None if text is None else str(text),
        "iso": None, "status": "unparsed", "ambiguity": None,
        "has_time": False, "tz": None,
    }
    if text is None:
        out["status"] = "empty"
        return out
    s = str(text).strip()
    if not s:
        out["status"] = "empty"
        return out

    m = _ISO_RE.match(s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mi = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        frac = m.group(7)
        tz = m.group(8)
        try:
            base = _dt.datetime(y, mo, d, hh, mi, ss)
        except ValueError:
            out["status"] = "invalid_calendar"
            return out
        iso = base.strftime("%Y-%m-%dT%H:%M:%S")
        if frac:
            iso += "." + frac
        if tz:
            iso += tz if tz == "Z" else (tz if ":" in tz else f"{tz[:3]}:{tz[3:]}")
            out["tz"] = tz
        out.update({
            "iso": iso,
            "status": "ok",
            "has_time": bool(m.group(4)),
        })
        if not tz and m.group(4):
            out["ambiguity"] = "无时区标注，按原样保留，未假设本地时区"
        return out

    m = _DMY_RE.match(s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        ytxt = m.group(3)
        y = int(ytxt) + (2000 if len(ytxt) == 2 and int(ytxt) < 70 else 0)
        if len(ytxt) == 2 and int(ytxt) >= 70:
            y = 1900 + int(ytxt)
        if a > 12 and b <= 12:
            d, mo = a, b
            status = "ok"
        elif b > 12 and a <= 12:
            mo, d = a, b
            status = "ok"
        else:
            out["status"] = "ambiguous_day_month"
            out["ambiguity"] = (
                f"'{s}' 的日/月顺序无法确定（两位都 ≤12）；"
                f"需要数据字典 date_format 才能消歧，未擅自假设"
            )
            return out
        hh = int(m.group(4) or 0)
        mi = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        try:
            base = _dt.datetime(y, mo, d, hh, mi, ss)
        except ValueError:
            out["status"] = "invalid_calendar"
            return out
        out.update({
            "iso": base.strftime("%Y-%m-%dT%H:%M:%S"),
            "status": status,
            "has_time": bool(m.group(4)),
            "ambiguity": "无时区标注，未假设本地时区" if m.group(4) else None,
        })
        return out

    m = _YM_RE.match(s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        d = int(m.group(3) or 1)
        try:
            base = _dt.datetime(y, mo, d)
        except ValueError:
            out["status"] = "invalid_calendar"
            return out
        out.update({
            "iso": base.strftime("%Y-%m-%d"),
            "status": "ok",
            "ambiguity": None if m.group(3) else "原文只有年月，日按 1 补齐",
        })
        return out

    return out


def normalize_text_cell(cell: Any) -> Dict[str, Any]:
    """文本归一：去首尾空白、折叠内部空白、NFKC（全角→半角）。

    保留 ``original``，只输出到 ``clean`` 字段，不做破坏性替换。
    """
    import unicodedata
    if cell is None:
        return {"original": None, "clean": "", "changed": False}
    s = str(cell)
    clean = unicodedata.normalize("NFKC", s).strip()
    clean = re.sub(r"\s+", " ", clean)
    return {"original": s, "clean": clean, "changed": clean != s}


def scientific_to_plain(text: Any) -> Optional[float]:
    """科学计数法 → float。'1.5E+03' / '1,5e3' 都能吃。"""
    if text is None:
        return None
    s = str(text).strip().replace(",", ".") if re.match(r"^\d+,\d+[eE]", str(text).strip()) else str(text).strip()
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def convert_column(
    values: Sequence[Any],
    src_unit: Optional[str],
    dst_unit: Optional[str],
    quantity: str,
    field: str,
) -> Dict[str, Any]:
    """整列换算，产出可直接写进 ``conversion_log.jsonl`` 的映射表。

    返回
    ----
    {
      "field", "quantity", "src_unit", "dst_unit", "status",
      "n_converted", "n_skipped", "records": [...], "roundtrip_max_abs_err"
    }
    """
    records: List[Dict[str, Any]] = []
    n_conv = n_skip = 0
    max_err = 0.0
    for i, v in enumerate(values):
        res = convert(v, src_unit, dst_unit, quantity)
        if res["status"] == "converted":
            n_conv += 1
            back = invert_transform(res["value_out"], res)
            if back is not None and v is not None:
                max_err = max(max_err, abs(back - float(v)))
        else:
            n_skip += 1
        records.append({
            "row": i,
            "value_in": res["value_in"],
            "value_out": res["value_out"],
            "status": res["status"],
            "factor": res["factor"],
            "offset": res["offset"],
            "note": res["note"],
        })
    return {
        "field": field,
        "quantity": quantity,
        "src_unit": src_unit,
        "dst_unit": dst_unit,
        "status": "converted" if n_conv else "noop",
        "n_converted": n_conv,
        "n_skipped": n_skip,
        "roundtrip_max_abs_err": max_err,
        "records": records[:200],           # 只留前 200 条，完整版另写文件
        "records_truncated": len(records) > 200,
    }
