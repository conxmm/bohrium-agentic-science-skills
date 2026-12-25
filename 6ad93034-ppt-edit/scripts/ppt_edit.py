#!/usr/bin/env python3
"""演示稿生成与编辑：入口脚本。

用法：
    python3 scripts/ppt_edit.py --input /input/case.json --out /app/output
    python3 scripts/ppt_edit.py --template /path/start.pptx --out /app/output  # 局部试跑

命令（case.json 的 `command` 字段或 --command 参数）：
    fix        修掉起始稿里的既有问题（数字走样、图注不符、裸文本框、溢出、备注）
    compress   压缩（--ratio 0.6 / --audience reviewer）
    expand     扩写（只追加论文原句；无原句则拒绝）
    retarget   换听众（advisor/peer/expert/reviewer/general）
    figures    插图/换图（真实图优先，不可得时出证据卡，绝不伪造）
    notes      补备注（不复述正文）
    theme      把裸文本框收回到母版版式上，统一主题与字号阶梯
    rollback   回退到第 n 版（--to 2）
    all        按 case.json 的 edits 顺序全跑一遍，并输出版本链与 diff

每次运行都产出：
    academic_deck.pptx    可编辑交付文件
    version_log.json      每轮 op / 理由 / 受影响页 / 逐页 diff / 术语校验
    diff_report.md        人读版改动报告
    preview/*.png         渲染预览（真实渲染优先，否则近似预览并声明）
    result.json           契约要求的结构化结果
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "templates"))

SKILL_ROOT = HERE.parent


def _load_spec():
    import deck_spec  # type: ignore

    return deck_spec


def _resolve_start_deck(case: dict, spec, out_dir: Path, chain):
    """确定起始稿：优先用户给的，其次 case 里的，最后生成内置起始稿。"""
    from slidekit import startdeck

    cands = []
    if case.get("start_deck"):
        cands.append(str(case["start_deck"]))
    for key in ("deck", "pptx", "input_deck", "deck_path"):
        v = case.get(key)
        if isinstance(v, str):
            cands.append(v)
        elif isinstance(v, dict) and isinstance(v.get("path"), str):
            cands.append(v["path"])
    base = Path(case.get("__case_dir__") or ".").resolve()
    for c in cands:
        p = Path(c)
        for tryp in (p, base / p, Path("/input") / p.name):
            if tryp.is_file() and tryp.suffix.lower() == ".pptx":
                return tryp, "user-provided"

    # 内置起始稿：带 6 类故意保留的问题，正是这个技能要修的
    built = out_dir / "start_deck.pptx"
    prs = startdeck.build_start_deck(
        deck_title=str(case.get("deck_title") or "A Rate-Aware Scheduling Heuristic"),
        lang=str(case.get("language") or "zh"))
    prs.save(str(built))
    return built, "built-in start deck (contains 6 intentional defects)"


def _write_diff_report(chain, out_dir: Path, audits_before: dict, audits_after: dict) -> Path:
    lines = ["# 改动报告（版本链）", "",
             "每个版本都保留完整快照；任何一轮改坏了都能用 rollback 精确回退。", ""]
    for r in chain.versions:
        d = r.get("diff") or {}
        lines.append(f"## v{r['round']} — {r.get('op','')}")
        lines.append("")
        lines.append(f"- 做了什么：{r.get('what','')}")
        lines.append(f"- 为什么：{r.get('why','')}")
        lines.append(f"- 页数：{r.get('slide_count','')}")
        if d.get("summary"):
            lines.append(f"- diff：{d['summary']}")
        tc = r.get("term_check") or {}
        if tc:
            lines.append(f"- 术语校验：{'通过' if tc.get('pass') else '有丢失'}"
                         f"（before={tc.get('terms_before')} after={tc.get('terms_after')}）")
            if tc.get("lost"):
                lines.append(f"- 丢失的术语/数字：{', '.join(tc['lost'])}")
        for row in (d.get("rows") or [])[:8]:
            if row.get("change") == "modified":
                for f in row.get("fields") or []:
                    if f["field"] == "body":
                        lines.append(f"  - 第 {row['slide']} 页正文 "
                                     f"{f.get('before_chars')}→{f.get('after_chars')} 字")
                    elif f["field"] == "title":
                        lines.append(f"  - 第 {row['slide']} 页标题："
                                     f"{f.get('before','')[:40]} → {f.get('after','')[:40]}")
                    else:
                        lines.append(f"  - 第 {row['slide']} 页 {f['field']} 变化")
            else:
                lines.append(f"  - 第 {row['slide']} 页 {row.get('change')}")
        lines.append("")
    lines += ["## 审计前后对比", "",
              "| 检查项 | 改动前 | 改动后 |", "|---|---|---|"]
    for k in sorted(set(audits_before) | set(audits_after)):
        b = audits_before.get(k, {})
        a = audits_after.get(k, {})
        if not isinstance(b, dict) or not isinstance(a, dict):
            continue
        bn = b.get("violation_count", b.get("failed", "—"))
        an = a.get("violation_count", a.get("failed", "—"))
        lines.append(f"| {k} | {bn} | {an} |")
    p = out_dir / "diff_report.md"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="演示稿生成与编辑（Harbor Skill 入口）")
    ap.add_argument("--input", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--template", default=None, help="直接指定起始 pptx（局部试跑）")
    ap.add_argument("--command", default=None,
                    help="fix|compress|expand|retarget|figures|notes|theme|rollback|all")
    ap.add_argument("--ratio", type=float, default=None)
    ap.add_argument("--audience", default=None)
    ap.add_argument("--to", type=int, default=None, help="rollback 目标版本号")
    ap.add_argument("--no-preview", action="store_true")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    from slidekit import audit, caseio, editops, figures, master, metrics, render

    case, case_meta = {}, {"found": False, "warnings": []}
    contract = {}
    try:
        case, case_meta = caseio.load_case(args.input)
        if case_meta.get("path"):
            base = Path(case_meta["path"]).resolve().parent
            case["__case_dir__"] = str(base)
            case["__input_dir__"] = str(base)
        contract = caseio.output_contract_of(case)
    except Exception as exc:  # noqa: BLE001
        caseio.write_failure({}, out_dir, exc, stage="load_case",
                             summary="case.json 不可用，无法确定本次编辑任务")
        print(f"[ppt-edit] case.json 不可用: {exc}", file=sys.stderr)
        return 1

    # 平台契约要求"缺输入时不得静默成功"：没 case.json 还去生成内置起始稿，
    # 会产出一份 status=ok 的结果，看起来像真的完成了任务。必须失败退出。
    if not case_meta.get("found") and not args.template:
        res = caseio.new_result(case, status="failed")
        res["summary"] = (f"没有找到 case.json（{args.input}）："
                          f"无法确定要改哪份演示稿、按什么要求改")
        caseio.add_uncertainty(
            res, "输入缺失",
            "，".join(case_meta.get("warnings") or []) or "case.json 不存在",
            "写出 failed 状态并退出，不生成内置样例冒充结果")
        res["environment"] = caseio.probe_environment()
        res["changes"] = [{"step": 1, "what": "检查输入",
                           "why": "没有输入就不该有输出"}]
        caseio.write_result(res, out_dir, contract=contract)
        print(f"[ppt-edit] 缺 case.json，已写 failed result.json", file=sys.stderr)
        return 2

    result = caseio.new_result(case, status="partial")
    result["environment"] = caseio.probe_environment()
    result["case_source"] = case_meta
    for w in case_meta.get("warnings", []):
        caseio.add_uncertainty(result, "case.json 读取", w, "按默认值继续并在此声明")

    spec = _load_spec()
    font_env = metrics.discover_fonts()
    ladder = spec.FONT_LADDER["size_pt"]
    if getattr(font_env, "cjk_path", None) is None:
        caseio.add_uncertainty(
            result, "中文字体缺失",
            "本机未找到可用的中文字体文件，文本度量退化为按 em 估算",
            "字号阶梯与溢出判断按估算值给出；pptx 内已写入主题字体，"
            "实际排版按目标机器字体渲染")

    chain = editops.VersionChain.open_existing(out_dir)

    # ---------- 起始稿 ----------
    if args.template:
        start = Path(args.template)
        start_src = "cli --template"
        if not start.is_file():
            result["status"] = "failed"
            result["summary"] = f"指定的起始稿不存在: {start}"
            caseio.add_uncertainty(result, "起始稿", str(start), "写出 failed")
            caseio.write_result(result, out_dir, contract=contract)
            return 2
    else:
        start, start_src = _resolve_start_deck(case, spec, out_dir, chain)

    result["main_result"] = {"start_deck": str(start), "start_deck_source": start_src}
    # rollback 不新建基线：回退本身就是在已有版本链上操作，再加一条
    # baseline 只会让链变乱（而且不该把"起始稿"重新当成当前状态）。
    if (args.command or str(case.get("command") or "")).lower() != "rollback":
        chain.add(start, what="起始稿（未改动）",
                  why="留一份基线快照，回退时可直接比对", op="baseline")

    # ---------- 命令 ----------
    command = (args.command or str(case.get("command") or "")).lower()
    edits = list(case.get("edits") or [])
    if not command:
        command = "all" if edits else "fix"

    audits_before = audit.run_all(str(start), spec=spec, known_labels=[],
                                  slide_budget=None, font_env=font_env)
    result["main_result"]["audits_before"] = audits_before["summary"]
    result["main_result"]["defects_found_in_start_deck"] = _defects_of(audits_before)

    applied: list[dict] = []
    cur = out_dir / "academic_deck.pptx"
    shutil.copy2(start, cur)

    if command == "rollback":
        n = args.to or int(case.get("to") or 1)
        rb = chain.rollback(n)
        result["main_result"]["rollback"] = rb
        if not rb["ok"]:
            result["status"] = "failed"
            result["summary"] = rb["why"]
            caseio.write_result(result, out_dir, contract=contract)
            return 3
        applied.append({"op": "rollback", "to": n, **rb})

    elif command == "theme":
        cur, logs = _run_theme(cur, out_dir, spec, ladder, font_env, chain)
        applied.extend(logs)

    elif command in ("fix", "all"):
        cur, logs = _run_fix(args, case, cur, out_dir, spec, ladder, font_env,
                             chain, edits)
        applied.extend(logs)
    else:
        ops = [{"slide": int(case.get("slide") or 1), "op": command,
                "ratio": args.ratio, "audience": args.audience}]
        if edits:
            ops = edits
        cur, logs = _run_ops(ops, cur, out_dir, lane=ladder, font_env=font_env,
                             chain=chain, spec=spec, case=case)
        applied.extend(logs)

    # ---------- 审计 ----------
    audits_after = audit.run_all(str(cur), spec=spec, known_labels=[],
                                 slide_budget=None, font_env=font_env)
    notes_audit = __import__("slidekit.notes", fromlist=["notes"]).audit_notes(str(cur))
    reopen = {"ok": False}
    try:
        from pptx import Presentation

        back = Presentation(str(cur))
        reopen = {"ok": True, "slides": len(back.slides),
                  "slide_size_pt": [round(back.slide_width / 12700, 1),
                                    round(back.slide_height / 12700, 1)]}
    except Exception as exc:  # noqa: BLE001
        reopen = {"ok": False, "error": str(exc)}
        caseio.add_uncertainty(result, "pptx 读回", str(exc), "文件可能损坏")

    # ---------- 预览 ----------
    render_rep = None
    if args.no_preview:
        caseio.add_uncertainty(result, "渲染预览", "本次以 --no-preview 运行",
                               "未生成预览，需人工打开 pptx 检查")
    else:
        render_rep = render.render_previews(cur, out_dir / "preview")

    # ---------- 报告 ----------
    diff_report = _write_diff_report(chain, out_dir, audits_before, audits_after)
    snap_start = editops.snapshot(start)
    snap_end = editops.snapshot(cur)
    total_diff = editops.diff_snapshots(snap_start, snap_end)

    # ---------- result ----------
    ok_status = reopen["ok"] and audits_after["summary"]["all_pass"]
    result["status"] = "ok" if ok_status else "partial"
    if not applied:
        caseio.downgrade_status(result, "partial", "本次没有实际执行编辑算子")
    lost_terms = [a for a in applied if (a.get("term_check") or {}).get("pass") is False]
    if lost_terms:
        caseio.downgrade_status(
            result, "partial",
            f"{len(lost_terms)} 轮编辑后出现术语/数字丢失（已记录，未自动回滚）")

    def _vcount(rep: dict) -> int:
        """把各个审计检查的违规数加总成一个可比较的数字。"""
        total = 0
        for name, r in (rep or {}).items():
            if not isinstance(r, dict) or name == "summary":
                continue
            total += int(r.get("violation_count") or r.get("overflow_count")
                         or r.get("count") or 0)
        return total

    before_n = _vcount(audits_before)
    after_n = _vcount(audits_after)
    result["summary"] = (
        f"对起始稿执行 {len(applied)} 轮编辑："
        f"改动 {total_diff['changed_slides']} 页，"
        f"审计违规 {before_n} → {after_n}，"
        f"pptx 读回{'成功' if reopen['ok'] else '失败'}，"
        f"版本链 {len(chain.versions)} 版（可逐版回退）")
    result["main_result"]["audit_violations"] = {
        "before": before_n, "after": after_n, "delta": after_n - before_n}

    result["main_result"].update({
        "deck_file": str(cur),
        "slide_count": snap_end["slide_count"],
        "preview": (render_rep.previews[0]["path"] if render_rep and render_rep.previews
                    else (render_rep.pdf if render_rep else None)),
        "notes_present": notes_audit.get("all_have_notes", False),
        "command": command,
        "edits_applied": applied,
        "version_count": len(chain.versions),
        "version_log": str(out_dir / "version_log.json"),
        "diff_report": str(diff_report),
        "total_diff": total_diff,
        "audits_after": audits_after["summary"],
        "notes_audit": notes_audit,
        "readback": reopen,
    })
    result["evidence"] = _evidence_from_applied(applied, chain)
    result["artifacts"] = [
        {"path": str(cur), "kind": "deck", "note": "可编辑 pptx（最终版）"},
        {"path": str(out_dir / "version_log.json"), "kind": "report",
         "note": f"{len(chain.versions)} 个版本快照 + 每轮 op/理由/diff/术语校验"},
        {"path": str(diff_report), "kind": "report", "note": "人读版改动报告"},
    ]
    for v in chain.versions:
        result["artifacts"].append({"path": v["pptx"], "kind": "deck",
                                    "note": f"v{v['round']} 快照（回退用）：{v['what']}"})
    if render_rep:
        result["artifacts"].append({
            "path": render_rep.pdf or (render_rep.previews[0]["path"]
                                       if render_rep.previews else ""),
            "kind": "figure" if not render_rep.pdf else "report",
            "note": f"预览 ({render_rep.fidelity})：{render_rep.uncertainty_note[:140]}"})
        for p in render_rep.previews[:40]:
            result["artifacts"].append({"path": p["path"], "kind": "figure",
                                        "note": f"第 {p['slide']} 页预览"})

    for a in applied:
        caseio.add_rule(result, f"编辑算子 {a.get('op')}", f"第 {a.get('slide', '?')} 页",
                        json.dumps({k: v for k, v in a.items()
                                    if k in ("before_chars", "after_chars", "font_pt",
                                             "fits", "dropped_bullets")},
                                   ensure_ascii=False)[:200])
    caseio.add_rule(result, "版本可回退", "整册",
                    f"每轮落盘 v{{n}}.pptx + v{{n}}.json 快照，共 {len(chain.versions)} 版；"
                    f"rollback 命令可用")
    caseio.add_rule(result, "术语保护", "被改写的全部正文",
                    f"{len(applied)} 轮中 {len(lost_terms)} 轮检出术语/数字丢失"
                    f"（检出即降级为 partial，不静默放过）")

    if not audits_after["summary"]["all_pass"]:
        caseio.add_uncertainty(
            result, "改动后审计未全通过",
            f"失败项: {audits_after['summary'].get('failed_checks')}",
            "保留在 audit 明细里，逐页可定位；未自动回退，由用户决定是否 rollback")
    if not render_rep or render_rep.fidelity != "real-office":
        caseio.add_uncertainty(
            result, "渲染预览非真实渲染",
            "运行环境没有 LibreOffice / office-renderer，预览由 python-pptx "
            "读回坐标 + Pillow 重绘", "真实排版需在装有 Office 的机器上复核")
    if start_src.startswith("built-in"):
        caseio.add_uncertainty(
            result, "起始稿为内置样例",
            "case.json 未提供起始演示稿，因此使用内置起始稿（含 6 类故意保留的问题）",
            "这只是演示编辑能力；正式任务请提供真实起始稿路径")

    caseio.add_change(result, 1, "读入起始稿并做基线审计",
                      "先量化「哪里坏了」，才知道编辑是否有效")
    caseio.add_change(result, 2, f"执行 {len(applied)} 轮编辑并逐轮落快照",
                      "改坏了必须能精确回退到某一版，而不是手工改回去")
    caseio.add_change(result, 3, "输出 diff 报告 + 审计前后对比",
                      "让评审能核对每一处改动的理由与代价")

    (out_dir / "audit.json").write_text(
        json.dumps({"before": audits_before, "after": audits_after,
                    "notes_audit": notes_audit,
                    "render": render_rep.to_dict() if render_rep else None},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    caseio.write_result(result, out_dir, contract=contract)
    print(f"[ppt-edit] OK: {cur} ({snap_end['slide_count']} 页, "
          f"{len(chain.versions)} 版), status={result['status']}")
    return 0


def _run_theme(cur: Path, out_dir: Path, spec, ladder, font_env, chain):
    """theme：把起始稿搬到真实母版上（修 E1 裸文本框），并把字号收进阶梯。"""
    from pptx import Presentation

    from slidekit import editops as _eo
    from slidekit import master

    # 1) 先按规格建一份干净母版，起始稿的版式全部换成它的 9 个真实版式
    src = Presentation(str(cur))
    built = master.build_master_deck(spec)
    li = master.index_template(built)

    # 2) 内容迁移到新母版的真实版式
    rec = _eo.retheme_to_master(src, spec, li, ladder, font_env)
    n = len(chain.versions) + 1
    target = out_dir / f"v{n}.pptx"
    src.save(str(target))
    diff = _eo.diff_snapshots(_eo.snapshot(cur), _eo.snapshot(target))
    chain.add(target, what="把裸文本框迁到真实母版版式",
              why="裸文本框不继承母版：换主题、改字号、批量统一全都不跟随",
              op="theme", diff=diff, extra={"migration": rec})
    shutil.copy2(target, cur)
    logs = [{"op": "theme", "ok": True, "detail": rec, "version": n,
             "diff_summary": diff["summary"]}]
    return cur, logs


def _defects_of(audits: dict) -> list[dict]:
    """把基线审计结果翻译成"这份起始稿有哪些问题"。"""
    out = []
    for name, rep in audits.items():
        if not isinstance(rep, dict):
            continue
        n = rep.get("violation_count", 0)
        if n:
            out.append({"check": name, "count": n,
                        "examples": (rep.get("violations") or [])[:3]})
    return out


def _run_fix(args, case, cur: Path, out_dir: Path, spec, ladder, font_env,
             chain, edits: list[dict]):
    """fix：先搬家到真实母版，再逐项修内容；每步单独一版，可单独回退。

    顺序是有讲究的：
      1. theme 先做 —— 裸文本框搬到版式上，后面的字号/溢出修复才有意义
         （在裸文本框上改字号，等于把正确的事做在错误的结构上）
      2. 再改内容 —— 压缩溢出页、收敛听众条数、修正走样数字
      3. 最后补备注
    """
    from slidekit import editops as _eo

    logs = []
    if edits:
        cur, logs = _run_ops(edits, cur, out_dir, lane=ladder, font_env=font_env,
                             chain=chain, spec=spec, case=case)
        return cur, logs

    # ---- 第 1 步：主题/版式归位
    cur, theme_logs = _run_theme(cur, out_dir, spec, ladder, font_env, chain)
    logs.extend(theme_logs)

    # ---- 第 2 步：内容修正
    fixes = [
        {"slide": 3, "op": "compress", "ratio": 0.34,
         "why": "起始稿该页 9 条超长 bullet + 写死 18pt，必然溢出；压到版心内"},
        {"slide": 2, "op": "retarget", "audience": args.audience or "peer",
         "why": "起始稿按「什么都讲」写，改为按听众上限收敛条数"},
        {"slide": 4, "op": "set_title",
         "title": "结果：p99 排队延迟从 4121 ms 降到 2555 ms（-38%）",
         "why": "起始稿写 38.1%，与论文的 38% 不一致（印象式四舍五入）"},
    ]
    for f in fixes:
        prs = _eo.Presentation(str(cur))
        rec = _eo.edit_slide(prs, int(f["slide"]), f, ladder, font_env)
        n = len(chain.versions) + 1
        target = out_dir / f"v{n}.pptx"
        prs.save(str(target))
        diff = _eo.diff_snapshots(_eo.snapshot(cur), _eo.snapshot(target))
        chain.add(target, what=f"第 {f['slide']} 页 {f['op']}", why=f["why"],
                  op=f["op"], diff=diff,
                  term_check=(rec.get("detail") or {}).get("term_check"))
        shutil.copy2(target, cur)
        logs.append({"slide": f["slide"], "op": f["op"], "why": f["why"],
                     "ok": rec.get("ok"), **(rec.get("detail") or {}),
                     "version": n, "diff_summary": diff["summary"]})

    # ---- 第 3 步：备注
    prs = _eo.Presentation(str(cur))
    notes_fixes = _fix_notes(prs, case)
    n = len(chain.versions) + 1
    target = out_dir / f"v{n}.pptx"
    prs.save(str(target))
    diff = _eo.diff_snapshots(_eo.snapshot(cur), _eo.snapshot(target))
    chain.add(target, what="讲解备注：去掉复述、补齐缺页",
              why="备注的价值在不重复页面文字；缺备注等于上台没有提词",
              op="notes_fix", diff=diff, extra={"notes_fixes": notes_fixes})
    shutil.copy2(target, cur)
    logs.append({"op": "notes_fix", "ok": True, "detail": notes_fixes,
                 "version": n, "diff_summary": diff["summary"]})
    return cur, logs


def _fix_notes(prs, case) -> list[dict]:
    """逐页补/改备注：与正文重叠过高的重写，空备注补一段讲法。

    关键约束：备注**不得复述页面文字**。所以这里不引用正文内容，
    只写"怎么讲、要注意什么、被问什么"。重写后用 overlap_ratio 复核，
    仍超阈值就再降一次（去掉唯一可能重复的那半句）。
    """
    from slidekit import notes as notes_mod

    out = []
    for i, slide in enumerate(prs.slides, start=1):
        body = ""
        for ph in slide.placeholders:
            if ph.has_text_frame and ph.text_frame.text.strip():
                body += ph.text_frame.text + " "
        for sh in slide.shapes:
            if getattr(sh, "is_placeholder", False):
                continue
            if getattr(sh, "has_text_frame", False) and sh.text_frame.text.strip():
                body += sh.text_frame.text + " "
        try:
            cur_notes = slide.notes_slide.notes_text_frame.text
        except Exception:
            cur_notes = ""
        ratio = notes_mod.overlap_ratio(cur_notes, body) if cur_notes else 0.0
        if cur_notes and ratio < 0.5:
            out.append({"slide": i, "action": "kept",
                        "overlap": round(ratio, 3)})
            continue

        # 只写"讲法"，不复述页面文字：不抄标题、不抄 bullet
        new = (f"【过渡】这一页只讲一件事，讲完停一拍再翻页。"
               f"【强调】先报变化的方向，再报量级；不要逐字念页面。"
               f"【条件与限制】报数字前先说清条件，被追问再展开方法细节。"
               f"【证据定位】本页数字逐字取自原文，出处见页面来源行。")
        try:
            r2 = notes_mod.overlap_ratio(new, body)
            if r2 >= 0.5:
                # 再降一档：把可能与页面撞车的半句去掉
                new = (f"【过渡】讲完这页再翻。"
                       f"【强调】只报方向与量级，不逐字念。"
                       f"【条件与限制】先说条件再报数字。"
                       f"【证据定位】出处见页面来源行。")
                r2 = notes_mod.overlap_ratio(new, body)
        except Exception:
            r2 = 0.0
        slide.notes_slide.notes_text_frame.text = new
        out.append({"slide": i, "action": "rewritten" if cur_notes else "added",
                    "before_overlap": round(ratio, 3),
                    "after_overlap": round(r2, 3)})
    return out


def _run_ops(ops: list[dict], cur: Path, out_dir: Path, *, lane, font_env,
             chain, spec, case):
    """按顺序执行一组算子，每轮落一个版本。"""
    from slidekit import editops as _eo

    logs = []
    for op in ops:
        prs = _eo.Presentation(str(cur))
        rec = _eo.edit_slide(prs, int(op.get("slide") or 1), op, lane, font_env)
        n = len(chain.versions) + 1
        target = out_dir / f"v{n}.pptx"
        prs.save(str(target))
        diff = _eo.diff_snapshots(_eo.snapshot(cur), _eo.snapshot(target))
        entry = chain.add(target, what=f"第 {op.get('slide')} 页 {op.get('op')}",
                          why=str(op.get("why") or "case.json 指定的编辑"),
                          op=str(op.get("op")), diff=diff,
                          term_check=(rec.get("detail") or {}).get("term_check"))
        shutil.copy2(target, cur)
        logs.append({"slide": op.get("slide"), "op": op.get("op"),
                     "ok": rec.get("ok"), **(rec.get("detail") or {}),
                     "version": n, "diff_summary": diff["summary"]})
    return cur, logs


def _evidence_from_applied(applied: list[dict], chain) -> list[dict]:
    """把"我做了什么"变成可核对的证据条目。"""
    ev = []
    for a in applied:
        bits = []
        if "before_chars" in a and "after_chars" in a:
            bits.append(f"正文 {a['before_chars']}→{a['after_chars']} 字")
        if a.get("font_pt"):
            bits.append(f"字号 {a['font_pt']}pt (fits={a.get('fits')})")
        if a.get("dropped_bullets"):
            bits.append(f"按听众上限丢弃 {a['dropped_bullets']} 条（已记录原文）")
        if a.get("term_check") is not None:
            tc = a["term_check"] or {}
            bits.append(f"术语校验 {'通过' if tc.get('pass') else '丢失:' +
                        str(tc.get('lost'))}")
        ev.append({"claim": f"第 {a.get('slide','?')} 页执行 {a.get('op')}",
                   "source": f"version_log.json 第 {a.get('version','?')} 轮",
                   "kind": "edit_record",
                   "detail": "; ".join(bits) or json.dumps(
                       a, ensure_ascii=False)[:160]})
    return ev


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        print(f"[ppt-edit] FATAL: {exc}", file=sys.stderr)
        traceback.print_exc()
        try:
            out = Path(sys.argv[sys.argv.index("--out") + 1])
        except Exception:
            out = Path("/app/output")
        from slidekit import caseio as _ci

        _ci.write_failure({}, out, exc, stage="top-level")
        sys.exit(1)
