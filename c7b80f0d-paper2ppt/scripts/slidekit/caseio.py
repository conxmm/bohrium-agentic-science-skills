"""case.json 读取 / output_contract 校验 / result.json 诚实落盘。

契约要点（SKILL_CONTRACT §1、§7）：
  * 平台只注入 /input/case.json 与 /input/task.md，Skill 看不到本仓库的 task.md；
  * result.json 必须含 case_id + 该案例 output_contract 的全部字段；
  * status 必须诚实：ok / partial / failed，失败也要写出部分结果而不是抛 traceback；
  * 不许编造：没跑过的检查不写进 evidence，没算出的数字不填。

本模块因此做三件事：
  1. 宽容读取 case.json（路径不存在 / 空文件 / JSON 损坏 / 字段缺失都有明确降级）；
  2. 把 output_contract 里声明的字段逐个"担保"到 result.json（缺的补空壳并记 uncertainty）；
  3. 一个 attach_contract() 在写盘前做最终校验，并把未满足项写进 uncertainty。
"""

from __future__ import annotations

import json
import os
import traceback
from pathlib import Path

#: 契约通用骨架的必备字段
RESULT_SKELETON = {
    "case_id": None,
    "status": "failed",
    "summary": "",
    "main_result": {},
    "evidence": [],
    "artifacts": [],
    "rules_applied": [],
    "uncertainty": [],
    "changes": [],
}

STATUS_VALUES = ("ok", "partial", "failed")


class CaseError(RuntimeError):
    """case.json 不可用（缺失/空/损坏）。"""


# ---------------------------------------------------------------- 读取

