---
name: publication-ready-figure
description: Turns a research data table into a publication-ready figure with an explainable chart choice — infers the data shape, selects a chart type from a rule table and records why other chart types were rejected, maps data to position/length/color channels with a palette checked against WCAG contrast and grayscale separation, keeps every plotted point traceable to a source-table row, writes a caption that stands alone, and exports vector SVG plus a PNG preview. Use when someone has measurement data and needs a figure for a paper, report, or slide, or needs to know whether an existing figure actually matches its data.
---

# 科研数据可视化（选型可解释 / 编码可核查 / 导出可投稿）

## 1. 用途与适用条件

面向「一张测量表 → 一幅能直接进入投稿或正式报告的图」的任务。

**触发条件**：`/input/case.json` 提供数据表（`materials.data_csv` 或同类键），且任务要求出图 / 图表选型 / 图注 / 发表级导出中的任意一项。

**明确不做**：

- 不做统计推断（p 值、显著性标记来自统计技能，本技能只负责画）；
- 不美化既有图片、不做后期修图；
- 不自行推算误差线：源表没有误差列就不画，并在图注说明「这不是省略，是数据里没有」；
- 不做平滑、插值、拟合曲线——图上每个点都对应源表的一行。

## 2. 输入

`/input/case.json`：

| 字段 | 作用 | 缺省行为 |
|---|---|---|
| `case_id` | 结果标识 | `unknown` |
| `materials.data_csv` / `data` / `dataset` | 数据表路径 | 逐 `rglob` 兜底 |
| `materials.figure_spec` | `question` / `data_types` / `must_show` / `export` | 从列名推断数据形态 |
| `output_contract.required_fields` | 必须回填的顶层字段 | 空 |

自动识别的列角色：分组列（`group`/`arm`/`treatment`/`condition`）、x 列（`time_h`/`time`/`t`/`day`）、y 列（`response`/`value`/`outcome`/`y`）、误差列（`sem`/`se`/`sd`/`std`/`error`）、重复数列（`n`/`count`）。

## 3. 输出

```bash
python3 scripts/plot_figure.py --input /input/case.json --out /app/output
```

| 文件 | 内容 |
|---|---|
| `figure.svg` | 矢量主图（投稿首选，文字可编辑） |
| `figure_preview.png` | 光栅预览（约 300 dpi） |
| `figure_provenance.json` | 每个数据点 → 源表行号的映射 |
| `series_data.json` | 绘制所用序列的数值副本 |
| `caption.md` | 可独立阅读的图注 |
| `result.json` | 契约字段齐全的结构化结果 |

顶层字段：`case_id / status / summary / chart_choice_rationale / visual_encoding / figure_files / caption / uncertainty / evidence / artifacts / rules_applied / changes / contract_coverage`。

## 4. 执行步骤

1. 定位 case 与数据表，逐编码解码 CSV，自动识别分隔符。
2. 推断数据形态（时间序列 / 分类比较 / 分布 / 关系）与分析目的。
3. 从规则表选图型，并**同时记录被否图型与否定理由**。
4. 识别列角色，按组聚合为序列，保留每个点的源行号。
5. 分配配色，并实算对比度与灰度差，不达标就换色。
6. 生成 SVG：网格线 → 坐标轴 → 折线与误差线 → 标记点 → 图例 → 轴标目。
7. 光栅化为 PNG；无外部工具时用内置几何重绘，保证预览与 SVG 同源同坐标。
8. 生成图注：变量、单位、组别与 n、误差线定义、是否平滑、数据来源。
9. 自检：`figure_files` 中每个路径都必须真实存在，否则降级并声明。

## 5. 判定规则（规则表）

**图型选择**（`choose_chart()`）：

| 数据形态 | 选中 | 明确否决并给出理由 |
|---|---|---|
| 时间序列 | 折线 + 误差线 | 柱图（丢失连续性、暗示类别）、饼图（无法表达时间维度） |
| 分类比较 ≤5 类 | 分组柱图 | 饼图（角度不如位置易精确比较） |
| 分类比较 >5 类 | 横向柱图 | 纵向柱（标签不可读） |
| 分布 | 箱线/小提琴 | 只画均值柱（隐藏分布形状与双峰） |

**编码优先级**：位置/长度 > 角度/面积。不用面积或角度夸大差异。

**配色**：Okabe–Ito 色盲友好池，剔除对白底对比度 <3:1 的颜色，并贪心调整保证任意两色灰度差 ≥18（灰度打印可辨）。

## 6. 异常处理

| 场景 | 处理 | status |
|---|---|---|
| case.json 不可读 | failed + traceback 摘要 | `failed` |
| 数据表为空 | failed | `failed` |
| 缺分组/测量列 | failed，列出识别到的 header | `failed` |
| 缺误差列 | 不画误差线，写进图注与 uncertainty | `ok` |
| 无光栅化工具 | 内置几何重绘 PNG；仍失败则声明并降级 | `ok` / `partial` |
| 类别数过多 | 切横向柱图 | `ok` |

## 7. 自查清单

- [ ] 每个数据点都能在 `figure_provenance.json` 里找到源表行号
- [ ] `chart_choice_rationale.rejected_alternatives` 写了被否图型及原因
- [ ] 配色对比度检查 `ok=true`，灰度差 ≥18
- [ ] 图注含变量、单位、组别、n、误差线定义、平滑声明
- [ ] `figure_files` 里的路径真实存在（不虚构预览文件）
- [ ] 误差列缺失时没有自行编造误差线
- [ ] 包内无 token/账号

## 8. 版本与依赖

- 运行时：官方 DeepSeek Harness（Python 3.9+，标准库 + Pillow）
- SVG 由本包手写生成，不依赖 matplotlib
- PNG 光栅化优先级：`rsvg-convert` → `inkscape` → ImageMagick → `cairosvg` → 内置 Pillow 几何重绘
- 已知限制：内置重绘只支持本包生成的图元（rect/line/circle/path/polyline/text），旋转文字在预览中跳过，SVG 本身正常
