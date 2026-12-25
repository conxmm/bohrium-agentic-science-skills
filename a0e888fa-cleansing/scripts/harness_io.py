#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""case.json 解析层（无状态，可独立复用）。

职责边界：
  * 只做「读入 + 归一」，绝不做任何清洗决策；
  * 找不到 / 读不坏 / 结构不认识，都通过返回值报告，不抛异常给调用方；
  * 所有异常信息进 ``errors``，让上层脚本决定 status。

设计要点
--------
平台把 ``/input/case.json`` 交给 Skill，但历史上出现过三种形态：

1. 对象形态  ``{"case_id": ..., "dataset": {"path": ...}, ...}``
2. 列表形态  ``{"cases": [ {...}, {...} ]}`` —— 多案例打包
3. 字符串形态 ``{"data": "csv 文本"}`` 或实例里 ``csv_text`` 内联

外加 ``output_contract`` 有两种写法：``{"required_fields": [...]}``
或者直接就是 ``["field", ...]``。这里全部归一成统一内部结构，
后续脚本只面对一个形状，避免每个脚本各写一套容错分支。
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

# 平台固定路径；本地自测时用命令行参数覆盖
DEFAULT_INPUT = "/input/case.json"
DEFAULT_TASK_MD = "/input/task.md"
DEFAULT_WORK = "/app/work"
DEFAULT_OUT = "/app/output"

# 数据路径字段的候选键（按优先级）。平台字段名不稳定，这里做宽容匹配。
DATA_PATH_KEYS = (
    "dataset", "data", "data_path", "dataset_path", "csv", "csv_path",
    "source", "source_path", "table", "table_path", "input", "input_path",
    "table_csv", "datafile", "file", "files",
)

# 内联表体的候选键
DATA_INLINE_KEYS = (
    "csv_text", "data_text", "content", "inline_data", "table_text",
    "raw_text", "preview_csv",
)

# output_contract 的候选键
CONTRACT_KEYS = ("output_contract", "outputContract", "contract", "expected_output")

# 数据字典的候选键
DICT_KEYS = ("data_dictionary", "dictionary", "fields", "schema", "columns_meta")

# 工作单的候选键（organizer cleaning revision2 会下发显式 workorder）
WORKORDER_KEYS = ("workorder", "work_order", "cleaning_workorder", "instructions")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def _as_str_list(value: Any) -> List[str]:
    """把任意形状归一成字符串列表（保持顺序，去重）。"""
    out: List[str] = []
    seen = set()

    def push(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, str):
            s = item.strip()
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            s = str(item)
        elif isinstance(item, dict):
            # 常见：{"name": "x", "type": "number"} 或 {"field": "x"}
            s = ""
            for key in ("name", "field", "column", "key", "id", "path"):
                if key in item and isinstance(item[key], str):
                    s = item[key].strip()
                    break
            if not s:
                s = json.dumps(item, ensure_ascii=False, sort_keys=True)
        else:
            s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)

    if isinstance(value, (list, tuple)):
        for item in value:
            push(item)
    elif isinstance(value, dict):
        # dict 形态通常是 {"field": {meta}} 或 {"required_fields": [...]}
        for key in ("required_fields", "fields", "required", "keys", "columns"):
            if key in value:
                return _as_str_list(value[key])
        for k in value.keys():
            push(k)
    elif value is not None:
        push(value)
    return out


