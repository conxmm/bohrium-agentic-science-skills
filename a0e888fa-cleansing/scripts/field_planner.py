#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字段建议器：从数据字典 + 列画像推断「这一列该怎么洗」。

为什么单独成模块：清洗类任务最容易失分的地方是「拿一段通用脚本套所有列」。
这里把「根据字典与分布推断字段策略」显式化、可审计化——
每条建议都带 ``basis`` 字段说明依据来自字典、单位启发式还是分布诊断。

输出 ``FieldPlan`` 列表，主流程只按计划执行。
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence

import formats
import outliers
import missing

# 列名 → 量纲的启发式词表。只在字典缺失时使用。
UNIT_IN_NAME_RE = re.compile(
    r"[\(\[]\s*(mg/l|ug/l|µg/l|μg/l|ng/l|g/l|mg/ml|ppm|ppb|"
    r"kg|mg|ug|µg|g|ml|ul|µl|l|cm|mm|um|µm|nm|m|"
    r"°c|℃|c|k|°f|f|%|mmhg|kpa|pa)\s*[\)\]]",
    re.IGNORECASE,
)

QUANTITY_HINTS = (
    ("concentration", ("conc", "concentration", "浓度", "含量", "level", "mg/l", "ug/l", "μg/l")),
    ("ph", ("ph", "酸碱")),
    ("temperature", ("temp", "temperature", "温度", "℃", "°c")),
    ("proportion", ("ratio", "fraction", "proportion", "rate", "pct", "percent", "%", "比例", "率")),
    ("length", ("length", "diameter", "width", "thick", "size", "长度", "直径", "厚度")),
    ("volume", ("volume", "vol", "体积")),
    ("mass", ("mass", "weight", "重量", "质量")),
    ("count", ("count", "n_", "num", "计数", "个数")),
)

DATE_HINTS = ("date", "time", "timestamp", "日期", "时间", "采集", "测量时间")


def _unit_from_name(name: str) -> Optional[tuple]:
    m = UNIT_IN_NAME_RE.search(name or "")
    if not m:
        return None
    return m.group(1), m.group(0)


def _quantity_from_text(*texts: Optional[str]) -> Optional[str]:
    blob = " ".join(t for t in texts if t).casefold()
    for quantity, hints in QUANTITY_HINTS:
        for hint in hints:
            if hint in blob:
                return quantity
    return None


def _is_name_like_date(name: str) -> bool:
    low = (name or "").casefold()
    return any(h in low for h in DATE_HINTS)


def infer_physical_bounds(
    quantity: Optional[str],
    dict_meta: Optional[Dict[str, Any]],
    observed: Sequence[Optional[float]],
) -> Dict[str, Any]:
    """物理边界的三级来源：字典 > 量纲启发式 > 无。

    返回 {'lo','hi','source','note'}。**不**用观测极值当边界——
    那会把异常值固化成合法范围。
    """
    meta = dict_meta or {}
    phys = meta.get("physical") or {}
    lo = phys.get("lo")
    hi = phys.get("hi")
    if isinstance(lo, (int, float)) or isinstance(hi, (int, float)):
        return {
            "lo": float(lo) if isinstance(lo, (int, float)) else None,
            "hi": float(hi) if isinstance(hi, (int, float)) else None,
            "source": "data_dictionary",
            "note": phys.get("lo_rule") or phys.get("hi_rule") or "字典显式声明",
        }
    if quantity == "proportion":
        return {"lo": 0.0, "hi": 1.0, "source": "heuristic_by_unit",
                "note": "比例/分数在 [0,1]（quantity=proportion）"}
    if quantity == "ph":
        return {"lo": 0.0, "hi": 14.0, "source": "heuristic_by_unit",
                "note": "pH 在常温水溶液中被定义为 0–14"}
    if quantity in ("concentration", "mass", "volume", "length", "count"):
        return {"lo": 0.0, "hi": None, "source": "heuristic_by_unit",
                "note": f"{quantity} 为天然非负量"}
    if quantity == "temperature" and meta.get("unit", "").upper() in ("K", "KELVIN"):
        return {"lo": 0.0, "hi": None, "source": "heuristic_by_unit",
                "note": "绝对零度是开氏温标硬下限"}
    finite = [v for v in observed if isinstance(v, (int, float)) and math.isfinite(v)]
    return {
        "lo": None, "hi": None, "source": "none",
        "note": ("无字典边界且无法从列名推断量纲，不做物理边界判定"
                 f"（观测范围 {min(finite):.4g}..{max(finite):.4g} 仅供参考，不作为边界）"
                 if finite else "无字典边界且无有效观测，不做物理边界判定"),
    }


