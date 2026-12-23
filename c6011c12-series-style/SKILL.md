---
name: scientific-series-figure-style-unifier
description: Unifies the visual style of a series of scientific figures (object rendering, icons, palette, fonts) from a case that declares stages/nodes/bars, and emits editable SVG plus PNG previews together with a reusable style config and asset-to-stage mapping; use when a task asks for consistent styling across multiple related figures, or when new/replacement figures must keep following already-confirmed asset and style rules.
---

# 科研系列图：素材复用与风格统一（G01）

## 1. 用途与适用条件

**解决的真实问题**：一篇论文/一套汇报里的多张图，同类对象画法不同、配色不统一、字体不一致；
新增或替换一张图时要重新调视觉细节，整套图越来越不像一套。

**本 Skill 的做法**：把"视觉规则"从"人/模型的记忆"搬到**一份 style config** 里，
用一个 renderer 渲染所有图。同一对象在任意图里都由同一个函数、同一组 token 画出来，
所以"统一"是机制保证的，不是靠提示词祈祷的。

**应该在以下情况调用**：
- `/input/case.json` 里有多张图（`figures` / `items` / `panels` 等列表），且要求"风格一致"；
- 案例给了对象/素材说明、参考样式、颜色或字体要求，要求把它们固化下来；
- 要求"新增或替换图稿时沿用已确认的素材与样式规则"（需要可复用配置，而不是一次性图）。

**明确不处理的边界**：
1. **不创造科学内容**：只渲染输入里声明的阶段/节点/连接/数值，不补全、不发明对象；
2. **不重排科学布局**：朝向（`left_to_right` / `top_to_bottom`）、节点顺序、连接方向照输入保留；
3. **不做位图素材合成**：位图无法跨分辨率/跨编辑器一致，且是二进制不能进提交包；
   若案例给的是位图参考图，本 Skill 只提取其"视觉规则"（色/线/字号/形状）转成 token，
   并在 `uncertainty` 注明"未直接使用该位图"；
4. 不做数据拟合、不做统计推断、不改数值。

## 2. 输入

**必须读取**：`/input/case.json`、`/input/task.md`。

**case.json 的关键字段**（字段名以实际案例为准，代码做了显式适配）：

| 字段 | 必需 | 说明 |
|---|---|---|
| `case_id` | ✅ | 原样回填进 `result.json` |
| `figures[]` | ✅ | 图稿列表；每项含 `figure_id`、`title`、`panel_tag`、`layout`、`stages[]`、`connectors[]`、`bars[]`、`legend[]` |
| `figures[].stages[].nodes[]` | ✅ | 节点：`node_id`、`label`、`asset` |
| `figures[].connectors[]` | 容错 | `from`/`to`/`label`；缺省则不画连接线 |
| `figures[].bars[]` | 容错 | `label`/`value`/`semantic`；对照类图用 |
| `style_rules` | 容错 | 案例给的样式要求、允许字体、禁止项 |
| `output_contract` | 容错 | 回填进 `main_result.output_contract`，不猜字段 |

**结构适配**（`normalize_case`）：`items`/`panels`/`slides`/`plots` 都当图稿列表；
`nodes` 提升为单 stage；`panels` 映射为 stages；无法识别的字段记入 `uncertainty` 而非猜测。

## 3. 输出

全部写 `/app/output/`（**绝不写进提交包**）：

| 文件 | 说明 |
|---|---|
| `result.json` | 平台元数据，见 §3.1 |
| `figures/<id>.svg` | **主产物**：可编辑矢量图稿（纯文本、无外部引用、无滤镜） |
| `figures/<id>.png` | 预览（运行时产物，二进制不进提交包） |
| `style_resolved.json` | 固化后的样式决议：调色板/线宽/字号/字族实际解析路径 + 复用契约 |
| `asset_stage_map.json` | 素材—阶段对应关系：每个节点用了哪个素材、解析到哪个图标、哪种语义色 |
| `audit_report.json` | 可复算指标：文本保真、节点数守恒、属性合规、对比度、跨图一致性 |
| `render_manifest.json` | 增量渲染清单：figure_id → SVG sha256，以及复用/重渲记录 |

### 3.1 result.json 字段

