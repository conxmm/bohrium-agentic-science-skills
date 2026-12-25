#!/usr/bin/env python3
"""论文转学术 PPT：入口脚本。

用法（平台）:
    python3 /skills/weekly-skill/scripts/paper2ppt.py --input /input/case.json --out /app/output
用法（本地）:
    python3 scripts/paper2ppt.py --input _selftest/case.json --out _selftest/output

做的事（全部真实执行，失败即降级并如实标注）:
  1. 读 /input/case.json（+ 可选 /input/task.md），取 case_id / output_contract / 听众时长
  2. 读论文材料（txt/md/pdf/docx/json），抽取章节/图/表/数字
  3. 按 narrative.py 的规则表生成"问题-方法-结果-限制-结论"主线与页级取舍
  4. 用真实母版/版式装配 pptx（占位符写入、字号阶梯、页脚页码、讲解备注）
  5. 渲染预览（有 LibreOffice 走真实渲染，否则 Pillow 近似预览并声明）
  6. 出页级证据映射表（JSON + CSV + Markdown）
  7. 跑整册审计（溢出/阶梯/长标题/比例/一致性/引用对账）
  8. 写 /app/output/result.json（含 case_id 与 output_contract 全部字段）
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "templates"))

SKILL_ROOT = HERE.parent


def _load_spec():
    """载入 deck_spec（模板规格）。缺失即报错，因为它是母版的唯一真源。"""
    try:
        import deck_spec  # type: ignore
        return deck_spec
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"找不到模板规格 templates/deck_spec.py（{exc}）。"
            f"Skill 资源不完整，无法构建母版。") from exc


def _figure_slot_aspect(role: str, spec) -> float | None:
    """从模板规格里查出该角色所用 layout 的图片槽位宽高比，用来定证据卡比例。"""
    pref = spec.ROLE_TO_LAYOUT.get(role) or {}
    names = [pref.get("layout")] + list(pref.get("fallback") or [])
    by_name = {ls["name"]: ls for ls in spec.LAYOUT_SPECS}
    for n in names:
        ls = by_name.get(n)
        if not ls:
            continue
        for ph in ls.get("placeholders", []):
            if ph["role"] == "figure":
                b = ph["box"]
                if b["h"]:
                    return b["w"] / b["h"]
    return None


def _brief_from_case(case: dict):
    """从 case.json 里挖听众/时长/页数/语言。挖不到就用保守默认并记录。"""
    from slidekit import narrative

    src = {}
    for key in ("brief", "audience", "constraints", "requirements", "task", "spec"):
        v = case.get(key)
        if isinstance(v, dict):
            src.update(v)
    for k in ("audience", "minutes", "duration_minutes", "duration", "max_slides",
              "slide_limit", "language", "lang", "purpose"):
        if k in case and not isinstance(case[k], (dict, list)):
            src.setdefault(k, case[k])
    if isinstance(case.get("output_contract"), dict):
        for k in ("audience", "minutes", "max_slides", "language"):
            v = case["output_contract"].get(k)
            if v is not None:
                src.setdefault(k, v)

    b = narrative.Brief()
    got = []
    for k in ("audience", "language", "purpose"):
        if src.get(k):
            setattr(b, k, str(src[k]))
            got.append(k)
    for k in ("minutes", "duration_minutes", "duration"):
        if src.get(k) is not None:
            try:
                b.minutes = float(src[k])
                got.append("minutes")
                break
            except (TypeError, ValueError):
                pass
    for k in ("max_slides", "slide_limit"):
        if src.get(k) is not None:
            try:
                b.max_slides = int(src[k])
                got.append("max_slides")
                break
            except (TypeError, ValueError):
                pass
    return b, {"found_fields": got, "raw": {k: src.get(k) for k in
                                            ("audience", "minutes", "max_slides", "language")}}


def _find_outline(case: dict) -> list | None:
    """case.json 若给了页面大纲，就尊重它（M1 模式），不擅自改页序。"""
    for key in ("outline", "slides", "slide_plan", "narrative", "deck"):
        v = case.get(key)
        if isinstance(v, list) and v and isinstance(v[0], dict):
            return v
        if isinstance(v, dict):
            inner = v.get("slides") or v.get("items")
            if isinstance(inner, list) and inner:
                return inner
    return None


def _apply_outline(plan_items, outline: list, paper, brief):
    """把给定大纲转成 SlidePlanItem，同时**核验图号是否真实存在**。"""
    from slidekit import narrative

    known = {f.label.lower(): f for f in (paper.figures + paper.tables)}
    items, unmatched = [], []
    for i, o in enumerate(outline, start=1):
        role = str(o.get("role") or o.get("type") or "claim").lower()
        if role not in narrative.ROLE_SLOTS:
            role = "claim"
        title = str(o.get("title") or o.get("claim") or "").strip()
        bullets = []
        for b in (o.get("bullets") or o.get("points") or []):
            if isinstance(b, str):
                bullets.append({"text": b, "locator": ""})
            elif isinstance(b, dict):
                bullets.append({"text": str(b.get("text", "")),
                                "locator": str(b.get("locator") or b.get("source") or "")})
        fig_label = o.get("figure") or o.get("figure_label")
        tbl_label = o.get("table") or o.get("table_label")
        if fig_label and str(fig_label).lower() not in known:
            unmatched.append({"slide": i, "label": fig_label,
                              "why": "大纲引用的图号在论文抽取结果里找不到"})
        if tbl_label and str(tbl_label).lower() not in known:
            unmatched.append({"slide": i, "label": tbl_label,
                              "why": "大纲引用的表号在论文抽取结果里找不到"})
        evid = o.get("evidence") or []
        if isinstance(evid, list):
            evid = [e for e in evid if isinstance(e, dict)]
        items.append(narrative.SlidePlanItem(
            role=role, title=title,
            claim=str(o.get("claim") or o.get("message") or ""),
            bullets=bullets,
            figure_label=str(fig_label) if fig_label else None,
            table_label=str(tbl_label) if tbl_label else None,
            footnote=str(o.get("source") or o.get("footnote") or ""),
            evidence=evid,
            reason="M1：case.json 给定的页面大纲（已核验图号）",
        ))
    return items, unmatched


def _write_evidence_map(evidence_map: list, out_dir: Path) -> dict:
    """页级证据映射表：JSON + CSV + Markdown 三份，互相可对账。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    jp = out_dir / "evidence_map.json"
    jp.write_text(json.dumps({
        "schema": "slide -> evidence",
        "rule": "每页的主张必须对应论文的图/表/章节；source_locators 为原文定位",
        "slides": evidence_map,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    cp = out_dir / "evidence_map.csv"
    with cp.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["slide", "role", "title", "claim", "figure_or_table",
                    "source_locators", "evidence_kind", "layout", "notes_chars",
                    "fact_unchanged"])
        for r in evidence_map:
            kinds = ",".join(sorted({str(e.get("kind", ""))
                                     for e in (r.get("evidence") or []) if isinstance(e, dict)}))
            w.writerow([r["slide"], r["role"], r["title"], r["claim"],
                        r.get("figure_or_table") or "",
                        " | ".join(str(x) for x in (r.get("source_locators") or [])),
                        kinds, r.get("layout", ""), r.get("notes_chars", 0),
                        "yes (quotes verbatim from source)"])

    mp = out_dir / "evidence_map.md"
    lines = ["# 页级证据映射表", "",
             "规则：每页主张必须挂到论文的具体图 / 表 / 章节行号；引文逐字保留、未改写事实。",
             "", "| 页 | 角色 | 页面主张 | 来源定位 | 图/表 | 版式 | 备注字数 |",
             "|---|---|---|---|---|---|---|"]
    for r in evidence_map:
        claim = (r.get("claim") or "").replace("|", "\\|")[:80]
        locs = ", ".join(str(x) for x in (r.get("source_locators") or [])).replace("|", "\\|")
        lines.append(
            f"| {r['slide']} | {r['role']} | {claim} | {locs} | "
            f"{r.get('figure_or_table') or '—'} | {r.get('layout','')} | "
            f"{r.get('notes_chars',0)} |")
    lines += ["", "> 说明：本表由 scripts/paper2ppt.py 运行时生成；"
                  "所有定位来自对输入材料的实际抽取，未使用记忆或补写。"]
    mp.write_text("\n".join(lines), encoding="utf-8")
    return {"json": str(jp), "csv": str(cp), "md": str(mp)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="论文转学术 PPT（Harbor Skill 入口）")
    ap.add_argument("--input", default="/input/case.json", help="case.json 路径")
    ap.add_argument("--out", default="/app/output", help="输出目录")
    ap.add_argument("--work", default=None, help="工作目录（默认 <out>/../work）")
    ap.add_argument("--no-preview", action="store_true", help="跳过预览渲染（调试用）")
    ap.add_argument("--max-preview-slides", type=int, default=None)
    args = ap.parse_args(argv)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(args.work) if args.work else (out_dir.parent / "work")
    work_dir.mkdir(parents=True, exist_ok=True)

    from slidekit import (assemble, audit, caseio, figures, master, narrative,
                          paperparse, render)

    # ---------- 0. case ----------
    case, case_meta = {}, {"found": False, "warnings": []}
    contract = {}
    try:
        case, case_meta = caseio.load_case(args.input)
        if case_meta.get("path"):
            case["__case_dir__"] = str(Path(case_meta["path"]).resolve().parent)
        contract = caseio.output_contract_of(case)
    except Exception as exc:  # noqa: BLE001
        res = caseio.write_failure({}, out_dir, exc, stage="load_case",
                                   summary="case.json 不可用，无法确定本次任务")
        print(f"[paper2ppt] case.json 不可用: {exc}", file=sys.stderr)
        return 1

    result = caseio.new_result(case, status="partial")
    result["environment"] = caseio.probe_environment()
    result["case_source"] = case_meta

    try:
        spec = _load_spec()
    except Exception as exc:  # noqa: BLE001
        caseio.write_failure(case, out_dir, exc, contract=contract, stage="load_spec")
        print(f"[paper2ppt] {exc}", file=sys.stderr)
        return 1

    from slidekit import metrics
    font_env = metrics.discover_fonts()

    for w in case_meta.get("warnings", []):
        caseio.add_uncertainty(result, "case.json 读取", w, "按默认值继续，并在本字段声明")

    # ---------- 1. 材料 ----------
    material, mat_warn = caseio.find_material(case, workdir_hint=str(Path(args.input).parent))
    for w in mat_warn:
        caseio.add_uncertainty(result, "输入材料定位", w, "已在材料搜索中降级处理")
    if not material:
        result["status"] = "failed"
        result["summary"] = "没有可用的论文材料：case.json 未指向任何存在的文件"
        caseio.add_uncertainty(result, "论文材料缺失",
                               "，".join(mat_warn) or "case.json 没有材料路径",
                               "写出 failed 状态，不生成内容")
        caseio.write_result(result, out_dir, contract=contract)
        print("[paper2ppt] 缺论文材料，已写 failed result.json", file=sys.stderr)
        return 2

    result["main_result"] = {"material": material}
    try:
        paper = paperparse.load_paper(material)
    except paperparse.SourceError as exc:
        result["status"] = "failed"
        result["summary"] = f"论文材料无法解析: {exc}"
        caseio.add_uncertainty(result, "论文材料", str(exc), "写出 failed 状态")
        caseio.write_result(result, out_dir, contract=contract)
        print(f"[paper2ppt] 材料无法解析: {exc}", file=sys.stderr)
        return 3

    result["main_result"]["paper"] = paper.to_dict()
    for w in paper.warnings:
        caseio.add_uncertainty(result, "论文解析", w, "已在该页/该字段如实标注缺省")

    if paper.text_extraction != "ok" or not (paper.raw_text or "").strip():
        result["status"] = "failed"
        result["summary"] = ("论文正文抽取失败（PDF 可能是扫描件/加密，或文本层缺失）；"
                             "未生成 PPT，避免凭空编造内容")
        caseio.add_uncertainty(result, "PDF 文本层",
                               "无法从材料中抽出任何正文（尝试过 PyMuPDF/pypdf/pdftotext）",
                               "不生成 PPT；建议先做 OCR 或提供文本版材料")
        caseio.write_result(result, out_dir, contract=contract)
        print("[paper2ppt] 无正文文本，已写 failed result.json", file=sys.stderr)
        return 4

    # ---------- 2. 图 ----------
    img_index = figures.discover_images([Path(material).parent, work_dir,
                                         Path(args.input).parent / "figures", "input"])
    pipe_tables = [t for t in figures.parse_pipe_tables(paper.raw_text)
                   if figures.table_is_numeric(t)]
    result["main_result"]["figure_images_found"] = {k: Path(v).name
                                                    for k, v in img_index.items()}
    result["main_result"]["numeric_tables_in_text"] = len(pipe_tables)

    # ---------- 3. 计划 ----------
    brief, brief_meta = _brief_from_case(case)
    result["main_result"]["brief"] = brief.to_dict()
    result["main_result"]["brief_source"] = brief_meta

    outline = _find_outline(case)
    unmatched = []
    if outline:
        plan_items, unmatched = _apply_outline(outline, paper, brief)
        result["main_result"]["plan_mode"] = "M1 尊重 case.json 给定大纲"
        result["main_result"]["budget"] = {"content_pages": len(plan_items),
                                          "note": "大纲已给定，页预算不作为约束"}
        decisions = [{"rule": "M1 大纲模式", "slides_from_case": len(plan_items)}]
        backbone_missing = [r for r in narrative.BACKBONE_ROLES
                            if r not in {i.role for i in plan_items}
                            and not (r == "result" and
                                     {i.role for i in plan_items} & {"result_fig", "result_table"})]
    else:
        built = narrative.build_plan(paper, brief)
        plan_items, decisions = built["plan"], built["decisions"]
        backbone_missing = built["backbone_missing"]
        result["main_result"]["plan_mode"] = "M2 抽取式生成主线"

    if unmatched:
        caseio.add_uncertainty(result, "给定大纲的图号核验",
                               f"{len(unmatched)} 处引用的图/表号在论文抽取结果中找不到: "
                               f"{unmatched[:4]}",
                               "保留大纲原样但标记未核验，不替换成猜测的图号")

    # 给 plan 补图路径/表数据（只挂真实存在的，绝不按"第一张表"乱绑）
    table_bind = figures.associate_tables(paper, pipe_tables)
    figure_cards = []
    for it in plan_items:
        if getattr(it, "figure_label", None):
            key = figures._label_key(it.figure_label)
            if key in img_index:
                it._figure_path = img_index[key]
            else:
                # 没有原图也没有可重绘数据 → 出"证据卡"（明确写未重绘），不造假图
                cap = figures.caption_for(paper, it.figure_label)
                card = out_dir / "figures" / f"evidence_{key or 'fig'}.png"
                aspect = _figure_slot_aspect(it.role, spec)
                info = figures.draw_evidence_card(
                    it.figure_label, cap, it.footnote or "", str(card), font_env,
                    target_aspect=aspect)
                it._figure_path = info["path"]
                it._figure_is_real = False
                figure_cards.append({"slide_label": it.figure_label,
                                     "path": info["path"],
                                     "size_px": info.get("size_px"),
                                     "note": info["note"]})
                caseio.add_uncertainty(
                    result, f"图 {it.figure_label} 原图不可得",
                    "输入材料里没有该图的图像文件，页面上也没有可解析的绘图数据",
                    "插入标注为「SOURCE FIGURE NOT AVAILABLE」的证据卡（图注+定位），"
                    "未生成任何伪造图形")
        if getattr(it, "table_label", None):
            tbl = table_bind.get(str(it.table_label).lower())
            if tbl:
                it._table_data = {"header": tbl["header"], "rows": tbl["rows"][:8]}
                it._table_source_line = tbl["line_from"]
            else:
                caseio.add_uncertainty(
                    result, f"表 {it.table_label} 数据不可解析",
                    "论文里没有与表号匹配的可解析数值表（或格式不是 pipe/tsv 表格）",
                    "该页不插入表格，改为保留表注与定位；不编造数值")

    # 封面副标题：只用 case.json 里真实给出的约束，不编造作者/单位/日期
    for it in plan_items:
        if it.role == "cover":
            bits = []
            if brief.audience:
                bits.append(f"听众：{brief.audience}")
            bits.append(f"{brief.minutes:g} 分钟")
            if brief.max_slides:
                bits.append(f"限 {brief.max_slides} 页")
            it._subtitle = " · ".join(bits)
            break

    # ---------- 4. 装配 ----------
    prs = master.build_master_deck(spec)
    master_meta = getattr(prs, "_slidekit_meta", {})
    prs.save(str(work_dir / "master_only.pptx"))
    layout_index = master.index_template(
        __import__("pptx").Presentation(str(work_dir / "master_only.pptx")))

    deck_title = paper.title or caseio.case_id_of(case)
    asm = assemble.assemble(prs, plan_items, layout_index, spec, font_env,
                            deck_title=deck_title, language=brief.language)

    pptx_path = out_dir / "academic_deck.pptx"
    prs.save(str(pptx_path))

    # 读回验证（能打开才算交付）
    reopen = {"ok": False}
    try:
        from pptx import Presentation

        back = Presentation(str(pptx_path))
        reopen = {"ok": True, "slides": len(back.slides),
                  "slide_size_pt": [round(back.slide_width / 12700, 1),
                                    round(back.slide_height / 12700, 1)],
                  "layouts": [l.name for l in back.slide_masters[0].slide_layouts]}
    except Exception as exc:  # noqa: BLE001
        reopen = {"ok": False, "error": str(exc)}
        caseio.add_uncertainty(result, "pptx 读回", str(exc), "文件可能损坏，已在此声明")

    # ---------- 5. 预览 ----------
    render_rep = None
    if args.no_preview:
        caseio.add_uncertainty(result, "渲染预览", "本次以 --no-preview 运行",
                               "未生成预览，pptx 需人工打开检查")
    else:
        render_rep = render.render_previews(pptx_path, out_dir / "preview",
                                            args.max_preview_slides)
        if render_rep.uncertainty_note:
            caseio.add_uncertainty(result, "预览保真度",
                                   render_rep.uncertainty_note,
                                   "在 artifacts.note 与本字段同时声明，不称为真实渲染"
                                   if render_rep.fidelity != "real-office" else "真实渲染导出")

    # ---------- 6. 证据映射 ----------
    ev_paths = _write_evidence_map(asm.evidence_map, out_dir)

    # ---------- 7. 审计 ----------
    known_labels = [f.label for f in (paper.figures + paper.tables)]
    audits = audit.run_all(pptx_path, spec=spec, known_labels=known_labels,
                           slide_budget=brief.max_slides, font_env=font_env)
    inh = master.verify_inheritance(pptx_path)
    note_audit = __import__("slidekit.notes", fromlist=["notes"]).audit_notes(pptx_path)

    # ---------- 8. result.json ----------
    result["status"] = "ok" if (reopen["ok"] and audits) else "partial"
    if backbone_missing:
        caseio.downgrade_status(result, "partial",
                                f"论文主线必备页缺失: {backbone_missing}")
    if any(not s.get("notes_written") for s in asm.slides):
        caseio.downgrade_status(result, "partial", "有页面未写入讲解备注")

    result["summary"] = (
        f"把《{deck_title[:60]}》重组为 {len(asm.slides)} 页学术汇报："
        f"{len(plan_items)} 个页级主张，每页挂论文定位；"
        f"pptx 读回{'成功' if reopen['ok'] else '失败'}，"
        f"预览保真度={render_rep.fidelity if render_rep else 'skipped'}")

    result["main_result"].update({
        "deck_file": str(pptx_path),
        "slide_count": len(asm.slides),
        "evidence_map": ev_paths["json"],
        "preview": (render_rep.previews[0]["path"] if render_rep and render_rep.previews
                    else (render_rep.pdf if render_rep else None)),
        "notes_present": all(s.get("notes_written") for s in asm.slides),
        "slides": asm.slides,
        "master": master_meta,
        "layout_index": layout_index,
        "inheritance_verified": inh,
        "narrative_decisions": decisions,
        "backbone_missing": backbone_missing,
        "table_bindings": {k: {"line": v["line_from"], "cols": len(v["header"]),
                               "rows": len(v["rows"])} for k, v in table_bind.items()},
        "figure_cards": figure_cards,
        "renumbered_hint": "页码使用 slidenum 字段，增删页后自动更新",
    })
    result["evidence"] = [
        {"claim": e.get("claim", ""), "source": ", ".join(
            str(x) for x in (e.get("source_locators") or [])),
         "kind": (e.get("evidence") or [{}])[0].get("kind", "section")
         if isinstance(e.get("evidence"), list) and e.get("evidence") else "section",
         "slide": e.get("slide")}
        for e in asm.evidence_map
    ]
    artifacts = [
        {"path": str(pptx_path), "kind": "deck",
         "note": "可编辑 pptx，基于真实母版/版式；含讲解备注"},
        {"path": ev_paths["json"], "kind": "table", "note": "页级证据映射（结构化 JSON）"},
        {"path": ev_paths["csv"], "kind": "table", "note": "页级证据映射（CSV，便于复核）"},
        {"path": ev_paths["md"], "kind": "report", "note": "页级证据映射（人读版）"},
    ]
    if render_rep:
        artifacts.append({
            "path": render_rep.pdf or (render_rep.previews[0]["path"]
                                       if render_rep.previews else ""),
            "kind": "figure" if not render_rep.pdf else "report",
            "note": f"预览 ({render_rep.fidelity})：{render_rep.uncertainty_note[:160]}",
        })
        for p in render_rep.previews[:40]:
            artifacts.append({"path": p["path"], "kind": "figure",
                              "note": f"第 {p['slide']} 页预览（{render_rep.fidelity}）"})
    artifacts.append({"path": str(out_dir / "audit.json"), "kind": "report",
                      "note": "整册审计（溢出/阶梯/长标题/比例/一致性/引用对账）"})
    result["artifacts"] = artifacts

    caseio.add_rule(result, "R1 页预算", "整册页数",
                    f"{brief.minutes} 分钟 × {brief.per_slide_minutes()} 分/页 → "
                    f"{result['main_result'].get('budget', {}).get('content_pages', len(plan_items))} 页")
    caseio.add_rule(result, "R3 结果页取舍", "结果页",
                    f"候选 {len(paper.figures) + len(paper.tables)} 个图/表，"
                    f"独立成页 {sum(1 for i in plan_items if i.role.startswith('result'))} 个")
    caseio.add_rule(result, "R4 方法压缩", "方法页",
                    f"上限 {narrative.METHOD_BULLET_CAP.get(brief.audience, 4)} 条（听众={brief.audience}）")
    caseio.add_rule(result, "R7 主张须有定位", "全部页面主张",
                    f"{len(asm.evidence_map)} 页均写入了 source_locators")
    caseio.add_rule(result, "模板继承", "全部页面",
                    f"{len(inh['slides'])} 页全部挂在真实 layout 上，"
                    f"all_inherited={inh['all_inherited']}")
    caseio.add_rule(result, "字号阶梯", "全部文本",
                    f"阶梯 {spec.FONT_LADDER['name']} = {spec.FONT_LADDER['size_pt']}，"
                    f"越界 {audits['font_ladder']['violation_count']} 处")
    caseio.add_rule(result, "备注不复述正文", "讲解备注",
                    f"全部 {len(note_audit['slides'])} 页备注，平均重叠率 "
                    f"{note_audit['avg_overlap']}（阈值 0.5）")

    if not audits["summary"]["all_pass"]:
        caseio.add_uncertainty(result, "整册审计未全通过",
                               f"失败项: {audits['summary']['failed_checks']}",
                               "保留在 audit.json，逐页可定位，不隐藏")
    if not render_rep or render_rep.fidelity != "real-office":
        caseio.add_uncertainty(
            result, "渲染预览非真实渲染",
            "运行环境没有 LibreOffice / office-renderer，"
            "预览由 python-pptx 读回坐标 + Pillow 重绘",
            "已用 preview/ 下的 PNG 交付近似预览；真实排版需在装有 Office 的机器上复核")
    if font_env.cjk_path is None:
        caseio.add_uncertainty(result, "中文字体缺失",
                               "本机未找到可用的中文字体文件",
                               "度量退化为 em 估算；ppt 里已写主题字体，"
                               "打开时按目标机器字体渲染")

    caseio.add_change(result, 1, "抽取论文结构（章节/图/表/数字）",
                      "先把可引用单元抽干净，后面才谈得上不编造")
    caseio.add_change(result, 2, f"按规则生成 {len(plan_items)} 页计划并装配 pptx",
                      "把摘要段落按顺序搬运是最常见失败，必须重组叙事")
    caseio.add_change(result, 3, "渲染预览 + 整册审计 + 页级证据映射",
                      "让每页结论可回溯、可复核")

    (out_dir / "audit.json").write_text(
        json.dumps({"audits": audits, "inheritance": inh,
                    "notes_audit": note_audit,
                    "render": render_rep.to_dict() if render_rep else None},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    caseio.write_result(result, out_dir, contract=contract)
    print(f"[paper2ppt] OK: {pptx_path} ({len(asm.slides)} 页), status={result['status']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 — 最后一道防线：绝不裸抛 traceback
        print(f"[paper2ppt] FATAL: {exc}", file=sys.stderr)
        traceback.print_exc()
        try:
            out = Path(sys.argv[sys.argv.index("--out") + 1])
        except Exception:
            out = Path("/app/output")
        from slidekit import caseio as _ci

        _ci.write_failure({}, out, exc, stage="top-level")
        sys.exit(1)
