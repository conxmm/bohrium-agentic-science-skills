# 共通技能包契约 (Skill Package Contract)

本文件是九个 Bohrium / Playground Harbor Skill 任务的统一施工规范。
所有作品必须逐条满足，评审用它判断这份提交包是否合法、是否可被判分器执行。

---

## 1. 运行时契约（平台强制执行，不可协商）

| 项目 | 约定值 |
|---|---|
| 执行框架 | 官方 DeepSeek Harness |
| 提交入口 | `/app/submission/SKILL.md` |
| Skill 实际挂载位置 | `/skills/weekly-skill` |
| 运行时输入 | `/input/case.json` 与 `/input/task.md` |
| 工作目录 | `/app/work`（可写、可丢弃） |
| 结果目录 | `/app/output` |
| 结果元数据 | `/app/output/result.json`，必须含 `case_id` 且满足该案例 `output_contract` 的全部字段 |
| 预算 | 64 次模型请求 / 900 秒 / 单次响应含推理 ≤ 16384 tokens |
| 判分 | 外部 Harbor 验证器（`harbor_external_verifier`） |

**关键含义**：Skill 在评分时看不到本仓库里的 `task.md`，只看到平台注入的
`/input/case.json`。因此每份 `SKILL.md` 都必须让 Agent 具备：
1. 先读 `/input/case.json` 与 `/input/task.md`，不要假设内容；
2. 按 `case_id` 与 `output_contract` 组织输出；
3. 在任何一步失败时，仍写出**诚实的部分结果**（标明限制），而不是崩掉或编造。

---

## 2. 技能包目录约定

```
<challenge-slug>/
├── SKILL.md              # 入口，必须含 name/description YAML frontmatter
├── SUBMISSION.md         # 三块：好任务 / 好作品 / 好效果
├── GITHUB_URL.txt        # 第一行 GitHub 链接；第二行可写相对路径
├── scripts/              # 实际运行依赖的脚本（可执行）
├── templates/            # 模板 / 词表 / 规则配置
├── examples/             # 最小调用示例（标明"示例"，不得冒充正式结果）
└── docs/                 # 使用说明、方法说明、限制、自查清单
```

**要提交到平台时**，取目录内全部文本文件打包；`GITHUB_URL.txt` 与
`SUBMISSION.md` 必须位于包根路径（即与 `SKILL.md` 同级）。

---

## 3. 文件类型铁律（违反即整份 0 分）

提交包**只收文本类文件**。允许的常见扩展名：

```
.md .txt .json .jsonl .yaml .yml .toml .csv .tsv .tex .py .sh
.js .ts .html .css .svg .xml .ini .cfg .LICENSE(无扩展名)
```

**禁止进入提交包**：`pdf`、`docx`、`pptx`、`xlsx`、`png`、`jpg`、`zip`、`npy`、`pkl` 等二进制。

> 这条只约束**提交包**。平台评分时 Skill 在 `/app/output` 生成的图像、PDF、PPTX
> 等产物不受限制——那些是运行时产物，不是提交内容。

因此：脚本里生成 PDF/PNG/PPTX 的代码没问题，但**产物路径一律写 `/app/output/`**，
绝不能写进本仓库提交目录。

---

## 4. 资源体积限制

- 文本文件数 ≤ 50 个
- 单文件 ≤ 500 KB
- 合计 ≤ 2 MB
- 不含符号链接

自查命令见 `docs/SELFCHECK.md`。

---

## 5. 凭据红线

`SUBMISSION.md` 及包内任何文件，**不得**出现账号、密码、token、API Key。
本仓库里 `C:\Users\Lenovo\Desktop\API.txt` 的凭据永不进入 `repo/`。
打包前的自动扫描见 `docs/SELFCHECK.md`。

---

## 6. SKILL.md 必备章节

每份 `SKILL.md` 必须按此骨架撰写，缺一节视为文档不完整（生态贡献分直接受损）：