```json
{
  "case_id": "<原样回填>",
  "status": "ok | partial | failed",
  "summary": "<一句话结论>",
  "main_result": {
    "figures_requested": 0, "figures_total": 0,
    "figures_rendered": 0, "figures_reused": 0,
    "figure_files": [{"figure_id": "", "svg": "", "png": "", "reused": false}],
    "style_config": "/app/output/style_resolved.json",
    "asset_stage_map": "/app/output/asset_stage_map.json",
    "consistency": {"distinct_colors": 0, "fonts_used": [], "icons_used": [], "verdict": ""},
    "fidelity": {"textual_fidelity_min": 0.0, "property_conformance_min": 0.0, "node_count_ok_figures": 0},
    "output_contract": {},
    "incremental_render": {"supported": true, "reused": [], "rendered": [], "command": ""}
  },
  "evidence": [{"claim": "", "source": "", "kind": "table|figure|section"}],
  "artifacts": [{"path": "", "kind": "figure|figure_preview|config|mapping|audit|manifest", "note": ""}],
  "rules_applied": [{"rule": "", "target": "", "effect": ""}],
  "uncertainty": [{"about": "", "why": "", "handling": ""}],
  "changes": [{"round": 1, "what": "", "why": ""}]
}
```

## 4. 执行步骤

| # | 步骤 | 判定规则 | 证据落点 |
|---|---|---|---|
| 1 | 读 `/input/case.json` + `/input/task.md` | 文件缺失/坏编码 → 直接写 `failed`；不猜测内容 | `result.json.error.stage` |
| 2 | 载入 style config / asset mapping / icon library | JSON 解析失败 → `failed`（配置是地基，不能带病渲染） | `error.message` |
| 3 | 字体探测（`font_probe`） | 按 `search_paths → filenames×系统字体目录 → font-discovery/fc-list` 顺序；每个候选都做 **CJK+符号字形覆盖实测**；全失败 → 降级到已接受字体并写 `uncertainty` | `style_resolved.json.font_probe_path`、`uncertainty` |
| 4 | 归一化 case 结构 | 无图稿列表 → `partial`（不崩）；字段不认识 → 记 `uncertainty` | `result.json.uncertainty` |
| 5 | 逐图渲染 SVG | 只用 token 取值；节点数/顺序/朝向照输入；风格由 `Styler` 统一解析 | `figures/*.svg`、`audit_report.json` |
| 6 | 生成 PNG 预览 | 有原生光栅化器就用并记录；没有就用 Pillow **从同一 layout 重绘**（同源，不是截屏） | `audit_report.json#figures[].png.via` |
| 7 | 审计 | 文本保真 < 1 / 属性违规 / 对比度不足 / 节点数不符 → 逐条写进指标，不掩盖 | `audit_report.json` |
| 8 | 写复用产物 | `style_resolved.json`、`asset_stage_map.json`、`render_manifest.json` | 三个 JSON |
| 9 | 写 `result.json` | `ok` 全成功；有未解析素材/字体降级/警告 → `partial`；异常 → `failed` | `result.json` |

**增量渲染（第 5 步的变体）**：
```bash
python scripts/unify_series.py --input /input/case.json --out /app/output --figures fig2
```
只重渲 `fig2`，其余图复用既有文件；`render_manifest.json.unchanged_check` 逐个声明
复用图的 sha256 是否与上次一致（真实跑过：`fig1`/`fig3` 哈希不变）。

## 5. 判定规则（把主观判断外置成规则表）

### 5.1 样式唯一来源
| 规则 | 可执行定义 | 违反时 |
|---|---|---|
| `single_token_source` | 任何图元的 fill/stroke/stroke-width/font-size 都必须能在这份 style config 的取值域里找到 | 审计判 `property_conformance` 违规并列出具体元素 |
| `palette_closed` | 语义色必须同时登记 `<role>` 与 `<role>_soft`；取不到就用 `canvas`，**不允许现场生成新颜色** | 违规项进 `colors_outside_palette`，`verdict=violation` |
| `font_from_config` | 字族只允许 config 里登记的角色；中文文本强制走中文字族（按内容选，不按元素角色选） | `fonts_outside_config` 非空即违规 |
| `icon_from_library` | 图标只能来自 `icons/library.json`；未登记走 alias → keyword_hints → generic_marker | `unresolved_assets` 逐条记录，status 降 `partial` |

### 5.2 科学内容守恒
| 规则 | 可执行定义 |
|---|---|
| `preserve_node_count` | SVG 里 `data-role="node"|"bar"` 的图元数 = 输入声明的节点数 + 数值条数 |
| `preserve_labels` | 输入声明的每个 label 原样出现在 SVG 文本节点中（子串匹配） |
| `preserve_orientation` | stage 的 `orientation` 只影响排布方向，不改变节点顺序；不得重排 |
| `no_invented_text` | 不生成输入里没有的文字（标题/面板号除外，且它们来自输入） |