def plan_field(
    profile: Dict[str, Any],
    dict_meta: Optional[Dict[str, Any]],
    target_units: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """给单列产出清洗计划。

    返回
    ----
    {
      "field", "role", "kind",               # kind: numeric|datetime|text|key|categorical
      "dict_declared": bool, "basis": [...],
      "quantity", "unit", "target_unit",
      "physical": {...},
      "fill_policy": {"ND":..,"BDL":..,"MISSING":..,"ZERO":..},
      "should_impute": bool,
      "notes": [...], "uncertainty": [...]
    }
    """
    meta = dict_meta or {}
    name = str(profile.get("name", ""))
    basis: List[str] = []
    notes: List[str] = []
    unc: List[str] = []

    declared_type = meta.get("type")
    declared_role = meta.get("role")
    declared_unit = meta.get("unit")

    # --- 类型判定：字典优先，否则按列画像 ---
    if declared_type in ("numeric", "categorical", "datetime", "text", "identifier"):
        kind = {"identifier": "key"}.get(declared_type, declared_type)
        basis.append(f"类型来自数据字典（type={declared_type}）")
    elif _is_name_like_date(name) or _looks_like_columns_are_dates(profile):
        kind = "datetime"
        basis.append("列名/内容看起来是日期时间")
    elif profile.get("candidate_numeric"):
        kind = "numeric"
        basis.append(f"数值单元格占比 {profile.get('numeric_share', 0):.2f} ≥ 0.8")
    else:
        kind = "categorical" if profile.get("distinct", 0) <= max(20, profile.get("n_rows", 1) // 5) else "text"
        basis.append(f"唯一值 {profile.get('distinct')}，判定为 {kind}")

    # --- 量纲与单位 ---
    quantity = meta.get("quantity") or _quantity_from_text(name, declared_unit)
    unit = declared_unit
    if unit:
        basis.append(f"单位来自数据字典：{unit}")
    else:
        name_unit = _unit_from_name(name)
        if name_unit:
            unit = name_unit[0]
            basis.append(f"单位从列名括号中提取：{name_unit[1]}")
            notes.append(f"单位 {unit} 来自列名而非字典，建议在字典中显式声明")
        else:
            unc.append("单位未声明：报告中不能给出带单位的绝对值，已标注 unit=null")

    target_unit = (target_units or {}).get(name)
    if target_unit and unit and formats.resolve_unit(quantity or "concentration", unit) is None:
        unc.append(f"源单位 {unit} 无法在 templates/units.json 中解析，未做换算")
        target_unit = None

    # --- 物理边界 ---
    physical = {"lo": None, "hi": None, "source": "none", "note": ""}
    if kind == "numeric":
        physical = infer_physical_bounds(quantity, meta, [])

    # --- 可负性决定哨兵语义 ---
    can_be_negative = bool(meta.get("can_be_negative", False))
    if "can_be_negative" not in meta and kind == "numeric":
        can_be_negative = not (physical.get("lo") == 0.0)
        basis.append(
            f"can_be_negative 取 {can_be_negative}"
            + ("（物理下限为 0，故 -999 类值只能是缺省占位）" if not can_be_negative
               else "（未声明下限，按可为负处理，-999 可能是真值）")
        )

    # --- 检出限 ---
    lod_meta = meta.get("detection_limit") or {}
    lod, lod_src = missing.detect_lod([], lod_meta.get("value"), [])

    fill = {
        "ND": "lod_over_sqrt2",
        "BDL": "lod_half",
        "MISSING": "leave_missing",
        "ZERO": "keep_zero",
    }
    should_impute = kind == "numeric"
    if kind != "numeric":
        fill = {k: "leave_missing" for k in fill}

    if kind == "numeric" and not meta:
        unc.append("无字段语义声明（数据字典缺失），填补策略按通用规则执行，结论需人工复核")
    if physical.get("source") == "none" and kind == "numeric":
        unc.append("物理上下限未声明且无法从量纲推断，异常判定仅依赖分布诊断（单证据，置信度低）")

    return {
        "field": name,
        "index": profile.get("index"),
        "kind": kind,
        "role": declared_role or ("key" if kind == "key" else "measure" if kind == "numeric" else "group"),
        "dict_declared": bool(meta),
        "basis": basis,
        "notes": notes,
        "uncertainty": unc,
        "quantity": quantity,
        "unit": unit,
        "target_unit": target_unit,
        "can_be_negative": can_be_negative,
        "physical": physical,
        "lod": lod,
        "lod_source": lod_src,
        "detection_limit_value": lod_meta.get("value"),
        "fill_policy": fill,
        "should_impute": should_impute,
        "date_format": meta.get("date_format"),
        "allowed_values": meta.get("allowed_values") or [],
    }


def _looks_like_columns_are_dates(profile: Dict[str, Any]) -> bool:
    """抽样看样例值是否像日期（仅在列名看不出来时启用）。"""
    val = profile.get("samples", {}).get("text", [])
    if not val:
        return False
    hits = 0
    for s in val[:5]:
        res = formats.parse_datetime(s)
        if res["status"] in ("ok", "ambiguous_day_month"):
            hits += 1
    return hits >= max(1, len(val[:5]) * 0.6)


def plan_all(
    profiles: Sequence[Dict[str, Any]],
    dictionary: Dict[str, Any],
    target_units: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """对全部列出计划。字典里有但表里没有的列也会报告出来。"""
    plans: List[Dict[str, Any]] = []
    seen = set()
    for prof in profiles:
        name = str(prof.get("name"))
        meta = _match_dict_meta(name, dictionary)
        plan = plan_field(prof, meta, target_units)
        plans.append(plan)
        seen.add(name.casefold())
    for dname in dictionary:
        if dname.casefold() not in seen:
            plans.append({
                "field": dname,
                "index": None,
                "kind": "absent",
                "dict_declared": True,
                "basis": ["数据字典声明了该字段，但表头中不存在"],
                "notes": [],
                "uncertainty": [f"字典字段 {dname} 在数据表中未找到，可能是列名不一致或该表不含此字段"],
                "physical": {"lo": None, "hi": None, "source": "none"},
                "unit": None, "target_unit": None, "quantity": None,
                "can_be_negative": True, "lod": None, "lod_source": "undetermined",
                "fill_policy": {}, "should_impute": False, "allowed_values": [],
            })
    return plans


def _match_dict_meta(name: str, dictionary: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """字典键与表头名的模糊匹配：精确 → 忽略大小写/空格/下划线/单位后缀。"""
    if not dictionary:
        return None
    if name in dictionary:
        return dictionary[name]
    import dedupe
    key = dedupe.normalize_key(name)
    for dname, meta in dictionary.items():
        if dedupe.normalize_key(dname) == key:
            return meta if isinstance(meta, dict) else {"description": str(meta)}
    return None
