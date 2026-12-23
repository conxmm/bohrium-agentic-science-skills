# 示例（示例，不是正式结果）

`example_case.json` 是一份**合成的最小样例**，用于本地跑通管线、演示输入结构。
它**不是**平台测试数据，也**不是**任何正式结果；真实案例由平台通过 `/input/case.json` 注入。

## 它演示了什么

| 图 | 版式 | 演示点 |
|---|---|---|
| `fig1` | `skeleton_flow` | 横向工艺链、连接线带中文标签、图例复用对象 spec 上色 |
| `fig2` | `grouped_bars` | 节点行 + 数值条（同一 case 同时声明 nodes 与 bars，两次都画，不丢声明） |
| `fig3` | `skeleton_flow` | 4 节点链、不同语义色的图标（离子/位点/读数） |

## 怎么跑

```bash
python scripts/unify_series.py --input examples/example_case.json --out ./_out
# 只重渲 fig2（增量验证）
python scripts/unify_series.py --input examples/example_case.json --out ./_out --figures fig2
```

产物会写到 `--out` 指定的目录（示例里是工作目录下的 `_out`，**不要**写进提交目录）。

## 输入结构速览

```json
{
  "case_id": "G01-EXAMPLE-SERIES",
  "figures": [{
    "figure_id": "fig1",
    "title": "…", "panel_tag": "(a)", "width": 820,
    "stages": [{"stage_id": "s1", "label": "", "orientation": "left_to_right",
                "nodes": [{"node_id": "n1", "label": "前驱体", "asset": "raw-material"}]}],
    "connectors": [{"from": "n1", "to": "n2", "label": "升温"}],
    "legend": [{"asset": "mesopore-channel", "text": "介孔通道"}]
  }],
  "style_rules": {"preserve": ["node_count", "orientation", "labels"]},
  "output_contract": {"required_files": ["result.json", "figures/*.svg"]}
}
```

`asset` 的值需要在 `templates/assets_mapping.json` 里登记（或能被 alias/keyword 命中），
否则会走兜底图标并在 `uncertainty` 里记录。