### 5.3 与"新增图稿"有关的规则
| 规则 | 可执行定义 |
|---|---|
| `config_first_reuse` | 新增图只需在 `figures[]` 追加一项并引用已有 asset id；样式由同一 config 决定 |
| `incremental_only` | 用 `--figures` 只重渲变化图；未列出的图字节级不变 |
| `asset_registry_before_use` | 输入出现未登记素材时，先在 `asset_stage_map.json` 的 registry 里登记，再渲染；否则标 unresolved |

## 6. 异常处理

| 情况 | 降级路径 | status |
|---|---|---|
| `/input/case.json` 不存在 | 写 `failed` + `error.type=FileNotFoundError`，附上期望路径 | `failed` |
| case.json 不是合法 JSON | 依次尝试 utf-8 / utf-8-sig / gb18030；全失败 → `failed` | `failed` |
| 图稿列表为空 | 输出 0 张图 + 诊断，不伪造图稿 | `partial` |
| style config / icon library 坏 | 不渲染（地基坏了渲染出来一定是错的） | `failed` |
| 字体全部找不到 | 降级到已接受字体或内置 sans-serif，度量改估算，写 `uncertainty` | `partial` |
| 单个图标未登记 | generic_marker 兜底 + `unresolved_assets` 记录 | `partial` |
| 连接线端点不存在 | 跳过该线 + `render_warnings` 记录，不静默 | `partial` |
| PNG 渲染失败 | SVG 仍落盘；`png=null` + `uncertainty` | `partial` |
| 预算/时间耗尽 | 已渲染的图与 result.json 照常落盘，`summary` 写明完成到哪 | `partial` |
| 任何未捕获异常 | `run_guard` 兜底写 `failed`（含 traceback 尾部），绝不裸 traceback 退出 | `failed` |

## 7. 自查清单

提交/交付前逐项确认：

- [ ] `result.json` 含 `case_id` 且 `status` 与实际相符（不把 partial 写成 ok）
- [ ] `output_contract` 里要求的每个字段都在 `main_result` 里有对应项
- [ ] 每张图都有 `.svg`（可编辑、文本）与 `.png`（预览）
- [ ] `audit_report.json` 的 `node_count.verdict` 全为 `ok`（或已解释为什么 `unasserted`）
- [ ] `textual_fidelity.value == 1.0`；不足 1.0 的缺失项逐条列在 `missing`
- [ ] `property_conformance` 无违规，或违规项已在 `uncertainty` 说明
- [ ] `colors_outside_palette` 为空；`fonts_outside_config` 为空
- [ ] `uncertainty` 里没有任何"静默替换"——字体/图标/颜色的降级都写了
- [ ] 用 `--figures` 重跑一次，`unchanged_check` 全为 true
- [ ] 提交包里没有 png/jpg/pdf/ttf 等二进制（见 `docs/SELFCHECK.md`）

## 8. 版本与依赖

| 项 | 版本/来源 | 用途 |
|---|---|---|
| Python | 3.10+（实测 3.12.14） | 运行时 |
| Pillow | 12.3.0（实测） | 字体度量、PNG 预览、字形覆盖检测 |
| numpy | 2.3.5（实测，仅自测脚本用到） | 自测像素检查 |
| 标准库 | `json/xml/re/pathlib/hashlib/math` | SVG 文本生成、审计 |
| 字体 | **不打包**；运行时探测（Windows: msyh/msyhbd/simhei/arial；Linux: NotoSansCJK/DejaVu） | 排版 |
| 可选更强渲染器 | `rsvg-convert` / `inkscape`（探测到才用） | SVG→PNG |
| 明确不需要 | cairosvg、matplotlib、fitz | SVG 由脚本直接拼 XML 生成 |

**运行时契约**（平台强制执行）：入口 `/app/submission/SKILL.md`；挂载 `/skills/weekly-skill`；
输入 `/input/case.json` 与 `/input/task.md`；工作目录 `/app/work`；结果 `/app/output`；
必须产出 `/app/output/result.json`，含 `case_id` 与该案例 `output_contract` 全部字段；
预算 64 次模型请求 / 900 秒 / 单次响应含推理 ≤16384 tokens；判分由外部 Harbor 验证器完成
（验证器看不到本仓库）。因此本 Skill 的全部依赖都在包内，不引用仓库外部路径。
