#!/usr/bin/env python3
"""为九个 Skill 生成自测用的最小 case.json 与样例数据。

只用于本地 `_selftest/`，不会进入提交包。
目标：给每个 Skill 一份结构合理、字段齐全、能真正跑通的输入。

用法:
    python docs/make_cases.py --out _selftest
    python docs/make_cases.py --out _selftest --only a0e888fa
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np


def wj(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def wcsv(path: Path, rows: list[list], header: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


# ---------------------------------------------------------------- a0e888fa
def case_cleansing(out: Path) -> dict:
    """刻意注入五类故障：ND/BDL/录入缺失/真值0 混淆、异常值、近似重复、单位不一致、日期文本。"""
    rng = np.random.default_rng(7)
    d = out / "a0e888fa-cleansing"
    header = ["sample_id", "batch", "date", "concentration", "unit", "ph", "note"]
    rows: list[list] = []

    # 正常样
    for i in range(1, 21):
        rows.append([f"S{i:03d}", "B1", f"2024-03-{i:02d}",
                     round(float(rng.normal(12.0, 1.2)), 3), "mg/L", round(float(rng.normal(7.1, 0.15)), 2), ""])

    # 缺失四型
    rows.append(["S021", "B1", "2024-03-21", "", "mg/L", 7.0, "未检测"])          # ND 空
    rows.append(["S022", "B1", "2024-03-22", "-999", "mg/L", 7.05, "低于检出限"])  # BDL 哨兵
    rows.append(["S023", "B2", "2024-03-23", "NA", "mg/L", 7.1, "录入缺失"])       # 录入缺失
    rows.append(["S024", "B2", "2024-03-24", "0", "mg/L", 7.2, "真值0"])           # 真值 0

    # 异常值：一个真实高值，一个疑似失误
    rows.append(["S025", "B2", "2024-03-25", "48.900", "mg/L", 7.0, "疑似污染高峰"])
    rows.append(["S026", "B2", "2024-03-26", "999", "mg/L", 7.0, "加样失误?"])

    # 近似重复：S007 的大小写/空格变体，单位写成 ug/mL（=mg/L）
    rows.append(["S007", "B1", "2024-03-07", "11.20", "ug/mL", 7.15, "重复上报"])
    rows.append([" s007 ", "b1", "2024/03/07", "11.20", "ug/mL", 7.15, "重复上报"])

    # 单位混排：μg/mL 出现多次
    rows.append(["S027", "B3", "2024-03-27", "13.5", "ug/mL", 7.05, ""])
    rows.append(["S028", "B3", "2024-03-28", "1.42E+01", "μg/mL", 7.08, ""])

    # 日期文本混杂 + 空格
    rows.append(["S029", "B3", "2024/3/29", "12.8", " mg/L ", 7.1, ""])

    data_csv = d / "measurements.csv"
    wcsv(data_csv, rows, header)

    # 数据字典
    ddict = {
        "fields": [
            {"name": "sample_id", "type": "string", "desc": "样品编号，主键组成部分",
             "constraints": "去空格、统一大写"},
            {"name": "batch", "type": "string", "desc": "批次",
             "constraints": "大写"},
            {"name": "date", "type": "date", "desc": "采样日期",
             "constraints": "ISO 8601 YYYY-MM-DD，禁止存为文本"},
            {"name": "concentration", "type": "float", "desc": "目标物浓度",
             "constraints": "有效位 3，物理下限 0，物理上限 100 mg/L",
             "missing_codes": {"ND": "未检测", "BDL": "-999 表示低于检出限",
                               "NA": "录入缺失", "0": "真值 0"}},
            {"name": "unit", "type": "string", "desc": "浓度单位",
             "canonical": "mg/L", "aliases": {"ug/mL": 1.0, "μg/mL": 1.0, "µg/mL": 1.0}},
            {"name": "ph", "type": "float", "desc": "pH", "constraints": "0..14"},
        ],
        "primary_key": ["sample_id", "date"],
        "unit_rules": {"canonical": "mg/L", "conversions": {"ug/mL": 1.0, "μg/mL": 1.0}},
    }
    wj(d / "data_dictionary.json", ddict)

    # 工单
    workorder = {
        "case_id": "A0E-CASE-01",
        "objective": "按数据字典完成五类清洗并输出质量报告",
        "must_do": ["missing_value_typing", "outlier_flagging", "duplicate_dedup",
                    "unit_and_format_conversion", "quality_report"],
    }
    wj(d / "workorder.json", workorder)

    return {
        "case_id": "A0E-CASE-01",
        "task": "科研数据清洗与处理",
        "materials": {
            "data_csv": "measurements.csv",
            "data_dictionary": "data_dictionary.json",
            "workorder": "workorder.json",
            "quality_rules": "data_dictionary.json#unit_rules",
        },
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "cleaned_table", "quality_report",
                "field_issue_list", "conversion_log", "rules_applied", "uncertainty"
            ],
            "cleaned_table": "各行清洗后记录，缺失值以 typed marker 保留",
            "quality_report": "每字段缺失率/异常条数/重复组/转换记录，须与结果表一致",
        },
    }


# ---------------------------------------------------------------- c0e1e220
def case_statistics(out: Path) -> dict:
    rng = np.random.default_rng(11)
    d = out / "c0e1e220-statistics"
    header = ["group", "value", "site", "weight_kg"]
    rows: list[list] = []
    for g, mu, sd, n in [("control", 100.0, 8.0, 24),
                         ("treated", 92.0, 9.0, 24),
                         ("placebo", 99.0, 8.5, 22)]:
        for i in range(n):
            site = "S1" if i % 2 == 0 else "S2"
            rows.append([g, round(float(rng.normal(mu, sd)), 2), site,
                         round(float(rng.normal(62, 6)), 1)])
    wcsv(d / "observations.csv", rows, header)

    # 一个小的 SQLite 也备着（题目 resources 提到 SQLite）
    import sqlite3
    db = d / "observations.db"
    if db.exists():
        db.unlink()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE obs (group_name TEXT, value REAL, site TEXT, weight_kg REAL)")
    con.executemany("INSERT INTO obs VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()

    wj(d / "analysis_plan.json", {
        "primary_question": "treated 与 control 的 value 均值是否有显著差异",
        "alpha": 0.05,
        "report": ["descriptive", "assumption_check", "test", "effect_size",
                   "confidence_interval", "interpretation"],
        "secondary": ["placebo vs control", "site 作为分层因素"],
    })

    return {
        "case_id": "C0E-CASE-01",
        "task": "统计分析与结果解读",
        "materials": {
            "data_csv": "observations.csv",
            "data_sqlite": "observations.db",
            "analysis_plan": "analysis_plan.json",
        },
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "descriptives", "assumption_checks",
                "inference", "effect_sizes", "confidence_intervals",
                "interpretation", "uncertainty"
            ],
            "inference": "方法与统计量、自由度、p 值、所用软件实现",
        },
    }


# ---------------------------------------------------------------- 9562cc8d
def case_visualization(out: Path) -> dict:
    rng = np.random.default_rng(13)
    d = out / "9562cc8d-visualization"
    header = ["time_h", "group", "response", "sem", "n"]
    rows: list[list] = []
    for g, base in [("ctrl", 1.0), ("drugA", 0.6), ("drugB", 0.35)]:
        for t in range(0, 7):
            v = base * float(np.exp(-0.25 * t)) + 0.05
            rows.append([t, g, round(v, 4), round(0.04 * (1 + t * 0.1), 4), 6])
    wcsv(d / "timecourse.csv", rows, header)

    wj(d / "figure_spec.json", {
        "question": "三种处理下 response 随时间衰减的差异",
        "data_types": {"time_h": "continuous", "group": "categorical", "response": "continuous",
                       "sem": "uncertainty", "n": "replicate_count"},
        "must_show": ["uncertainty", "units", "group legend", "n per point"],
        "export": {"svg": True, "png_preview": True, "dpi": 300,
                   "colorblind_safe": True},
    })

    return {
        "case_id": "V1S-CASE-01",
        "task": "科研数据可视化",
        "materials": {
            "data_csv": "timecourse.csv",
            "figure_spec": "figure_spec.json",
        },
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "chart_choice_rationale",
                "visual_encoding", "figure_files", "caption", "uncertainty"
            ],
            "figure_files": "SVG 主图 + PNG 预览，路径在 /app/output",
        },
    }


# ---------------------------------------------------------------- 6aefb2fd
def case_multistep(out: Path) -> dict:
    rng = np.random.default_rng(17)
    d = out / "6aefb2fd-multistep"
    header = ["id", "arm", "baseline", "followup", "age"]
    rows: list[list] = []
    for i in range(1, 61):
        arm = "A" if i % 2 else "B"
        b = float(rng.normal(50, 10))
        delta = -4.0 if arm == "A" else -1.0
        rows.append([i, arm, round(b, 2), round(b + delta + float(rng.normal(0, 3)), 2),
                     int(rng.integers(35, 70))])
    wcsv(d / "trial.csv", rows, header)

    wj(d / "pipeline_spec.json", {
        "stages": ["import", "field_processing", "statistics", "figure", "report"],
        "must_record": ["input", "rule", "result", "failure_state"],
    })

    return {
        "case_id": "MSA-CASE-01",
        "task": "科研多步骤数据分析",
        "materials": {"data_csv": "trial.csv", "pipeline_spec": "pipeline_spec.json"},
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "stages", "aggregate_numbers",
                "figure_files", "report", "uncertainty"
            ],
            "stages": "每步 {name, input, rule, result, failure_state}",
            "aggregate_numbers": "报告中每个汇总结论须能回到 stages 中间产物",
        },
    }


# ---------------------------------------------------------------- c6011c12
def case_series_style(out: Path) -> dict:
    d = out / "c6011c12-series-style"
    figs = d / "figures"
    figs.mkdir(parents=True, exist_ok=True)

    def svg_card(path: Path, nodes: list[str], accent: str) -> None:
        boxes = []
        for i, label in enumerate(nodes):
            x = 60 + i * 150
            boxes.append(
                f'<rect x="{x}" y="90" width="120" height="60" rx="8" '
                f'fill="#ffffff" stroke="{accent}" stroke-width="2"/>'
                f'<text x="{x + 60}" y="126" text-anchor="middle" '
                f'font-family="sans-serif" font-size="14" fill="#222">{label}</text>'
            )
            if i < len(nodes) - 1:
                boxes.append(
                    f'<line x1="{x + 120}" y1="120" x2="{x + 150}" y2="120" '
                    f'stroke="{accent}" stroke-width="2" marker-end="url(#a)"/>'
                )
        path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="240" '
            'viewBox="0 0 800 240">'
            '<defs><marker id="a" markerWidth="8" markerHeight="8" refX="6" refY="3" '
            'orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="' + accent + '"/></marker></defs>'
            + "".join(boxes) + "</svg>",
            encoding="utf-8",
        )

    svg_card(figs / "fig1_pipeline.svg", ["Raw", "Cleaning", "Analysis", "Report"], "#1f77b4")
    svg_card(figs / "fig2_pipeline.svg", ["Input", "Model", "Output"], "#d62728")

    wj(d / "style_ref.json", {
        "tokens": {
            "palette": {"primary": "#1f77b4", "secondary": "#2ca02c",
                        "accent": "#d62728", "neutral": "#444444", "text": "#222222"},
            "font": {"family": "Noto Sans SC", "size_ladder": [28, 22, 16, 14, 12]},
            "stroke": {"box": 2, "line": 2, "radius": 8},
            "node_shape": "rounded-rect",
            "background": "#ffffff",
        },
        "must_preserve": ["node_count", "edge_direction", "scientific_labels"],
    })

    return {
        "case_id": "G01-CASE-01",
        "task": "科研绘图·系列图风格统一",
        "materials": {
            "figures": ["figures/fig1_pipeline.svg", "figures/fig2_pipeline.svg"],
            "style_reference": "style_ref.json",
        },
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "unified_figures",
                "asset_stage_mapping", "style_config", "uncertainty"
            ],
            "unified_figures": "每张图 SVG（可编辑）+ PNG 预览",
            "style_config": "可复用样式配置，新增图稿沿用同一份",
        },
    }


# ---------------------------------------------------------------- f2630d48
def case_label_typeset(out: Path) -> dict:
    d = out / "f2630d48-label-typeset"
    figs = d / "figures"
    figs.mkdir(parents=True, exist_ok=True)

    # 带错字的图：Teperature / 单位写成 mg/l / 缺 ± 符号
    (figs / "fig_g04.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="720" height="360" viewBox="0 0 720 360">'
        '<rect x="0" y="0" width="720" height="360" fill="#ffffff"/>'
        '<circle cx="180" cy="180" r="70" fill="none" stroke="#1f77b4" stroke-width="3"/>'
        '<line x1="250" y1="180" x2="470" y2="180" stroke="#1f77b4" stroke-width="3"/>'
        '<circle cx="540" cy="180" r="70" fill="none" stroke="#d62728" stroke-width="3"/>'
        '<text x="180" y="110" text-anchor="middle" font-family="sans-serif" '
        'font-size="16" fill="#222">Teperature</text>'
        '<text x="180" y="285" text-anchor="middle" font-family="sans-serif" '
        'font-size="16" fill="#222">25.3 mg/l</text>'
        '<text x="540" y="110" text-anchor="middle" font-family="sans-serif" '
        'font-size="16" fill="#222">Conc.</text>'
        '<text x="540" y="285" text-anchor="middle" font-family="sans-serif" '
        'font-size="16" fill="#222">12.7 mg/l</text>'
        '<text x="360" y="172" text-anchor="middle" font-family="sans-serif" '
        'font-size="14" fill="#444">diffuses</text>'
        "</svg>",
        encoding="utf-8",
    )

    wj(d / "label_table.json", {
        "target_language": "bilingual",
        "corrections": [
            {"object": "circle_left.title", "wrong": "Teperature",
             "correct_zh": "温度", "correct_en": "Temperature",
             "reason": "拼写错误，缺字母 m"},
            {"object": "circle_left.value", "wrong": "25.3 mg/l",
             "correct_zh": "25.3 mg/L", "correct_en": "25.3 mg/L",
             "reason": "单位规范：L 须大写"},
            {"object": "circle_right.title", "wrong": "Conc.",
             "correct_zh": "浓度", "correct_en": "Concentration",
             "reason": "缩写展开，避免歧义"},
            {"object": "circle_right.value", "wrong": "12.7 mg/l",
             "correct_zh": "12.7 mg/L", "correct_en": "12.7 mg/L",
             "reason": "单位规范：L 须大写"},
            {"object": "arrow_label", "wrong": "diffuses",
             "correct_zh": "扩散", "correct_en": "Diffusion",
             "reason": "保持术语一致"},
        ],
        "preserve": ["circle geometry", "arrow direction", "colors", "node count"],
    })

    return {
        "case_id": "G04-CASE-01",
        "task": "科研绘图·文字修正与中英双语排版",
        "materials": {
            "figure": "figures/fig_g04.svg",
            "label_table": "label_table.json",
        },
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "corrected_figure",
                "label_checklist", "layout_notes", "uncertainty"
            ],
            "corrected_figure": "SVG + PNG 预览，语言版本符合 target_language",
            "label_checklist": "每条 原文 → 修正后 → 依据",
        },
    }


# ---------------------------------------------------------------- ppt 三题
PAPER_MD = """# Ion Transport in Composite Membranes

