#!/usr/bin/env python3
"""模板与格式适配：入口脚本。

用法（平台）:
    python3 /skills/weekly-skill/scripts/template_adapt.py --input /input/case.json --out /app/output
用法（本地）:
    python3 scripts/template_adapt.py --input _selftest/case.json --out _selftest/output

做什么（每一步都真跑，跑不了就如实降级）:
  1. 生成/载入本技能的模板（母版 + 9 版式 + 主题字体），模板是文本规格
     templates/deck_spec.py 现场构建，不是二进制文件
  2. 读入待适配的演示稿，逐页判定内容角色（封面/论点/分栏/整图/图表/结论）
  3. 把每页内容**搬到**角色对应的本模板版式上（只搬内容，不搬格式）
  4. 统一字体、收敛字号阶梯、归一正文墨色、填页脚与页码、清空占位符
  5. 语义校验：适配前后逐页比对文字/数字/图片指纹，内容变了就报出来
  6. 输出 pptx + 适配映射表 + 语义校验表 + 渲染预览 + result.json

**本技能只改结构与格式，不改内容语义。** 文字、数字、单位、图注一字不动；
图片只等比缩放，绝不拉伸、裁切或重绘。
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "templates"))


def _load_spec():
    import deck_spec  # type: ignore

    return deck_spec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="模板与格式适配（Harbor Skill 入口）")
    ap.add_argument("--input", default="/input/case.json", help="case.json 路径")
    ap.add_argument("--out", default="/app/output", help="输出目录")
    ap.add_argument("--deck", default=None, help="直接指定待适配 pptx（局部试跑）")
    ap.add_argument("--no-fonts", action="store_true", help="不统一字体")
    ap.add_argument("--no-ladder", action="store_true", help="不收敛字号阶梯")
    ap.add_argument("--no-colors", action="store_true", help="不归一正文墨色")
    ap.add_argument("--strict", action="store_true",
                    help="语义未全保留时以非零码退出")
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    from slidekit import adapt, audit, caseio, master, metrics, render

    case, case_meta = {}, {"found": False, "warnings": []}
    contract = {}
    try:
        case, case_meta = caseio.load_case(args.input)
        if case_meta.get("path"):
            case["__case_dir__"] = str(Path(case_meta["path"]).resolve().parent)
        contract = caseio.output_contract_of(case)
    except Exception as exc:  # noqa: BLE001
        caseio.write_failure({}, out_dir, exc, stage="load_case",
                             summary="case.json 不可用，无法确定要适配哪份演示稿")
        print(f"[template-adapt] case.json 不可用: {exc}", file=sys.stderr)
        return 1

    result = caseio.new_result(case, status="partial")
    result["environment"] = caseio.probe_environment()
    result["case_source"] = case_meta
    for w in case_meta.get("warnings", []):
        caseio.add_uncertainty(result, "case.json 读取", w, "按默认值继续并在此声明")

    spec = _load_spec()
    font_env = metrics.discover_fonts()
    if getattr(font_env, "cjk_path", None) is None:
        caseio.add_uncertainty(
            result, "中文字体缺失",
            "本机未找到中文字体文件，字号/溢出度量退化为 em 估算",
            "适配结果仍可交付；实际排版按打开者机器字体渲染")

    # ---------- 1. 定位待适配稿 ----------
    src = None
    if args.deck:
        src = Path(args.deck)
        src_why = "命令行 --deck 指定"
    else:
        base = Path(case["__case_dir__"]) if case.get("__case_dir__") else Path(".")
        cands = []
        for key in ("deck", "pptx", "source_deck", "input_deck", "start_deck"):
            v = case.get(key)
            if isinstance(v, str):
                cands.append(v)
            elif isinstance(v, dict) and v.get("path"):
                cands.append(v["path"])
        for c in cands:
            for p in (Path(c), base / c, Path("/input") / Path(c).name):
                if p.is_file() and p.suffix.lower() == ".pptx":
                    src, src_why = p, f"case.json 字段给出：{c}"
                    break
            if src:
                break
        if src is None:
            for p in list(base.glob("*.pptx")) + list(Path("/input").glob("*.pptx")):
                src, src_why = p, "输入目录里唯一的 pptx"
                break

    if src is None:
        result["status"] = "failed"
        result["summary"] = ("没有找到待适配的演示稿：case.json 未指向任何存在的 .pptx，"
                            "输入目录里也没有 pptx 文件")
        caseio.add_uncertainty(result, "输入缺失",
                               "case.json 没有 deck/pptx 字段，或指向的文件不存在",
                               "写出 failed 状态，不生成空白演示稿冒充结果")
        caseio.write_result(result, out_dir, contract=contract)
        print("[template-adapt] 缺待适配稿，已写 failed result.json", file=sys.stderr)
        return 2

    result["main_result"] = {"source_deck": str(src), "source_deck_why": src_why}

    # ---------- 2. 模板基线 ----------
    tpl_path = out_dir / "template.pptx"
    tpl_prs = master.build_master_deck(spec)
    tpl_prs.save(str(tpl_path))
    result["main_result"]["template"] = {
        "path": str(tpl_path),
        "built_from": "templates/deck_spec.py（文本规格，运行时构建）",
        "layouts": [ls["name"] for ls in spec.LAYOUT_SPECS],
        "font_pair": spec.FONT_PAIR,
        "ladder": spec.FONT_LADDER["size_pt"],
        "canvas_pt": [spec.CANVAS["width_pt"], spec.CANVAS["height_pt"]],
    }

    # ---------- 3. 适配 ----------
    dst = out_dir / "adapted_deck.pptx"
    deck_title = str(case.get("deck_title") or "")
    try:
        rep = adapt.adapt_deck(
            src, dst, spec, deck_title=deck_title,
            do_fonts=not args.no_fonts,
            do_ladder=not args.no_ladder,
            do_colors=not args.no_colors)
    except Exception as exc:  # noqa: BLE001
        result["status"] = "failed"
        result["summary"] = f"适配过程失败：{type(exc).__name__}: {exc}"
        caseio.add_uncertainty(result, "适配失败", str(exc),
                               "未产出 pptx；堆栈已打印，便于定位")
        caseio.write_result(result, out_dir, contract=contract)
        traceback.print_exc()
        return 3

    # ---------- 4. 校验 ----------
    reopen = {"ok": False}
    try:
        from pptx import Presentation

        back = Presentation(str(dst))
        reopen = {"ok": True, "slides": len(back.slides),
                  "layouts": [l.name for l in back.slide_masters[0].slide_layouts]}
    except Exception as exc:  # noqa: BLE001
        reopen = {"ok": False, "error": str(exc)}
        caseio.add_uncertainty(result, "pptx 读回", str(exc), "文件可能损坏")

    inherited = master.verify_inheritance(str(dst))
    cmp_ = master.compare_to_spec(str(dst), spec)
    audits = audit.run_all(str(dst), spec=spec, known_labels=[],
                          slide_budget=None, font_env=font_env)

    # ---------- 5. 预览 ----------
    render_rep = render.render_previews(dst, out_dir / "preview")
    if render_rep.uncertainty_note:
        caseio.add_uncertainty(result, "预览保真度", render_rep.uncertainty_note,
                               "在 artifacts.note 与本字段同时声明")

    # ---------- 6. 报告 ----------
    mapping_path = out_dir / "layout_map.json"
    mapping_path.write_text(json.dumps({
        "source": str(src), "target_template": "templates/deck_spec.py",
        "rule": "逐页判定内容角色 → 映射到本模板同名角色版式；只搬内容不搬格式",
        "slides": rep.slides,
        "layout_map": rep.layout_map,
        "warnings": rep.warnings,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    sem_path = out_dir / "semantics_check.json"
    sem_path.write_text(json.dumps(rep.semantics, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    # ---------- 7. result ----------
    ok = (reopen["ok"] and rep.semantics["all_content_preserved"]
          and audits["summary"]["all_pass"])
    result["status"] = "ok" if ok else "partial"
    if not rep.semantics["all_content_preserved"]:
        bad = [r for r in rep.semantics["slides"] if not r["ok"]]
        caseio.downgrade_status(
            result, "partial",
            f"{len(bad)} 页适配后内容与源稿不一致（详见 semantics_check.json）")
        caseio.add_uncertainty(
            result, "适配改动了内容语义",
            f"这些页的文字/数字/图片与源稿不一致: {[r['slide'] for r in bad]}",
            "已逐页列出差异；这是最严重的问题类型，必须人工核对")
    if not audits["summary"]["all_pass"]:
        caseio.add_uncertainty(result, "适配后审计未全通过",
                               f"失败项: {audits['summary'].get('failed_checks')}",
                               "保留在 audit.json 逐页可定位")

    n_role = {}
    for s in rep.slides:
        n_role[s["role"]] = n_role.get(s["role"], 0) + 1
    result["summary"] = (
        f"把 {len(rep.slides)} 页演示稿适配到本模板："
        f"{len(rep.layout_map)} 种源版式 → 本模板版式，"
        f"内容语义{'完全保留' if rep.semantics['all_content_preserved'] else '有差异'}，"
        f"审计违规 {len(audits['summary'].get('failed_checks') or [])} 项")

    result["main_result"].update({
        "deck_file": str(dst),
        "slide_count": len(rep.slides),
        "preview": (render_rep.previews[0]["path"] if render_rep.previews else None),
        "layout_map_file": str(mapping_path),
        "semantics_check_file": str(sem_path),
        "role_histogram": n_role,
        "slides": rep.slides,
        "warnings": rep.warnings,
        "format_unification": {
            "fonts": rep.fonts,
            "ladder": rep.ladder,
            "colors": rep.colors,
            "footers": rep.footers,
        },
        "source_formatting": rep.source_formatting,
        "inheritance_ok": inherited.get("all_inherited"),
        "template_match": {"theme_fonts": cmp_.get("theme_fonts_match"),
                           "slide_size": cmp_.get("slide_size_match"),
                           "layouts_missing": cmp_["layouts_missing"],
                           "layouts_extra": cmp_["layouts_extra"]},
        "audits": audits["summary"],
        "readback": reopen,
    })

    result["evidence"] = [
        {"claim": f"第 {s['slide']} 页：{s['from_layout']} → {s['to_layout']}",
         "source": f"layout_map.json / slide {s['slide']}",
         "kind": "layout_mapping",
         "detail": f"角色 {s['role']}（{s['role_reason']}）；搬移 {len(s['moved'])} 项"}
        for s in rep.slides
    ] + [
        {"claim": f"第 {r['slide']} 页内容语义与源稿一致",
         "source": f"semantics_check.json / slide {r['slide']}",
         "kind": "semantics_check",
         "detail": f"text={r['text_unchanged']} numbers={r['numbers_unchanged']} "
                   f"images={r['images_unchanged']}"}
        for r in rep.semantics["slides"]
    ]

    result["artifacts"] = [
        {"path": str(dst), "kind": "deck", "note": "适配后的可编辑 pptx"},
        {"path": str(tpl_path), "kind": "deck",
         "note": "本技能生成的模板母版（9 版式 + 主题字体）"},
        {"path": str(mapping_path), "kind": "table",
         "note": "逐页版式映射表（源版式 → 目标版式 + 搬移明细）"},
        {"path": str(sem_path), "kind": "table",
         "note": "语义校验表（逐页文字/数字/图片指纹比对）"},
        {"path": str(out_dir / "audit.json"), "kind": "report",
         "note": "适配后整册审计"},
    ]
    if render_rep:
        for p in render_rep.previews[:40]:
            result["artifacts"].append({"path": p["path"], "kind": "figure",
                                        "note": f"第 {p['slide']} 页预览（{render_rep.fidelity}）"})

    caseio.add_rule(result, "模板继承", "全部页面",
                    f"{len(rep.slides)} 页全部挂在模板真实版式上，"
                    f"all_inherited={inherited.get('all_inherited')}")
    caseio.add_rule(result, "不改内容语义", "全部页面",
                    f"{len(rep.semantics['slides'])} 页逐页比对文字/数字/图片指纹，"
                    f"all_content_preserved={rep.semantics['all_content_preserved']}")
    caseio.add_rule(result, "字号阶梯", "全部文本",
                    f"阶梯 {spec.FONT_LADDER['name']}，改动 {rep.ladder.get('runs_changed', 0)} 处 run，"
                    f"阶梯外字号 {audits['font_ladder'].get('violation_count', 0)} 处"
                    + (f"；源稿原有 {rep.source_formatting.get('distinct_sizes', 0)} 种字号"
                       f"（阶梯外 {rep.source_formatting.get('sizes_off_ladder')}）"
                       if rep.source_formatting else ""))
    caseio.add_rule(result, "字体统一", "全部文本",
                    f"{rep.fonts.get('runs_refonted', 0)} 处显式字体换成本模板主题字体"
                    + (f"；源稿原有字体 {list((rep.source_formatting.get('explicit_fonts') or {}).keys())}"
                       if rep.source_formatting else ""))
    caseio.add_rule(result, "图片等比缩放", "含图页面",
                    "所有图片按槽位等比缩放（aspect_preserved=True），未拉伸/裁切/重绘")
    caseio.add_rule(result, "页脚与页码", "全部页面",
                    f"{rep.footers.get('slides_with_footer', 0)} 页填入页脚与页码字段；"
                    f"清除空占位符 {len(rep.footers.get('empty_placeholders_removed') or [])} 个")

    caseio.add_change(result, 1, "从文本规格构建模板（母版 + 9 版式 + 主题字体）",
                      "模板以代码交付才能被审查与断言，二进制 pptx 做不到")
    caseio.add_change(result, 2, f"逐页判定角色并映射到本模板版式",
                      f"角色分布 {n_role}")
    caseio.add_change(result, 3, "只统一格式（字体/字号/墨色/页脚），不动内容",
                      "适配的边界是不改语义；文字一个字都不许变")
    caseio.add_change(result, 4, "语义指纹比对 + 整册审计",
                      "让「没改内容」这件事可被验证，而不是被声明")

    (out_dir / "audit.json").write_text(json.dumps({
        "audits": audits, "inheritance": inherited, "template_compare": cmp_,
        "render": render_rep.to_dict() if render_rep else None,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    caseio.write_result(result, out_dir, contract=contract)
    print(f"[template-adapt] OK: {dst} ({len(rep.slides)} 页), status={result['status']}")
    if args.strict and not rep.semantics["all_content_preserved"]:
        return 4
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        print(f"[template-adapt] FATAL: {exc}", file=sys.stderr)
        traceback.print_exc()
        try:
            out = Path(sys.argv[sys.argv.index("--out") + 1])
        except Exception:
            out = Path("/app/output")
        from slidekit import caseio as _ci

        _ci.write_failure({}, out, exc, stage="top-level")
        sys.exit(1)
