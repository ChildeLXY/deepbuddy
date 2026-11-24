# DSH 架构设计选取与移植方案（DeepBuddy）

> 取证来源：本机真实安装包 `E:\DSH-home\profiles\desktop\node_modules\@deepseek-ai`（DSH 0.2.2-rc.2，MIT，未压缩 ESM，带完整 JSDoc），逐包读源码得出，不是推断。
> 对照对象：`D:\DeepBuddy\deepbuddy.py`（2,188 行）+ agent_loop / tool_registry / model_providers / cmd_guard。
> 结论：**取 6 个机制，弃 5 个**。取舍标准只有一条——能不能在当前 32k 上下文、7.7 tok/s、单进程 Python 的现实约束下立刻变成可信收益。

---

## 一、六项要搬的机制

| # | 机制 | DSH 出处 | DeepBuddy 现状 | 移植方式 | 验收 |
|---|---|---|---|---|---|
| 1 | 工具对平衡（tool-pairing balance） | `dsh-compaction/lib/types/tool-pairing.js` | `_trim()` 按**条数**切 | 改切点为「成对边界」 | 30 轮含 8 组调用的消息，切完 tool 消息数 == assistant tool_calls 数 |
| 2 | 工具结果剪枝（head/middle/tail） | `dsh-compaction-tool-result-pruner/lib/index.js` | 各工具各自截断，无统一预算 | 新增 `_prune_result()` 统一过闸 | 20,000 字符 → ≤8,192 且带 marker；8,000 → 原样；emoji 不乱码 |
| 3 | 沙箱三档 + 会话级覆盖 | `dsh-sandbox-policy/lib/index.js` | 只有命令语义闸（cmd_guard），无写入边界 | 加 `resolve_policy()` 三档 | 三档行为逐项可验，切换即时生效 |
| 4 | 有界输出保留器 | `dsh-output-retention/lib/index.js` | 截断后不告诉模型「丢了什么」 | `TextRetainer` 等价实现 + 精确 omitted 计数 | 每次截断都带 `Omitted N bytes.` 与恢复指引 |
| 5 | token 计量 | `dsh-token-meter`（13 个文件，含 `estimate`/`turn-usage`/`route-pricing`） | 完全没有计量 | 每次响应后记 usage，按 token 预算裁剪 | 预算 24k；任意时刻可回答「还剩多少」 |
| 6 | 重复调用提醒 | `dsh-repeat-tool-reminder/lib/index.js` | 只有 `MAX_STEPS=15` 兜底 | 同工具同参数连续 2 次即注入提醒 | 构造重复调用序列，第 3 次前必须出现提醒 |

### 1. 工具对平衡——这是当前最硬的一个坑

DSH 的做法是维护一个 `inProgressToolCalls` 计数：`assistant/message` 里每出现一个 `tool-call` 块 +N，每来一个 `tool/result` −1，**一旦为负直接抛错**（说明有条无主的工具结果，历史已经坏了）。只有计数回到 0 的位置才是合法切点（`toolPairingBalancedBefore/After`）。

DeepBuddy 的 `_trim()`（第 1635 行）是这样的：

```python
if len(messages) <= 22: return messages
head = messages[:2]; tail = messages[-18:]
return head + [{"role":"user","content":"（更早的中间步骤已省略，继续当前任务）"}] + tail
```

两个问题：**按条数而不是按配对**，`tail[-18:]` 的起点可能正好落在一组 `assistant(tool_calls)` 与 `tool` 结果之间；中间那条占位提示还会被塞进对话流里，模型下一轮看到的第一个 tool 消息直接没有对应的 call。云端接口对孤立 tool 消息通常直接 400，本地 llama.cpp 的 chat template 则是静默降级——两种都很隐蔽。

### 2. 剪枝参数可以直接照抄

