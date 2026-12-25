---
name: academic-ppt-editing
description: Edits an existing academic presentation deck slide by slide — compresses or expands content, retargets it for a different audience, inserts figures and tables, rewrites speaker notes, and migrates loose text boxes onto a real master — while keeping every revision in a version chain so any round can be rolled back. Use when the user has a deck already and wants it revised, thickened, trimmed, or restyled rather than generated from scratch.
---

# 学术演示稿的生成与编辑

## 1. 这个技能解决什么问题

大多数"演示稿"任务不是从零生成，而是**手上已经有一份稿子**，需要在它上面改：
页太多讲不完、某页字太密、换了个听众（导师 / 评审 / 同行）、要插一张图、
要补讲稿备注、上一版改坏了要退回去。

这类工作的难点不在"会不会改字"，而在三件事：

1. **改完还得是对的。** 压缩一页把 `CPU`、`FIFO`、`p99 2555 ms` 这些术语和
   数字弄丢或改样，稿子就废了 —— 而且往往没人当场发现。
2. **改坏了要能回去。** 手动改回去是幻觉；必须具备"回到第 N 版"的能力，
   并且回去以后内容确实等于那一版。
3. **改在正确的结构上。** 起始稿常见"标题是裸文本框、不在占位符里"。
   在这种稿子上调字号、换主题、批量统一，全都不会跟随 —— 先搬家，再改字。

本技能对这三件事各自给出可执行的机制，而不是建议。

## 2. 运行方式

```bash
python3 scripts/ppt_edit.py --input /input/case.json --out /app/output
```

必填：`--input`（case.json 路径）、`--out`（输出目录）。
`case.json` 里可给的字段：

| 字段 | 作用 | 缺省行为 |
|---|---|---|
| `case_id` | 结果标识 | `unknown` |
| `start_deck` / `deck` / `pptx` | 起始演示稿路径 | 生成内置起始稿（含 6 类故意保留的问题） |
| `command` | `fix`/`compress`/`expand`/`retarget`/`figures`/`notes`/`theme`/`rollback`/`all` | 有 `edits` 则 `all`，否则 `fix` |
| `edits` | 编辑算子列表，见 §4 | 无 |
| `audience` | `advisor`/`peer`/`expert`/`reviewer`/`general` | `peer` |
| `output_contract` | 输出字段清单，形状任意 | 空 |

命令行覆盖：`--command`、`--ratio`、`--audience`、`--to`（rollback 目标版本）、
`--template`（直接指定起始稿，局部试跑用）、`--no-preview`。

## 3. 输出

写入 `--out` 目录：

| 文件 | 内容 |
|---|---|
| `academic_deck.pptx` | 可编辑交付文件（最终版） |
| `version_log.json` | 每轮的 op / 为什么改 / 受影响页 / 逐页 diff / 术语校验 |
| `versions/v{n}.pptx`、`versions/v{n}.json` | 每一版的 pptx 与文本快照，回退用 |
| `diff_report.md` | 人读版改动报告 + 审计前后对比表 |
| `audit.json` | 改动前后的整册审计明细（溢出/字号/长标题/比例/一致性/引用） |
| `preview/*.png` | 渲染预览（真实渲染优先，否则近似预览并声明） |
| `result.json` | 契约要求的结构化结果 |

`result.json` 恒含 `case_id / status / summary / main_result / evidence /
artifacts / rules_applied / uncertainty / changes`；`output_contract` 声明的
每个字段都保证存在（缺实质内容时补空壳并在 `uncertainty` 声明）。

## 4. 编辑算子

每个算子都是"作用于某一页"的一次原子操作，失败不静默：

| 算子 | 参数 | 行为 | 不做什么 |
|---|---|---|---|
| `compress` | `ratio`, `max_chars` | 按从句评分压缩，含术语/数字的从句是硬约束必留 | 不改数字、不换术语、不把 A 的数字挪给 B |
| `expand` | `source_quotes` | 只追加**论文原句** | 没有原句时 `added=0` 并说明，拒绝编造 |
| `set_bullets` | `bullets` | 直接给定期望文本 | 越出字号的自动降档并记录 |
| `set_title` | `title` | 换标题 | 超过字数改走降档并记录 |
| `retarget` | `audience` | 按听众上限收敛条数与密度 | 被丢的内容记进 `dropped_content`，原文留在上一版快照 |
| `replace_notes` | `notes` | 换讲解备注 | 不检查是否复述（由 `notes` 命令统一处理） |
| `theme` | — | 把裸文本框迁到真实母版版式，清空空占位符 | 不删内容；迁移映射逐页记录 |