def find_case_json(explicit: str | None = None) -> Path | None:
    """按优先级找 case.json：显式参数 → /input/case.json → ./case.json。"""
    cands = []
    if explicit:
        cands.append(Path(explicit))
    cands += [Path("/input/case.json"), Path("input/case.json"),
              Path("case.json"), Path("./_case.json")]
    for c in cands:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def load_case(explicit: str | None = None) -> tuple[dict, dict]:
    """返回 (case, meta)。meta 记录来源与容错情况，写进 result.json。"""
    meta = {"path": None, "found": False, "warnings": [], "raw_bytes": 0}
    p = find_case_json(explicit)
    if p is None:
        meta["warnings"].append(
            "未找到 case.json（试过 --input、/input/case.json、./case.json）；"
            "将按空 case 处理，case_id 置为 unknown")
        return {}, meta

    meta["path"] = str(p)
    meta["found"] = True
    try:
        raw = p.read_bytes()
        meta["raw_bytes"] = len(raw)
    except OSError as exc:
        raise CaseError(f"case.json 读取失败: {exc}") from exc

    if not raw.strip():
        meta["warnings"].append("case.json 为空文件（0 字节或全空白）")
        return {}, meta

    for enc in ("utf-8-sig", "utf-8", "gbk", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            text = None
    if text is None:
        meta["warnings"].append("case.json 编码无法识别（utf-8/gbk/latin-1 均失败）")
        return {}, meta

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        meta["warnings"].append(f"case.json JSON 解析失败: {exc}")
        raise CaseError(f"case.json 不是合法 JSON: {exc}") from exc

    if isinstance(data, list):
        # 有些投递是多 case 数组 → 取第一个并记录
        meta["warnings"].append("case.json 顶层是数组，取第 1 个元素作为本 case")
        data = data[0] if data else {}
    if not isinstance(data, dict):
        raise CaseError("case.json 顶层既不是对象也不是数组")

    # 常见的"case 包了一层"的形状
    if "case" in data and isinstance(data["case"], dict) and "case_id" not in data:
        meta["warnings"].append("case.json 顶层是 {case:{...}}，已展开内部 case")
        data = data["case"]

    if not data.get("case_id") and data.get("id"):
        meta["warnings"].append("case.json 缺 case_id，已用 id 回填")
        data["case_id"] = data["id"]

    return data, meta


def case_id_of(case: dict, fallback: str = "unknown") -> str:
    for k in ("case_id", "caseId", "id", "slug"):
        v = case.get(k)
        if v:
            return str(v)
    return fallback


def output_contract_of(case: dict) -> dict:
    """读出 output_contract；支持 dict（字段→说明）与 list（字段名列表）两种形状。"""
    oc = case.get("output_contract") or case.get("outputContract") or {}
    if isinstance(oc, dict):
        return oc
    if isinstance(oc, list):
        return {str(x): "" for x in oc}
    return {}


# ---------------------------------------------------------------- 找输入材料

_MATERIAL_KEYS = ("paper_path", "paper", "source", "source_path", "input",
                  "material", "materials", "document", "pdf", "docx", "text")


def find_material(case: dict, workdir_hint: str | None = None) -> tuple[str | None, list]:
    """从 case.json 里挖出论文/材料路径。允许相对路径相对 case.json 所在目录解析。"""
    warnings = []
    candidates: list[str] = []

    def _dig(obj, depth=0):
        if depth > 4 or not isinstance(obj, (dict, list)):
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, str) and (k.lower() in _MATERIAL_KEYS
                                           or k.lower().endswith("_path")):
                    candidates.append(v)
                elif isinstance(v, str) and k.lower() in ("files", "file"):
                    candidates.append(v)
                else:
                    _dig(v, depth + 1)
        else:
            for v in obj:
                _dig(v, depth + 1)

    _dig(case)

    bases = []
    if case.get("__case_dir__"):
        bases.append(Path(case["__case_dir__"]))
    if workdir_hint:
        bases += [Path(workdir_hint), Path(workdir_hint) / "input"]
    bases += [Path("/input"), Path("."), Path("./input")]

    for c in candidates:
        p = Path(c)
        if p.is_absolute() and p.is_file():
            return str(p), warnings
        for b in bases:
            q = b / c
            if q.is_file():
                return str(q), warnings
    if candidates:
        warnings.append(f"case.json 里写了材料路径但文件都不存在: {candidates[:4]}")
    else:
        warnings.append("case.json 里没有可识别的材料路径字段")

    # 兜底：在输入目录里找唯一一份 pdf/docx/txt/md 材料
    for b in bases[:3]:
        if not b.is_dir():
            continue
        hits = [f for f in b.rglob("*")
                if f.is_file() and f.suffix.lower() in
                (".pdf", ".docx", ".txt", ".md", ".json")
                and f.name.lower() not in ("case.json", "task.md")]
        if len(hits) == 1:
            warnings.append(f"按唯一候选兜底选用材料: {hits[0].name}")
            return str(hits[0]), warnings
        if len(hits) > 1:
            # 多个候选时优先论文类
            pref = [h for h in hits if h.suffix.lower() in (".pdf", ".docx")]
            if len(pref) == 1:
                warnings.append(f"多份材料中按类型优先级选用: {pref[0].name}")
                return str(pref[0]), warnings
            warnings.append(f"输入目录有多份材料且无法区分: {[h.name for h in hits[:6]]}")
            break
    return None, warnings


# ---------------------------------------------------------------- result.json

def new_result(case: dict, *, status: str = "failed", summary: str = "") -> dict:
    r = json.loads(json.dumps(RESULT_SKELETON))
    r["case_id"] = case_id_of(case)
    r["status"] = status if status in STATUS_VALUES else "failed"
    r["summary"] = summary
    return r


def _shape_default(field_name: str):
    if field_name in ("evidence", "artifacts", "rules_applied", "uncertainty", "changes"):
        return []
    if field_name in ("main_result",):
        return {}
    return ""