`thresholdChars: 8192 / headChars: 4096 / tailChars: 1024`，marker 是 `[... tool result middle pruned ...]`，且实现时严格按 **Unicode code point** 切（`Array.from()`），不按 UTF-16 code unit——否则边界会劈开代理对。它还有一条自校验：替换后必须更短且不超预算，否则抛错。

对 DeepBuddy 更有价值的一点：这是**确定性、零模型**的，不需要再花一次推理去总结长输出。7.7 tok/s 的机器上，这一点比 DSH 原本的动机更重要。

### 3. 沙箱三档——DSH 最值得学的「策略与执行分离」

`dsh-sandbox-policy` 只有 11.6KB，但逻辑极干净：

- 三档 `read-only / workspace-write / danger-full-access`；
- 每次调用前 `resolve()` 返回 `{mode, workspaceRoot, additionalWritableRoots, sessionId}`，**执行方不带状态**，边界由策略服务现算；
- 会话级覆盖不存外部配置，而是往会话日志里 append 一条 `sandbox/mode` 事件，`effective = 投影值 ?? 部署默认值`——重启可回放，两个会话互相看不见；
- 当前策略**渲染进 system prompt 的 runtime 段**，让模型知道自己在什么约束下工作（"不要仅凭策略就拒绝，先正常调用，按拒绝指引升级"）。

DeepBuddy 现在只有 cmd_guard 的命令语义闸，`write_file` 写到哪里没有边界概念。补这一层的收益是明确的：把「拦截」和「需要确认」分开，越界走确认流而不是硬拒。

### 4/5/6 简说

- 输出保留器：DSH 把 `truncated` 严格定义为「因为预算丢了本来能拿到的内容」，权限失败、二进制跳过**不算 truncated**；还会打印精确的 `Omitted 3 items.` 并附上「怎么拿回来」。DeepBuddy 现在的截断是哑的，模型不知道自己少看了什么，就会反复重读同一个文件。
- token 计量：DSH 有 `estimate`、`turn-usage`、`surface-fold`、`route-pricing` 一整套。DeepBuddy 一点没有，`_trim` 只能数条数——这是「按条数裁剪」的根因。
- 重复提醒：同一工具同一参数连打，是本地小模型最常见的退化形态，`MAX_STEPS=15` 只是让整个任务死掉，提醒能让它自己换路。

---

## 二、明确不搬的五项

| 不搬 | 理由 |
|---|---|
| Cordis 容器本体 | Node/TS 运行时 + DI 树，DeepBuddy 是 Python 单进程，硬塞等于重写 runtime |
| 事件溯源 Session log + surface replace | 收益主要在审计与回放；DeepBuddy 是内存列表 + JSONL 快照，改成 append-only 事件流要动全部读写路径，风险大于收益 |
| `dsh-session-format-v0-to-v4` 迁移链 | DeepBuddy 只有一种会话格式，没有迁移需求 |
| `dsh-plugin-manager/market` 全套 | 先做 MCP client 就够，市场体系是纯增量 |
| 68 个 `dsh-client-ui-*` 前端包 | 面板级拆分，维护成本远超收益 |

---

## 三、实施顺序（每步先测后改）

| 步 | 内容 | 预估 | 风险 |
|---|---|---|---|
| P1-1 | `_trim` 改为工具对安全切分 | 30 min | 低，纯函数 |
| P1-2 | `_prune_result` 统一剪枝 | 30 min | 低，纯函数 |
| P1-3 | token 预算取代条数预算（24k，含 system prompt） | 1 h | 中，依赖 P1-1 |
| P2 | 沙箱三档 + `resolve_policy()` | 2 h | 中，要改 5 个工具的入参路径 |
| P3 | 有界输出 + omitted 提示 | 1 h | 低 |
| P4 | 重复调用提醒 | 40 min | 低 |

规则：每步先在 `test_*.py` 写断言跑绿，再改主文件；改前 `copy deepbuddy.py deepbuddy.py.bak-dshport-<日期>`；全部断言通过才提交。

