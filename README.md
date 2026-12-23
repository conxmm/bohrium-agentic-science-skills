# Bohrium Agentic Science — 九个可复用 Agent Skill

面向 [Bohrium Playground — Agentic Science](https://play.bohrium.com) 九个「Harbor Skill 编写」
挑战的作品集。每个目录是一份可被 Agent 加载并执行的 skill 包：一个 `SKILL.md`
入口，加上实际运行所需的脚本、规则配置、模板与文档。

## 这些作品解决什么问题

科研工作里有大量**高频、可检查、却极容易一次做错**的任务：把脏数据洗成能进统计的表、
把观测变成能支持结论的统计推断、把数据变成读者能读懂且不误导的图、把论文重组成本该讲
清楚的汇报幻灯片。这些任务单看都不难，难点在于**必须反复做对，并且让别人能核对**。

现有通用 Agent 在这类任务上的失败很集中：不读数据字典就直接套通用脚本；把「未检测」
和「检测为 0」混为一谈；用均值一把填掉缺失；去重只删完全相同的整行；单位转换静默丢精度；
图表放着占位图或凭空生成的曲线；PPT 把摘要整段塞进文本框、模板字体配色页脚被覆盖；
导出后字体被替换、文字溢出、图片被裁；多轮迭代后回不到上一版。

这九份 skill 的共同设计取向是：**把判断外置成可读的规则，把结果落成可复核的证据。**

三条贯穿全部作品的原则：

1. **规则可读**——字段级处理策略、图表选择、版式约束都写成配置或规则表，而不是埋在
   模型的一次性判断里。同一份输入重跑，得到同一份结论。
2. **证据可回到源头**——每条结论都要能指回原始行号、论文图号、章节或数据字段。报告里
   的数字必须与结果表对得上，这一点在代码里写成断言而不是靠自觉。
3. **失败要诚实**——缺文件、空表、单位不明、占位符缺失、预算耗尽，都要降级成
   `status: "partial"` 或 `"failed"` 并写明限制，而不是静默补一个看起来合理的值。

## 目录

| 目录 | 挑战 | 主题 | 核心能力 |
|---|---|---|---|
| [`a0e888fa-cleansing`](a0e888fa-cleansing/) | `challenge-a0e888fa` | 科研数据清洗与处理 | 缺失值分型、异常判定、去重、单位转换、质量报告 |
| [`c0e1e220-statistics`](c0e1e220-statistics/) | `challenge-c0e1e220` | 统计分析与结果解读 | 概括、假设检查、推断、效应量、区间、解读 |
| [`9562cc8d-visualization`](9562cc8d-visualization/) | `challenge-9562cc8d` | 科研数据可视化 | 图表选择、视觉编码、标注图注、可发表导出 |
| [`6aefb2fd-multistep`](6aefb2fd-multistep/) | `agent-6aefb2fd` | 科研多步骤数据分析 | 导入→处理→统计→作图→报告 全链路编排与回溯 |
| [`c6011c12-series-style`](c6011c12-series-style/) | `challenge-c6011c12` | 科研绘图·系列图素材与风格统一 | 样式 token、素材映射、批量渲染与增量复用 |
| [`f2630d48-label-typeset`](f2630d48-label-typeset/) | `challenge-f2630d48` | 科研绘图·文字修正与双语排版 | 标签核对、科学符号、中英双语、换行与字号 |
| [`c7b80f0d-paper2ppt`](c7b80f0d-paper2ppt/) | `ppt-c7b80f0d` | 论文转学术 PPT | 叙事重组、页级证据映射、讲解备注、渲染预览 |
| [`6ad93034-ppt-edit`](6ad93034-ppt-edit/) | `ppt-6ad93034` | 学术 PPT 生成与编辑 | 建页、按指令改写、插图、版本迭代与回退 |
| [`710fbc72-template-adapt`](710fbc72-template-adapt/) | `ppt-710fbc72` | 学术 PPT 模板与格式适配 | 母版继承、字号阶梯、图表等比、批量一致性 |

## 平台运行契约

九个 skill 都按 Bohrium Harbor 的统一运行契约设计：

| 项目 | 约定 |
|---|---|
| 提交入口 | `/app/submission/SKILL.md` |
| 实际挂载位置 | `/skills/weekly-skill` |
| 运行时输入 | `/input/case.json` 与 `/input/task.md` |
| 工作目录 | `/app/work` |
| 结果目录 | `/app/output` |
| 元数据 | `/app/output/result.json`，含 `case_id` 与案例 `output_contract` 全部字段 |
| 预算 | 64 次模型请求 / 900 秒 / 单次响应含推理 ≤ 16384 tokens |
| 判分 | 外部 Harbor 验证器 |

因此每份 `SKILL.md` 都不假设自己能读到本仓库：它先读 `/input/case.json`，
按 `case_id` 与 `output_contract` 组织输出，并在任何一步失败时仍写出诚实的部分结果。

## 提交包约定

提交包只收文本文件（`.md .txt .json .yaml .py .sh .csv .svg .html` 等）。
`pdf/docx/pptx/xlsx/png/zip` 等二进制**不进入**提交包——但它们可以作为**运行时产物**
出现在 `/app/output`，这一点在脚本注释里写明。

每个 skill 目录根部含 `SKILL.md`、`SUBMISSION.md`、`GITHUB_URL.txt` 三个必需文件。

## 本仓库的公用工具

`docs/` 下是九个作品共用的开发与验收工具，不属于任何单份提交包：

- [`docs/SKILL_CONTRACT.md`](docs/SKILL_CONTRACT.md) — 共通施工规范与验收标准
- [`docs/check_submission.py`](docs/check_submission.py) — 提交包合法性自查（文件类型 / 体积 / 凭据 / 必备文件）
- [`docs/make_cases.py`](docs/make_cases.py) — 生成九个 skill 的本地自测输入
- [`docs/extract_trace.js`](docs/extract_trace.js) — 从 DSH 原生会话日志提取真实轨迹（含凭据脱敏）
- [`docs/gh_push.py`](docs/gh_push.py) — 无需本地 git 的仓库推送

## 真实性声明

所有 `SUBMISSION.md` 的「好效果」一节只写实际做过的验证：用自备样例跑通的流程、
生成并读回校验过的 pptx、逐项对照过的标签表。**没有**编造的基准分数，也**没有**
未实际执行却写成已完成的检查。各 skill 的 `result.json` 中 `status` 字段如实反映
完成度，`uncertainty` 字段列出已知限制。

## 许可

MIT