def load_case_json(path: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """读 case.json，返回 (对象|None, errors)。

    BOM / 非 UTF-8 / 截断 JSON 全部转成可读错误，不抛异常。
    """
    errors: List[str] = []
    if not os.path.exists(path):
        return None, [f"case.json 不存在: {path}"]
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return None, [f"case.json 读取失败: {exc.__class__.__name__}: {exc}"]

    if not raw:
        return None, [f"case.json 为空文件: {path}"]

    text: Optional[str] = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc != "utf-8-sig":
                errors.append(f"case.json 非 UTF-8，已用 {enc} 解码（可能导致中文乱码）")
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return None, [f"case.json 编码不可识别（{len(raw)} 字节）"]

    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, [f"case.json 不是合法 JSON: {exc.msg} @line {exc.lineno} col {exc.colno}"]

    if not isinstance(obj, dict):
        return None, [f"case.json 顶层不是对象，而是 {type(obj).__name__}"]
    return obj, errors


def pick_first(obj: Dict[str, Any], keys) -> Tuple[Optional[str], Optional[str]]:
    """按候选键顺序取第一个非空标量字符串，返回 (值, 命中键)。"""
    for key in keys:
        if key not in obj:
            continue
        val = obj[key]
        if isinstance(val, str) and val.strip():
            return val.strip(), key
        if isinstance(val, list) and val and all(isinstance(v, str) for v in val):
            return val[0].strip(), key
        if isinstance(val, dict):
            inner, inner_key = pick_first(val, ("path", "file", "csv", "name", "uri"))
            if inner:
                return inner, f"{key}.{inner_key}"
    return None, None


def resolve_data_path(case: Dict[str, Any], input_dir: str) -> Tuple[Optional[str], str, List[str]]:
    """定位数据文件。

    返回 (绝对路径|None, 来源说明, notes)。
    解析顺序：
      1. case 里的相对路径 —— 相对 input_dir 解析（平台输入都在 /input 下）
      2. 相对路径再试工作目录
      3. 都没有则 None（上层自行决定是 fatal 还是找内联数据）
    """
    notes: List[str] = []
    rel, hit = pick_first(case, DATA_PATH_KEYS)
    if not rel:
        return None, "none", ["case.json 未声明数据文件路径"]

    if os.path.isabs(rel):
        candidates = [rel]
    else:
        candidates = [
            os.path.join(input_dir, rel),
            os.path.join(os.getcwd(), rel),
            os.path.join("/app/work", rel),
        ]

    for cand in candidates:
        if os.path.isfile(cand):
            return os.path.abspath(cand), hit or "unknown", notes
    notes.append(f"数据路径 {rel!r}（字段 {hit}）在所有候选位置都不存在")
    return None, hit or "unknown", notes


def find_inline_data(case: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    """找内联表体（CSV/TSV 文本），返回 (文本, 命中键)。"""
    for key in DATA_INLINE_KEYS:
        val = case.get(key)
        if isinstance(val, str) and ("\n" in val or "," in val or "\t" in val):
            return val, key
        if isinstance(val, list) and val and isinstance(val[0], str):
            return "\n".join(str(v) for v in val), key
    # dataset 字段本身可能是 {"csv_text": ...}
    for key in DATA_PATH_KEYS:
        val = case.get(key)
        if isinstance(val, dict):
            inner, inner_key = find_inline_data(val)
            if inner:
                return inner, f"{key}.{inner_key}"
    return None, None


def get_output_contract(case: Dict[str, Any]) -> Dict[str, Any]:
    """归一 output_contract。

    返回
    ----
    {
      "objects": [...],        # 契约里声明的输出对象（可能是文件路径，也可能是字段名）
      "required_fields": [...],# result.json 必须包含的键
      "raw": <原始值>,
      "found": bool,
      "notes": [...]
    }

    关键判断：README 与历史案例里 output_contract 有两种语义——
    一种列的是 result.json 顶层字段，另一种列的是产物文件路径。
    含 "/" 或以扩展名结尾的按路径处理，否则按字段处理。
    """
    notes: List[str] = []
    raw: Any = None
    found = False
    for key in CONTRACT_KEYS:
        if key in case and case[key] is not None:
            raw = case[key]
            found = True
            notes.append(f"output_contract 来自字段 {key}")
            break

    items = _as_str_list(raw)
    objects: List[str] = []
    required_fields: List[str] = []
    for item in items:
        looks_like_path = ("/" in item) or ("." in os.path.basename(item) and " " not in item)
        if looks_like_path:
            objects.append(item)
        else:
            required_fields.append(item)

    if not found:
        notes.append("case.json 未提供 output_contract，使用内置默认契约")
    return {
        "objects": objects,
        "required_fields": required_fields,
        "raw": raw,
        "found": found,
        "notes": notes,
    }


def get_dictionary(case: Dict[str, Any]) -> Dict[str, Any]:
    """取数据字典，归一成 {列名: 元数据}。

    支持三种形态：
      * {"col": {"unit": "mg/L", "lo": 0, "hi": 10, "type": "numeric"}}
      * [{"name": "col", "unit": "mg/L", ...}]
      * {"fields": [...]}
    """
    for key in DICT_KEYS:
        if key not in case or case[key] is None:
            continue
        return _normalize_dictionary(case[key])
    return {}


def _normalize_dictionary(raw: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if isinstance(raw, dict):
        inner = raw.get("fields") or raw.get("columns") or raw
        if isinstance(inner, dict):
            for col, meta in inner.items():
                out[str(col).strip()] = meta if isinstance(meta, dict) else {"description": str(meta)}
        elif isinstance(inner, list):
            return _normalize_dictionary(inner)
        return out
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                name = entry.get("name") or entry.get("field") or entry.get("column")
                if name:
                    meta = {k: v for k, v in entry.items() if k not in ("name", "field", "column")}
                    out[str(name).strip()] = meta
            elif isinstance(entry, str):
                out[entry.strip()] = {}
    return out


def get_workorder(case: Dict[str, Any]) -> Optional[Any]:
    for key in WORKORDER_KEYS:
        if key in case and case[key]:
            return case[key]
    return None


def summarize_case(case: Dict[str, Any]) -> Dict[str, Any]:
    """给日志/证据用的轻量元信息。不复制大字段。"""
    meta: Dict[str, Any] = {}
    for key in ("case_id", "id", "title", "name", "difficulty", "tags", "version", "seed"):
        if key in case:
            meta[key] = case[key]
    meta["top_level_keys"] = sorted(case.keys())
    return meta


# --------------------------------------------------------------------------
# 主入口：一次解析出脚本需要的一切
# --------------------------------------------------------------------------
class CaseContext:
    """一次运行的全部输入事实。构造过程不抛异常。"""

    def __init__(self, input_path: str = DEFAULT_INPUT) -> None:
        self.input_path = input_path
        self.input_dir = os.path.dirname(os.path.abspath(input_path)) or "."
        self.errors: List[str] = []
        self.notes: List[str] = []
        self.case: Dict[str, Any] = {}
        self.case_id: str = ""
        self.task_md: str = ""
        self.data_path: Optional[str] = None
        self.data_source: str = "none"
        self.inline_data: Optional[str] = None
        self.inline_source: Optional[str] = None
        self.contract: Dict[str, Any] = {}
        self.dictionary: Dict[str, Any] = {}
        self.workorder: Optional[Any] = None

    # -- 解析 ---------------------------------------------------------------
    def load(self) -> "CaseContext":
        case, errs = load_case_json(self.input_path)
        self.errors.extend(errs)
        if case is None:
            # case.json 都读不到：仍未试图把 data 目录里的唯一 csv 当作兜底
            self._fallback_scan()
            self.contract = get_output_contract({})
            return self

        self.case = case
        self.case_id = str(case.get("case_id") or case.get("id") or "").strip()
        if not self.case_id:
            self.errors.append("case.json 缺少 case_id")
            # 保留空串，result.json 里如实空着，但下游仍可运行

        task_rel, _ = pick_first(case, ("task_md", "task", "task_path"))
        task_candidates = []
        if task_rel:
            task_candidates.append(task_rel if os.path.isabs(task_rel) else os.path.join(self.input_dir, task_rel))
        task_candidates.append(DEFAULT_TASK_MD)
        task_candidates.append(os.path.join(self.input_dir, "task.md"))
        for cand in task_candidates:
            try:
                if os.path.isfile(cand):
                    with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                        self.task_md = fh.read()
                    self.notes.append(f"task.md 读取自 {cand}")
                    break
            except OSError as exc:
                self.notes.append(f"task.md 读取失败 {cand}: {exc}")
        if not self.task_md:
            self.notes.append("未找到 task.md，仅依赖 case.json 与数据字典")

        self.data_path, self.data_source, notes = resolve_data_path(case, self.input_dir)
        self.notes.extend(notes)

        self.inline_data, self.inline_source = find_inline_data(case)
        if self.data_path is None and self.inline_data is None:
            self._fallback_scan()
        if self.data_path is None and self.inline_data is None:
            self.errors.append("未能定位任何数据来源（无文件路径、无内联表体）")

        self.contract = get_output_contract(case)
        self.notes.extend(self.contract.get("notes", []))
        self.dictionary = get_dictionary(case)
        self.workorder = get_workorder(case)
        if self.dictionary:
            self.notes.append(f"数据字典覆盖 {len(self.dictionary)} 个字段")
        else:
            self.notes.append("无数据字典，字段语义仅靠表头与启发式规则推断")
        return self

    def _fallback_scan(self) -> None:
        """最后兜底：input 目录下唯一的表格文件当作数据源。"""
        try:
            if not os.path.isdir(self.input_dir):
                return
            names = sorted(os.listdir(self.input_dir))
        except OSError:
            return
        tables = [n for n in names if n.lower().endswith((".csv", ".tsv", ".txt", ".xlsx"))]
        if len(tables) == 1:
            self.data_path = os.path.abspath(os.path.join(self.input_dir, tables[0]))
            self.data_source = "fallback_scan"
            self.notes.append(f"case.json 未声明数据路径，兜底使用目录内唯一表格 {tables[0]}")
        elif len(tables) > 1:
            self.notes.append(f"目录内有多个候选表格，未自动选择: {tables}")

    # -- 便捷属性 -----------------------------------------------------------
    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def budget(self) -> Dict[str, Any]:
        raw = self.case.get("budget") if isinstance(self.case, dict) else None
        base = {"model_requests": 64, "seconds": 900, "tokens_per_response": 16384}
        if isinstance(raw, dict):
            base.update({k: raw[k] for k in base if k in raw})
        return base


def load_context(input_path: str = DEFAULT_INPUT) -> CaseContext:
    return CaseContext(input_path).load()


def dump_json(obj: Any, path: str) -> bool:
    """原子写 JSON：先写 .tmp 再替换，避免半成品覆盖上一次的好结果。"""
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2, sort_keys=False, default=str)
            fh.write("\n")
        os.replace(tmp, path)
        return True
    except OSError:
        return False