---

## 四、落地记录（2026-11-24，P1 全部完成）

新增 `ctx_budget.py`（纯函数层），接入 `deepbuddy.py` 与 `agent_loop.py`。

| 机制 | 落点 | 状态 |
|---|---|---|
| 工具对安全裁剪 | `ctx_budget.trim_messages()` ← `deepbuddy._trim()`、`agent_loop.run()` | 完成 |
| 结果剪枝 8192/4096/1024 + 省略提示 | `ctx_budget.fit_tool_result()` ← run_task 工具结果回灌 | 完成 |
| token 计量 / 预算 | `ctx_budget.count_tokens()` / `ctx_budget()` / `_ctx_label()` | 完成 |
| 状态行显示上下文占用 | `「第 n/15 步：思考中…（上下文 62% · 15800/25559 tok）」` | 完成 |

**实测证据（不是估算）**

- 旧 `_trim`（按条数）：20 组工具调用的历史下保留 21 条，**产生 1 条孤立工具结果**；4 种历史规模下全部复现。
- 新实现：预算内保留 43 条（不再无谓丢弃）、0 孤立；超预算时保留 18 条 / 8 条、仍 0 孤立。
- token 估算校准：42,674 字符的对话真机 `prompt_tokens=31,606`，原系数低估 32%（原估算 23,912）。**这是必须修的一条**——按 25,559 的预算裁完仍可能撞 32k 窗口。校准后系数偏高 5.8%（保守方向）。
- 真机 E2E（llama-server 8080）：裁剪后 17 条消息，估算 25,127 / 实际 prompt 23,752，HTTP 200，39.4s，模型合法返回 `{"tool":"finish"}`，距 32k 窗口余约 9k。
- 剪枝：16,000 字符 → 4,096 头 + marker + 1,024 尾，共 5,167 字符并附省略数。

**测试**：新增 `test_ctx_budget.py` 97 条断言全绿（含一条「旧实现必红」的留证断言）；既有 7 个套件（agent_loop 17、cli_agents 27、cmd_guard 53、model_providers 16、orchestrator 14、json_repair 35、tool_registry 23）全绿。`test_security_gate` / `test_fault_injection` 因导入 `deepbuddy` 需要 pywebview，在本机 python 环境缺失——已用 `git stash` 验证改动前同样失败，非本次回归。

**回滚**：`deepbuddy.py.bak-ctxbudget-20261124`、`agent_loop.py.bak-ctxbudget-20261124`。

### P2–P4 追加（同日完成）

| 机制 | 落点 | 关键行为 |
|---|---|---|
| 执行边界三档 | 新增 `sandbox_policy.py`；`_sandbox_gate()` 接在工具执行前 | read-only 拒绝一切写入；workspace-write 区内放行、区外走用户确认；full-access 放行。策略渲染进 system prompt 的【执行边界】段 |
| 有界输出 | `ctx_budget.ItemRetainer` / `TextRetainer` / `describe_omitted` | `list_dir` 超 200 项给精确「省略 N 项 + 缩小范围」；`read_file` 超 8000 字符给「已省略 N 字符 / 共 M 字符」；>8MB 文件不整读 |
| 重复调用提醒 | `ctx_budget.RepeatTracker` | 同工具同参连续 2 次 → 第 3 次起在工具结果后追加「换做法或 finish」，`deepbuddy.run_task` 与 `agent_loop.Run()` 都已接入 |