`theme` 必须**先做**：在裸文本框上调字号，等于把正确的事做在错误的结构上。
`fix` 命令已按此顺序编排（theme → 内容 → 备注）。

## 5. 术语保护

`protected_terms()` 从正文里抽出四类不许被改写的 token：

- 缩写与大写词组：`GPU`、`p99`、`FIFO`
- 驼峰标识：`jobQueue`
- 带单位数值：`4121 ms`、`61.4 jobs/min`、`38%`
- 连字符术语：`rate-aware`

压缩时按从句打分：含术语 +100、含数字 +50、首句 +30。
**权重 ≥100 的从句是硬约束**，即使超出目标字数也保留；
真被挤出预算时，把该从句补回来并记 `protected_lost`，同时把 `status`
降为 `partial` —— 检出即降级，不静默放过。

自测实测（`_selftest/run_selftest.py` T3）：三组样本 × 三档压缩率，
`protected_lost` 全为空；压缩率落在 0.36–0.86，不会"压了个寂寞"。

## 6. 版本链与回退

每次编辑都产出 `v{n}.pptx` + `v{n}.json`，`version_log.json` 记录
`op / what / why / diff / term_check`。回退不是"手改回去"，而是：

```bash
python3 scripts/ppt_edit.py --input case.json --out /app/output --command rollback --to 3
```

把 `versions/v3.pptx` 复制回交付路径，并追加一条 rollback 轮次。
`VersionChain.open_existing()` 让二次运行的 rollback 能读到上一轮的版本历史 ——
否则"回退"在第二次调用时就是空的。

## 7. 内置起始稿

`case.json` 没给起始稿时，生成一份**真的有问题**的起始稿（`slidekit/startdeck.py`），
复刻 6 类真实事故，每一条都能被审计或编辑算子检出：

| 编号 | 事故 | 检出方式 |
|---|---|---|
| E1 | 标题是裸文本框，不继承母版 | `font_ladder` 违规 + `theme` 迁移记录 |
| E2 | 正文写 `38.1%`，论文是 `38%` | `set_title` 前的人工对账；本技能据此改写 |
| E3 | 图注写 FIFO，图上标的是单曲线 | 图注与图不一致，`figures` 复核 |
| E4 | 用自造曲线冒充 Fig. 3 | 图内标注 `FAKE`，`figures` 拒绝引用 |
| E5 | 9 条超长 bullet + 写死 18pt | `text_overflow` 检出 |
| E6 | 一半页无备注 / 备注复述正文 | `notes_audit` 检出 |

这是演示编辑能力用的夹具，不是交付内容；`result.json` 会在 `uncertainty`
里声明"起始稿为内置样例"。

## 8. 边界与已知限制

- **不生成论文内容。** 本技能编辑已有稿子；内容的事实来源仍需用户提供。
  扩写只追加论文原句，没有原句就拒绝。
- **预览可能是近似的。** 环境无 LibreOffice / office-renderer 时，预览由
  python-pptx 读回坐标 + Pillow 重绘，用于核对位置/层级/溢出/页序，
  不能替代真实渲染。此情形在 `uncertainty` 明确声明。
- **字体度量依赖本机字体。** 找不到中文字体时退化为 em 估算，已在
  `uncertainty` 声明；pptx 内写的是主题字体，实际渲染按打开者机器。
- **插图不伪造。** 原图不可得时插入"证据卡"（图注 + 定位 + 明确的
  `SOURCE FIGURE NOT AVAILABLE`），不重绘一个看起来像数据的图。
- **不删页做减法。** `theme` 迁移旧页时摘除的是 `sldIdLst` 里的条目并
  `drop_rel`，避免 package 里残留重复 part（否则会出
  `Duplicate name: ppt/slides/slideN.xml`，文件在别的软件里打不开）。
