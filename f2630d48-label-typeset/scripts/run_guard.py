#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_guard — 平台入口的"绝不 traceback"层。

平台契约里最硬的一条：**任何情况下都要写出 async result.json**。
所以真正的工作函数包在 ``guarded_main`` 里：

* 成功 → status=ok（或 partial，由工作函数自己降级）
* 工作函数抛异常 → status=failed + error 摘要 + 已完成的 artifacts 照旧落盘
* 连参数解析都失败 → 仍然写一份 failed 的 result.json

它同时负责 result.json 的**字段完备性**：case_id / status / summary /
main_result / evidence / artifacts / rules_applied / uncertainty / changes
缺一个都补齐，并在 ``completeness`` 里写清哪些是补的。
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

RESULT_FIELDS = ("case_id", "status", "summary", "main_result", "evidence",
                 "artifacts", "rules_applied", "uncertainty", "changes")


def write_result(out_dir: Path, payload: dict) -> None:
    """原子写 result.json（先写临时文件再替换，防止半截文件）。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filled = normalize(payload)
    tmp = out_dir / "result.json.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(filled, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    tmp.replace(out_dir / "result.json")


def normalize(payload: dict) -> dict:
    p = dict(payload or {})
    missing = [k for k in RESULT_FIELDS if k not in p]
    p.setdefault("case_id", p.get("case_id") or "unknown-case")
    p.setdefault("status", "failed")
    if p["status"] not in ("ok", "partial", "failed"):
        p.setdefault("uncertainty", []).append({
            "about": "status", "why": f"非法取值 {p['status']}",
            "handling": "已归一化为 failed"})
        p["status"] = "failed"
    p.setdefault("summary", "")
    p.setdefault("main_result", {})
    p.setdefault("evidence", [])
    p.setdefault("artifacts", [])
    p.setdefault("rules_applied", [])
    p.setdefault("uncertainty", [])
    p.setdefault("changes", [])
    p.setdefault("completeness", {})
    p["completeness"]["missing_fields_filled"] = missing
    p["completeness"]["filled_by_guard"] = bool(missing)
    return p


def failure_result(case_id: str, exc: BaseException, stage: str,
                   artifacts: list | None = None, extra_uncertainty: list | None = None) -> dict:
    msg = f"{type(exc).__name__}: {exc}"
    return {
        "case_id": case_id or "unknown-case",
        "status": "failed",
        "summary": f"执行失败于阶段 `{stage}`：{msg}",
        "main_result": {},
        "evidence": [],
        "artifacts": artifacts or [],
        "rules_applied": [],
        "uncertainty": [{
            "about": f"stage:{stage}",
            "why": msg,
            "handling": "已保留失败前生成的文件并写出 failed 状态，不伪造成功结果",
        }] + (extra_uncertainty or []),
        "changes": [],
        "error": {"type": type(exc).__name__, "message": str(exc)[:2000],
                  "stage": stage, "traceback_tail": traceback.format_exc()[-1800:]},
    }


def guarded_main(work, argv: list[str] | None = None) -> int:
    """统一入口：解析 --input/--out，跑 work(case_in, in_dir, out_dir)，兜住一切异常。"""
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--input", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--task", default="")
    ap.add_argument("--style", default="")
    ap.add_argument("--assets", default="")
    ap.add_argument("--icons", default="")
    ap.add_argument("--figures", nargs="*", default=None,
                    help="增量渲染：只重渲这些 figure_id（缺省渲染全部）")
    ap.add_argument("--lang", default="", choices=["", "zh", "en", "bilingual"],
                    help="强制语言版本（默认按案例/task.md 判定）")
    ap.add_argument("--typo", default="", help="typography 配置路径（缺省用包内模板）")
    ap.add_argument("--rules", default="", help="标签修正规则路径（缺省用包内模板）")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args, unknown = ap.parse_known_args(argv)

    out_dir = Path(args.out)
    in_path = Path(args.input)
    case_id = "unknown-case"
    stage = "read_input"
    try:
        case = _load_json(in_path)
        if isinstance(case, dict) and case.get("case_id"):
            case_id = str(case["case_id"])
        stage = "work"
        result = work(case, in_path, out_dir, args)
        if result is None:
            result = failure_result(case_id, RuntimeError("work() 返回 None"), "work")
        result.setdefault("case_id", case_id)
        write_result(out_dir, result)
        print(json.dumps({"ok": result.get("status") == "ok",
                          "status": result.get("status"),
                          "out": str(out_dir / "result.json")},
                         ensure_ascii=False))
        return 0 if result.get("status") in ("ok", "partial") else 1
    except BaseException as exc:  # noqa: BLE001 - 平台要求兜住一切
        res = failure_result(case_id, exc, stage)
        try:
            write_result(out_dir, res)
            print(json.dumps({"ok": False, "status": "failed",
                              "error": f"{type(exc).__name__}: {exc}"[:400],
                              "out": str(out_dir / "result.json")}, ensure_ascii=False))
        except OSError as exc2:  # 连结果目录都写不了
            print(json.dumps({"ok": False, "status": "failed",
                              "error": f"无法写出 result.json: {exc2}"},
                             ensure_ascii=False), file=sys.stderr)
        return 1


def _load_json(path: Path):
    if not Path(path).exists():
        raise FileNotFoundError(f"输入文件不存在: {path}")
    raw = Path(path).read_bytes()
    for enc in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return json.loads(raw.decode(enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    raise ValueError(f"输入不是合法 JSON（已尝试 utf-8/utf-8-sig/gb18030）: {path}")
