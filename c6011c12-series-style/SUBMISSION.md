## 好任务

**面向的任务类型**：科研插图里"系列图"的一致性维持——一篇论文/一套研究汇报中多张相关图稿，
同类对象（孔道、离子、节点、对照条……）在不同图里必须画法一致、配色统一、字体一致；
新增或替换其中一张图时，还要能沿用已经确认的素材与样式规则。

**适用对象与场景**
- 输入给的是"图稿 + 对象说明 + 可用素材 + 参考样式要求"的案例（典型是 G01 系列图）；
- 需要交付的是**实际图稿**（不是建议），并且要留下**可复用**的素材对应关系与样式配置；
- 后续还会增补图稿，希望新图自动继承视觉规则。

**典型输入**：`/input/case.json` 里有多张图，每张图声明 `stages[]`（`nodes[]` + `asset` 引用）、
`connectors[]`、可选的 `bars[]`、`legend[]`，以及 `style_rules`（允许字体、禁止项）与 `output_contract`。

**期望产出**：每张图一份可编辑 SVG + 一份 PNG 预览；一份固化的 `style_resolved.json`；
一份 `asset_stage_map.json`（对象→图标→语义色→阶段）；一份可复算的 `audit_report.json`；
满足 `output_contract` 的 `result.json`。

**明确不处理**：不创造科学内容（不补对象、不改数值）、不重排科学布局（朝向/顺序/连接方向照输入）、
不直接合成位图素材（只从位图提取视觉规则）、不做统计与拟合。

**为什么值得做**：这类"多图一致性"工作真实存在且极其消耗人力——每次加一张图都要重新对齐
线宽、字号、语义色、图标画法。把它变成"一份配置 + 一个渲染器"之后，一致性从**人工审阅**
变成**机制约束**，而且可以审计、可以增量更新。评测维度（素材用对 / 风格统一 / 内容完整 / 交付合规）
恰好全部是可机器复核的，因此值得工程化。

## 好作品

**设计分工**

| 文件 | 角色 |
|---|---|
| `SKILL.md` | 入口：触发条件、输入输出、9 步流程、判定规则表、异常路径 |
| `templates/style_config.json` | **唯一视觉真值**：palette（含每个语义角色的 `<role>`/`<role>_soft`）、stroke_widths、type_scale、radii、object 画法、font 角色、audit 阈值、禁止项 |
| `templates/assets_mapping.json` | 素材解析契约：resolution_order、aliases、keyword_hints、defaults |
| `templates/icons/library.json` | 矢量图标库（只用 path/circle/rect 原语）+ alias/fallback 策略 |
| `scripts/unify_series.py` | 入口：`--input/--out/--style/--assets/--icons/--figures/--dry-run` |
| `scripts/figure_render.py` | 统一 renderer：`Styler` 强制 token 取值、`Measurer` 用真字体量宽度、三种版式共用一个节点卡函数 |
| `scripts/svg_draw.py` | 直接拼 XML 输出可编辑 SVG（零渲染库） |
| `scripts/svg_to_png.py` + `scripts/png_preview.py` | 从**同一 layout** 重绘 PNG 预览，并做渲染器能力探测 |
| `scripts/series_audit.py` | 把"风格是否统一"变成可复算指标（解析交付的 SVG 文本，不信渲染器自述） |
| `scripts/font_probe.py` | 字体探测 + 字形覆盖实测 + 降级留痕（不打包字体） |
| `scripts/run_guard.py` | 绝不 traceback：任何情况下写出 `result.json` |

**主要步骤**：读输入 → 载配置 → 探字体 → 归一化 case → 逐图渲染 SVG → 同源出 PNG →
审计 → 写复用产物 → 写 `result.json`。

**关键判断规则**（详见 SKILL.md §5）
- `single_token_source`：任何颜色/线宽/字号必须命中 config 取值域，否则审计列出违规元素；
- `palette_closed`：语义色必须成对登记，取不到就回退 canvas——**不允许现场生成新颜色**
  （自测中这条真的抓到过一次 `#f3f4f6` 越域，当场修好配置）；