```markdown
---
name: <kebab-case-name>
description: <一句话：做什么 + 什么时候该用，写成第三人称触发条件>
---

# <标题>

## 1. 用途与适用条件
   - 解决什么真实问题
   - 什么情况下应该调用本 Skill（触发条件）
   - 明确不处理的边界

## 2. 输入
   - /input/case.json 的结构与关键字段
   - 必须读取的字段，容错读取的字段

## 3. 输出
   - /app/output/ 下的文件清单
   - result.json 的字段与类型

## 4. 执行步骤
   - 编号步骤，每步给出判定规则
   - 每步的可核验证据落在哪里

## 5. 判定规则（把主观判断外置成规则表）
   - 规则要可执行、可追溯，不能只写"合理处理"

## 6. 异常处理
   - 缺文件 / 空表 / 字段缺失 / 单位不明 / 编码损坏 / 预算耗尽
   - 每种情况的降级路径与 status 取值

## 7. 自查清单
   - 提交前逐项打勾的检查表

## 8. 版本与依赖
   - 依赖清单、版本、来源
```

---

## 7. result.json 通用形状

各题 `output_contract` 字段不同，但以下骨架是共通的，缺项按"结果完整性"扣分：

```json
{
  "case_id": "<来自 case.json 的 case_id，原样回填>",
  "status": "ok | partial | failed",
  "summary": "<一句话结论>",
  "main_result": { },
  "evidence": [
    {"claim": "<结论>", "source": "<文件/章节/图号/行号>", "kind": "table|figure|section|citation"}
  ],
  "artifacts": [
    {"path": "/app/output/xxx", "kind": "table|figure|deck|report", "note": "<说明>"}
  ],
  "rules_applied": [
    {"rule": "<规则名>", "target": "<作用对象>", "effect": "<影响条目数或范围>"}
  ],
  "uncertainty": [
    {"about": "<不确定的对象>", "why": "<原因>", "handling": "<如何处置>"}
  ],
  "changes": [
    {"round": 1, "what": "<改了什么>", "why": "<为什么改>"}
  ]
}
```

- `status` 必须诚实：跑完整 → `ok`；只完成一部分 → `partial` 并在 `uncertainty`
  里写清缺什么；跑不动 → `failed` 并附错误信息。
- **不许编造**：没有实际运行的检查不能写进 `evidence`；没有算出的数字不能填。
- 客观题（数值/结构）必须留**金标准**或**复算日志**；主观题必须写参考依据与可接受范围。

---

## 8. SUBMISSION.md 三块

```markdown
## 好任务
这道题解决什么真实问题，为什么值得做；适用对象与场景、典型输入与期望产出、
明确不处理的情况。

## 好作品
Skill 怎么设计：SKILL.md 与各脚本/配置/资源的分工，主要步骤与判断规则，
如何调用并复用到新案例。

## 好效果
实际做过的验证（公开材料或自备样例）、结果如何、哪些情况仍会失败或受限。
只写做过的，不编造基准分数。
```

---

## 9. 自测要求（提交前必做）

每个 Skill 至少要能在本地被"模拟平台"跑通一次：

1. 造一个最小 `case.json`（放在仓库外的临时目录，例如 `_selftest/`，不要再提交）；
2. 用与平台相同的方式调用脚本：
   ```bash
   python3 scripts/<entry>.py --input /input/case.json --out /app/output
   ```
   本地等价于：
   ```powershell
   python scripts\<entry>.py --input _selftest\case.json --out _selftest\output
   ```
3. 确认 `_selftest/output/result.json` 的 `case_id` 与所有 contract 字段齐全；
4. 故意制造一次失败（删掉输入文件 / 空表 / 坏编码），确认脚本写出 `status: failed`
   而不是 traceback 退出。

`_selftest/` 不在提交范围内，但必须留在本地作为验证记录。