- 沙箱档位通过 `config.json` 的 `sandbox_mode` 控制（`read-only` / `workspace-write` / `danger-full-access`），额外可写目录用 `sandbox_extra_roots`（只收绝对路径、按 Windows 大小写规则去重）；前端已有 `set_pref(key, value)`，无需改接口即可切换。
- 与 DSH 同口径：**进程类工具（shell/python）不受文件边界约束**，命令侧仍归 `cmd_guard` 的语义闸；这一点是 DSH 自己注释里写明的 Windows 取舍。
- 功能验证（用 webview 桩绕过 GUI，直接调真实模块）：10/10 通过——list_dir 250 项显示 200 + 省略 50 项；read_file 20,000 字符报「已省略 12,000 个字符，共 20,000 字符」；read-only 拦写、区内放行、区外确认被拒后拦下、读不受影响；`_trim` 62 条零孤立；状态行标签 `（上下文 22% · 5715/25559 tok）`。
- 新增套件：`test_sandbox_policy.py` 37 条、`test_bounded_hints.py` 32 条，全绿。

**回滚**：同上（两个 .bak）＋ `git revert`。

---

## 五、一句话取舍

DSH 真正值钱的不是它的 335 个包，是**它把「上下文预算」「执行边界」「输出预算」三件事都拆成了可独立验证的服务**。DeepBuddy 现在这三件事各有一半：有截断没预算、有命令闸没边界、有条数没有计量。补的正是这三处缺口，而不是把它的目录结构照搬过来。

---

## 六、P0-1 落地：工具参数层（2026-11-25）

审完工具层发现，前几轮修的全在「外围」（上下文/安全/裁剪），**参数层一行没有**：13 个工具各自 `args.get("path")`，模型换个参数名就静默走错或错怪文件。新增 `tool_args.py`（纯函数层）补这一处，并接进两条调度路径（`run_task` 的 else 分支、`agent_loop._dispatch`）。

| 能力 | 行为 |
|---|---|
| 别名归一 | `file_path` / `filepath` / `file` / `filename` / `dir` / `directory` / `folder` / `target` / `save_path` / `dest` / `src` → `path`；`cmd` / `shell` / `script` → `command`；`pid` / `process_id` / `proc` → `id`；`q` / `keyword` → `query`；`link` / `uri` → `url` |
| 类型强转 | `"8000"` → 8000；`8000.0` → 8000；`"true"/"false"` → bool；单节对象包成数组、字符串段落包成数组；`"   "` 路径判空 |
| 缺参/错参 | 一律返回 `【参数错误】… \n正确用法：{…}`，把「模型该写什么」直接告诉它；不再出现 `invalid literal for int()` 这种 Python 文本 |
| 未知参数 | 一个正名/别名都没命中时点名字段并列出可用参数——**把「静默列了工作区」这类最贵的失败变成一次教学** |
| 安全顺序 | 归一排在 `_tool_guard` 之前：`{"cmd":"format C:"}` 以前能绕过 cmd_guard（它只认 `command`），现在会被判 danger |

**三条实测回归（改动前 → 改动后）**

| 坏调用 | 改动前 | 改动后 |
|---|---|---|
| `read_file({"file_path": …})` | 「错误：文件不存在 → D:\DeepBuddy\workspace」 | 读到正文 |
| `list_dir({"dir": …})` | 不报错，列出工作区 | 列出目标目录，返回里带正确路径 |
| `read_file({"max_chars": "8000字"})` | ValueError →「工具执行异常：invalid literal for int()」 | 「【参数错误】read_file 的 max_chars 需要整数，收到 '8000字'（应传数字，如 8000）… 正确用法：…」 |

**测试**：新增 `test_tool_args.py` 99 条、`test_tool_dispatch.py` 19 条、`test_run_task_args.py` 17 条（stub 模型跑真实 `run_task`，不联网）。全量 15 个套件 exit=0，约 394 条断言，无回归。

**未做（下一轮）**：`read_file` 仍只有 `max_chars` 读头部、`list_dir` 仍无 `offset`、无 `edit_file`/`grep`——属 P0-3；原生 FC 与并行 `tool_calls` 属 P0-2。

**回滚**：`deepbuddy.py.bak-toolargs-20261125`、`agent_loop.py.bak-toolargs-20261125`（新增文件直接删）。

