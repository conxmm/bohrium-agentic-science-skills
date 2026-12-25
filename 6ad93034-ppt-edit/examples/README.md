# 编辑命令与算子的用法示例

`_selftest/` 里的夹具用于自动化断言；本目录的示例用于演示**真实调用形态**，
可以直接复制成自己的 case.json。

## 示例 1：按组会听众修订（最常用）

```json
{
  "case_id": "my-midterm-review",
  "start_deck": "input/midterm.pptx",
  "command": "fix",
  "audience": "peer",
  "output_contract": {
    "deck_file": "可编辑 pptx 路径",
    "slide_count": "页数",
    "version_log": "版本链路径",
    "notes_present": "是否含讲解备注"
  }
}
```

```bash
python3 scripts/ppt_edit.py --input case.json --out /app/output
```

`fix` 的执行顺序是固定的：**theme → 内容修正 → 备注**。
先搬家（把裸文本框迁到真实版式），再改字，否则改在错误的结构上。

## 示例 2：只做一次定向压缩

```json
{
  "case_id": "trim-method-page",
  "start_deck": "input/midterm.pptx",
  "edits": [
    {"slide": 3, "op": "compress", "ratio": 0.4, "max_chars": 46,
     "why": "方法页 9 条超长 bullet，必然出框；压到版心内"}
  ]
}
```

压缩只删从句，**不删含术语与带单位数值的从句**。如果术语实在挤不进预算，
它会被补回来并记进 `protected_lost`，`status` 降为 `partial` —— 不会静默丢。

## 示例 3：换听众

```json
{
  "case_id": "retarget-for-reviewer",
  "start_deck": "input/midterm.pptx",
  "command": "retarget",
  "audience": "reviewer"
}
```

听众上限（`slidekit/editops.py` 的 `AUDIENCE_PROFILE`）：

| 听众 | bullet 上限 | 压缩率 | 备注 |
|---|---|---|---|
| `advisor` | 4 | 0.75 | 导师关心主线与下一步 |
| `peer` | 4 | 0.85 | 同行关心方法与证据 |
| `expert` | 5 | 0.95 | 专家可承受密度 |
| `reviewer` | 3 | 0.60 | 评审只给最短时间 |
| `general` | 3 | 0.50 | 泛听众只要结论 |

超量的 bullet 不是直接删掉：先压到最短，再按上限截断，
被丢的内容进 `dropped_content`，原文仍留在上一版快照里。

## 示例 4：回退

```bash
python3 scripts/ppt_edit.py --input case.json --out /app/output \
        --command rollback --to 3
```

回退是把 `versions/v3.pptx` 复制回 `academic_deck.pptx` 并追加一条
rollback 轮次，不是重新生成一个"看起来像"的东西。
`VersionChain.open_existing()` 保证二次运行时能读到上一轮的历史。

## 示例 5：没有起始稿时（演示用）

```json
{"case_id": "demo-on-built-in", "command": "fix"}
```

不给 `start_deck` 时，会生成一份**含 6 类故意保留的问题**的起始稿
（裸文本框 / 数字走样 / 图注不符 / 伪造图 / 溢出 / 备注缺失）。
这是给你试编辑器用的夹具，`result.json` 会在 `uncertainty` 里声明
"起始稿为内置样例"，避免被当成真实结果。

## 算子速查

| 算子 | 必填参数 | 效果 |
|---|---|---|
| `compress` | `slide`, `ratio` | 从句级压缩，术语为硬约束 |
| `expand` | `slide`, `source_quotes` | 只追加论文原句；无原句则拒绝 |
| `set_bullets` | `slide`, `bullets` | 直接给定期望文本 |
| `set_title` | `slide`, `title` | 换标题（超长自动降档） |
| `retarget` | `slide`/全局, `audience` | 按听众收敛条数与密度 |
| `replace_notes` | `slide`, `notes` | 换备注（不复述检查由 notes_fix 负责） |
| `theme` | — | 裸文本框迁到真实版式 |

## 怎么核对结果

1. 看 `result.json` 的 `status`：`ok` 表示审计全通过且 pptx 可读回。
2. 看 `main_result.audit_violations`：`before/after/delta` 三个数，
   delta 为负才是真的变好了。
3. 看 `version_log.json`：每一轮的 `why` 与逐页 `diff`，
   以及 `term_check.pass`。
4. 看 `diff_report.md`：人读版改动摘要 + 审计前后对比表。
5. 所有 `uncertainty` 条目都要读完 —— 那是本工具主动交代的"哪里不确定"。