def attach_contract(result: dict, contract: dict, source: dict | None = None) -> dict:
    """确保 contract 声明的每个字段都出现在 result 里；缺失项计入 uncertainty。

    `source`（一般是 main_result）先做一次按名映射，把已经算出来的值直接顶到顶层，
    避免出现"值明明算出来了，contract 字段却是空壳"的情况。
    """
    src = source if source is not None else {}
    missing = []
    mapped = []
    for field_name in contract:
        if field_name in result and result[field_name] not in (None, "", [], {}):
            continue
        if field_name in result and field_name in src:
            result[field_name] = src[field_name]
            mapped.append(field_name)
            continue
        if field_name in src:
            result[field_name] = src[field_name]
            mapped.append(field_name)
        elif field_name not in result:
            result[field_name] = _shape_default(field_name)
            missing.append(field_name)
        else:
            missing.append(field_name)
    if missing:
        result.setdefault("uncertainty", []).append({
            "about": "output_contract 字段覆盖",
            "why": f"contract 声明但本次未能产出实质内容的字段: {missing}",
            "handling": "已按契约形状补空壳并在此声明，未编造内容",
        })
    result.setdefault("contract_coverage", {})
    got = [f for f in contract if result.get(f) not in (None, "", [], {})]
    result["contract_coverage"] = {
        "declared": list(contract.keys()),
        "filled": got,
        "mapped_from_main_result": mapped,
        "missing": missing,
        "ratio": round(len(got) / max(1, len(contract)), 3) if contract else 1.0,
    }
    return result


def add_uncertainty(result: dict, about: str, why: str, handling: str) -> None:
    result.setdefault("uncertainty", []).append(
        {"about": about, "why": why, "handling": handling})


def add_rule(result: dict, rule: str, target: str, effect) -> None:
    result.setdefault("rules_applied", []).append(
        {"rule": rule, "target": target, "effect": effect})


def add_change(result: dict, round_no: int, what: str, why: str) -> None:
    result.setdefault("changes", []).append(
        {"round": round_no, "what": what, "why": why})


def downgrade_status(result: dict, to: str, reason: str) -> None:
    order = {"failed": 0, "partial": 1, "ok": 2}
    if to not in order:
        return
    if order.get(result.get("status", "failed"), 0) > order[to]:
        result["status"] = to
        add_uncertainty(result, "status 降级", reason,
                        f"如实标记为 {to}，不把部分结果说成完整结果")


def write_result(result: dict, out_dir: str | Path, *, contract: dict | None = None,
                 source: dict | None = None, pretty: bool = True) -> Path:
    """写 /app/output/result.json。任何情况下都不抛异常（失败也要有文件）。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if contract is not None:
        result = attach_contract(
            result, contract,
            source=source if source is not None else result.get("main_result"))
    if result.get("status") not in STATUS_VALUES:
        result["status"] = "failed"
    path = out / "result.json"
    with path.open("w", encoding="utf-8") as fh:
        if pretty:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        else:
            json.dump(result, fh, ensure_ascii=False)
    return path


def write_failure(case: dict, out_dir: str | Path, exc: BaseException,
                  *, summary: str | None = None, contract: dict | None = None,
                  stage: str = "unknown") -> Path:
    """把异常写成 status=failed 的 result.json，绝不把 traceback 直接抛给平台。"""
    result = new_result(case, status="failed",
                        summary=summary or f"运行在阶段 {stage} 失败，已保留可诊断信息")
    result["main_result"] = {"stage": stage, "error_type": type(exc).__name__,
                             "error": str(exc)[:2000]}
    add_uncertainty(result, "运行失败",
                    f"阶段 {stage} 抛出 {type(exc).__name__}: {str(exc)[:400]}",
                    "写出 failed 状态与错误摘要，不产出伪造结果")
    result["traceback_tail"] = traceback.format_exc()[-1500:]
    return write_result(result, out_dir, contract=contract)


def probe_environment() -> dict:
    """真实记录运行环境（版本、可用渲染器、字体），写进 result.json。"""
    from . import render

    env = {
        "python": None,
        "pptx": None,
        "pillow": None,
        "platform": os.name,
    }
    import sys

    env["python"] = sys.version.split()[0]
    try:
        import pptx

        env["pptx"] = pptx.__version__
    except Exception:
        env["pptx"] = None
    try:
        import PIL

        env["pillow"] = PIL.__version__
    except Exception:
        env["pillow"] = None
    env["renderers"] = render.probe_renderers()
    return env