## Abstract
We study ion transport in composite membranes and report a 37% conductivity
improvement at 25 °C relative to the pristine reference.

## Introduction
Membrane conductivity limits electrochemical device efficiency.

## Methods
Composite membranes were prepared by solution casting. Conductivity was
measured by electrochemical impedance spectroscopy (EIS) from 1 Hz to 1 MHz.

## Results
Figure 1 shows conductivity versus temperature. Figure 2 shows the Arrhenius
fit; activation energy falls from 24.1 to 16.8 kJ/mol.
Table 1 lists sample compositions.

## Discussion
The improvement is attributed to percolating interfaces.

## Limitations
Samples were measured in fully hydrated conditions only; dry-state behaviour
was not characterized.
"""


def _paper(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    p = out / "paper.md"
    p.write_text(PAPER_MD, encoding="utf-8")
    return p


def case_paper2ppt(out: Path) -> dict:
    d = out / "c7b80f0d-paper2ppt"
    _paper(d)
    wj(d / "constraints.json", {
        "audience": "同行评审/组会",
        "duration_min": 12,
        "slide_count": 8,
        "language": "zh-en-bilingual",
        "must_include": ["problem", "method", "key_result", "limitation"],
        "evidence_rule": "每页须给论文图/表/章节定位",
    })
    return {
        "case_id": "P2P-CASE-01",
        "task": "论文转学术 PPT",
        "materials": {"paper": "paper.md", "constraints": "constraints.json"},
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "deck_pptx", "preview_images",
                "slide_outline", "evidence_map", "speaker_notes", "uncertainty"
            ],
            "deck_pptx": "可编辑 pptx，路径 /app/output",
            "evidence_map": "每页 → 论文图/表/章节",
        },
    }


def case_ppt_edit(out: Path) -> dict:
    d = out / "6ad93034-ppt-edit"
    _paper(d)
    wj(d / "edit_instructions.json", {
        "start_from": "scratch",
        "instructions": [
            {"round": 1, "op": "outline", "detail": "建 6 页骨架：背景/方法/结果1/结果2/局限/结论"},
            {"round": 2, "op": "compress", "target": "methods", "detail": "方法压到 3 条要点"},
            {"round": 3, "op": "audience_switch", "target": "reviewers",
             "detail": "增加不确定性表述"},
        ],
        "must_keep_terms": ["conductivity", "EIS", "activation energy", "kJ/mol"],
    })
    return {
        "case_id": "APT-CASE-01",
        "task": "学术 PPT 生成与编辑",
        "materials": {"paper": "paper.md", "edit_instructions": "edit_instructions.json"},
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "deck_pptx", "preview_images",
                "rounds", "terminology_check", "uncertainty"
            ],
            "rounds": "每轮 {round, what, why, rollback}",
        },
    }


def case_template_adapt(out: Path) -> dict:
    d = out / "710fbc72-template-adapt"
    _paper(d)
    wj(d / "template_spec.json", {
        "masters": {
            "academic": {
                "layouts": ["Title Slide", "Title and Content", "Two Content", "Section Header"],
                "type_scale": {"title": 32, "subtitle": 20, "body": 18, "caption": 12},
                "palette": {"primary": "#1f3864", "accent": "#2e75b6",
                            "text": "#1a1a1a", "background": "#ffffff"},
                "footer": "Confidential — internal review",
            }
        },
        "input_deck": "build_by_script",
        "constraints": {
            "max_title_chars": 42,
            "min_body_pt": 14,
            "footer_on_every_slide": True,
            "no_text_overflow": True,
        },
    })
    return {
        "case_id": "TPL-CASE-01",
        "task": "学术 PPT 模板与格式适配",
        "materials": {"paper": "paper.md", "template_spec": "template_spec.json"},
        "output_contract": {
            "required_fields": [
                "case_id", "status", "summary", "deck_pptx", "preview_images",
                "layout_inheritance", "type_ladder", "consistency_report", "uncertainty"
            ],
            "layout_inheritance": "每页用了哪个 master/layout、继承关系是否可查",
        },
    }


BUILDERS = {
    "a0e888fa": case_cleansing,
    "c0e1e220": case_statistics,
    "9562cc8d": case_visualization,
    "6aefb2fd": case_multistep,
    "c6011c12": case_series_style,
    "f2630d48": case_label_typeset,
    "c7b80f0d": case_paper2ppt,
    "6ad93034": case_ppt_edit,
    "710fbc72": case_template_adapt,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="_selftest", type=Path)
    ap.add_argument("--only", default=None, help="只生成某一个，如 a0e888fa")
    args = ap.parse_args()

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    ids = [args.only] if args.only else list(BUILDERS)
    for cid in ids:
        if cid not in BUILDERS:
            print(f"未知案例 {cid}")
            continue
        case = BUILDERS[cid](out)
        target = out / f"{cid}-{case['case_id'].replace('-', '')}.case.json"
        wj(target, case)
        print(f"ok  {cid:12s} -> {target.name}")

    print(f"\n全部写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