- `preserve_node_count` / `preserve_labels`：节点数与标签以**输入声明**为金标准；
- `config_first_reuse`：新增图追加 `figures[]` 项即可，样式由同一 config 决定。

**如何调用并复用到新案例**
```bash
# 全量渲染
python scripts/unify_series.py --input /input/case.json --out /app/output
# 只渲新增/替换的那张图，其余复用
python scripts/unify_series.py --input /input/case.json --out /app/output --figures fig4
# 换一套风格（例如期刊 A 的色板）
python scripts/unify_series.py --input case.json --out out --style my_style.json
```
复用新案例时只需要：① 新 case 的对象名在 `assets_mapping.json` 里有登记（或走 keyword_hints）；
② 如需调整视觉，改 style config 一处即可，全部图一起变。

## 好效果

**实际做过的验证**（全部在本地 `_selftest/` 真跑，未提交）：

1. **自备 3 图样例**（`examples/example_case.json`：工艺流程图 / 对照分组条 / 表征示意），
   每张图的文本保真、属性合规、节点数守恒、WCAG 对比度均为 1.0 / ok：
   ```
   fig1 prop 1.0 node ok txt 1.0 contrast 1.0   (820x216)
   fig2 prop 1.0 node ok txt 1.0 contrast 1.0   (820x314)
   fig3 prop 1.0 node ok txt 1.0 contrast 1.0   (820x182)
   ```
   跨图去重颜色 12 个、越出 palette 0 个；字体族 2 个、越出 config 0 个。
2. **目视复核 PNG 后发现并修掉 4 个真实缺陷**（这是我最看重的验证，因为指标全绿时
   图仍可能是错的）：
   - 中文连接线标签被按元素角色选了拉丁字族 → 渲染成豆腐块；改为**按文本内容选字族**；
   - `<defs>` 里的 marker 路径被当成可见图元，PNG 左上角多了一个三角；改为剥离 defs；
   - PNG 箭头没有乘画布缩放，箭头飘到标题区；修好后箭头与 SVG 一致；
   - 图例色块用"语义色"、节点用"对象 spec 色"，两套颜色不一致；改为图例走同一份 object spec。
3. **增量渲染**：只重渲 `fig2`，`fig1`/`fig3` 复用，`render_manifest.json.unchanged_check`
   两个 key 均为 true（sha256 未变）。
4. **失败路径 6 项**全部按契约落盘（不 traceback）：
   缺输入 → `failed` exit 1；空图稿列表 → `partial`；坏 JSON → `failed`；
   坏 style config → `failed`；字体全缺失 → `partial` 且 `uncertainty` 明确写出降级；
   审计喂空串/半截 XML/非 XML 文本 → 不崩。
5. **审计器的有效性反证**：故意保留一次"语义软色未登记"的状态，审计立刻给出
   `colors_outside_palette={"#f3f4f6": 2}` 与 `verdict=violation`，证明指标不是装饰。

**仍会失败/受限的情况**
- **输入用词与素材库差得太远**（既不在 alias 也不命中 keyword_hints）→ 只能兜底
  generic_marker，图标语义会弱化（`status=partial` 且 `unresolved_assets` 记录）；
- **自由版式**（斜向、环形、嵌套多级流程）目前只覆盖"横向链式 / 纵向列表 / 节点行+数值条"
  三种骨架，超出时会把节点铺开但不保证与原图几何一致——**不声称几何等价**；
- **位图参考图**只提取视觉规则，不做位图复用；
- 复杂排版（多行标签折行、双栏混排）不在本 Skill 范围内，见姊妹 Skill
  `f2630d48-label-typeset`（标签修正与中英双语排版）；
- 未做 GPU/大图性能优化；单图 820px 宽、2× 预览在本机毫秒级，超大画布未测。
