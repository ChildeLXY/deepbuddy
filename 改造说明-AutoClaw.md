# DeepBuddy × AutoClaw 改造说明（2026-11-13）

参照 [AutoClaw](https://github.com/tsingliuwin/autoclaw)（面向无人值守场景的高稳定性
Agent 框架）的五个核心机制，对 DeepBuddy 做了一轮改造。改造后 DeepBuddy
更接近「没人盯着也敢让它跑」的定位。

## 1. 上下文注入（Context Aware）
每条任务的 system 提示词会拼上 `_system_context()` 生成的真实环境信息：
当前日期时间（含星期）、Windows 版本、Python 版本、工作目录。
模型没有时钟，不注入的话「今天」「下周一」全靠猜；平台信息也避免它
想当然地生成 Linux 命令。

## 2. 危险命令确认门（destructive-command gate）
以前：命中危险正则 → 程序静默拦截，模型被告知「让用户自己手动执行」。
现在：`run_task` 检测到危险命令时挂起，向界面发 `confirm` 事件，
用户在右栏确认条上点「允许执行 / 拒绝」，后端 `Api.confirm(tid, allow)` 回传。
- 等待 120 秒（`CONFIRM_TIMEOUT`）无人回应 → 视为拒绝；
- 用户拒绝后，模型收到的提示是「换安全的做法」，不是死路；
- 「停止」按钮也会同时放行挂起的确认等待，不会卡线程。

## 3. 凭证文件保护（credential-file guard）
`.env`、`*.pem`、`*.key`、`id_rsa`、`*credential*`、`*password*`、`*token*` 等
命名的文件（及 `.ssh` 目录）禁止 `read_file` / `write_file` / `append_file`。
理由：密钥一旦进入模型上下文，就可能被发给云端或写进日志；
而且 AI 覆写 .env 也常把配置弄坏。规则无例外，模型会直接用 finish 说明。

## 4. 后台进程工具（Background Processes）
dev 服务器、文件监听这类长驻命令以前只能用 `run_shell` 硬等 120 秒超时。
新增三个工具：
- `start_process {"command":...}` — 后台启动，输出落盘到 `workspace/_bg/<id>.log`，立即返回进程 id
- `poll_process {"id":...}` — 查看新输出与是否存活（增量返回）
- `stop_process {"id":...}` — 结束进程
程序退出时 `finally` 会 terminate 所有自己拉起的后台进程，不留孤儿。

## 5. 任务总超时（wall-clock timeout）
单任务最多跑 20 分钟（`TASK_TIMEOUT`），超时自动暂停并提示可以发「继续」接着做。
防止无人值守时模型陷入死循环空转。

## 验证
- 单元级：`D:/大肥鱼AI/tools/test_deepbuddy_autoclaw.py` → 19 项断言全过
  （凭证拦截 6、上下文注入 4、后台进程 6、确认门 3）
- exe 内嵌内容校验：`confirmBar`、`_ask_confirm`、`tool_start_process`、
  `_is_credential_path`、`_system_context`、`confirm_event` 常量全部在包内
- JS 语法：node --check 通过

## 备份
`D:/DeepBuddy/_backup_autoclaw_20261113/`（deepbuddy.py / ui.html / DeepBuddy.spec）

---

## 六、三家模型特化适配（2026-11-13 追加）

用户的部署矩阵：**DeepSeek 和 Qwen 跑本地 Ollama，GLM 走云端 API（大肥鱼AI 代理 11435）**。
按这个矩阵做了三层适配：

### 1. 按家族自适应参数（`_family_params`）

| 家族 | 位置 | num_predict | think 开关 | 原因 |
|---|---|---|---|---|
| deepseek（r1:8b/14b） | 本地 Ollama | **6000** | 不传（None） | 推理模型：思维链和正文共用输出预算，预算小 JSON 被截断；Ollama 0.40.x 的 think=false 对 r1 不生效 |
| qwen（2.5vl/3/3.6/3-vl） | 本地 Ollama | 3000 | 关（False） | qwen3 支持 think 开关，agent 循环关思考保速度 |
| glm（云端免费系） | 代理 11435 | 3000 | 关 | 代理层已做 max_tokens 下限 |

### 2. JSON 结构化输出（agent 稳定性最大杠杆）

agent 循环每步都要模型吐严格 JSON。以前靠纯提示词约束，现在：
- Ollama（本地 DeepSeek/Qwen）→ `format: "json"`，**grammar 级约束**，输出必然合法 JSON
- 云端 → 代理把 Ollama 的 `format:json` 翻译成 OpenAI `response_format: {"type":"json_object"}`，GLM/DeepSeek/Qwen 的云端端点都支持
- 首次尝试带 json_mode；解析失败的重试轮自动去掉（个别模型被约束后行为怪异）

### 3. `<think>` 标签统一剥离（`_split_think`）

DeepSeek-R1 走 thinking 字段没问题；**Qwen3 系（尤其蒸馏版）会把 `<think>…</think>` 直接混进正文**，
不剥的话解析器会拿思维链里的 `{` 当 JSON 开头白耗重试。现在三个后端（Ollama/llama.cpp/云端）
统一过 `_split_think`：成对标签剥离、未闭合截断兜底剥离。

### 4. 瞬时错误自动重试

模型调用失败（超时/连接重置/偶发限流）退避 3 秒重试一次再报错，
别让任务死在网络抖动上（AutoClaw 的 API retries）。

### 5. 代理侧配套（大肥鱼AI cloud_proxy.py）

- `format:json` → `response_format` 映射；`deepseek-reasoner` / o1 / o3 自动豁免
  （这些模型不支持 response_format，传了 400）
- 推理型模型的 temperature 豁免保持不变

### 验证（tools/test_deepbuddy_vendors.py 19 项 + tools/test_vendor_live.py）

- 单元级 19/19：家族识别 6、特化参数 5、think 剥离 3、JSON 解析 1、代理映射 4
- **DeepSeek-R1:8b 本地实测**：23.1s，思维链 657 字，JSON 从思维链兜底提取成功 ✅
- **GLM-4-flash 云端实测**：2.1s，`response_format` 生效，直接吐合法 JSON ✅
- Qwen2.5vl 本地 json 实测受环境限制（游戏独占 GPU 时模型加载超 300 秒），
  但它与 DeepSeek-R1 走**完全相同的 Ollama `format:json` 代码路径**，机制已被前者验证

---

## 七、WorkBuddy × AutoClaw 融合改造（2026-11-13 追加）

第二轮改造：前端与操作逻辑向 WorkBuddy 的交互形态靠拢，
与已有的 AutoClaw 无人值守机制（确认门 / 超时 / 后台进程 / 重试 / JSON 约束）融合。

### 1. 三种工作模式（Agent / Plan / Ask）

输入框上方的模式条，偏好存 localStorage：
- **⚡ 直接干活（Agent，默认）**：边想边做，危险命令仍会弹确认门。
- **📋 先审后做（Plan）**：模型动手前必须先用 `propose_plan` 交计划
  （概述 + 步骤），聊天区出现审批卡，点「批准执行」才开工；
  否决/超时（CONFIRM_TIMEOUT）后模型会调整重提，不擅自执行。
- **🔍 只问不碰（Ask）**：只读白名单（list_dir / read_file / web_search /
  fetch_url / poll_process / finish），写类与执行类工具在后端强制拦截。

### 2. 任务清单卡（task list）

新增协议工具 `plan`（建清单，3~8 步）和 `check`（更新某步 doing/done）。
聊天区渲染成清单卡，状态实时刷新（待做 / 进行中脉冲 / 完成打勾）；
系统提示词要求复杂任务先列清单、逐步打勾。事件里带快照，历史不被原地污染。

### 3. 产物卡片（present_files 本地版）

`write_file` / `append_file` / `write_docx` 成功落盘后，后端发 `artifact`
事件，聊天区底部累积产物卡片，点「打开」直接用系统默认程序打开文件。

### 4. 最近会话（会话持久化）

每个任务即一条会话，落盘 `workspace/_sessions/<id>.json`
（任务开始时存一次、结束时再存，崩溃前也有记录）。
左栏「最近会话」列出最近 30 条（标题 + 模式标签），点击只读回放，
悬停 × 删除。Api 新增 `sessions` / `load_session` / `delete_session`
（id 校验防路径穿越）。

### 5. 保留的 AutoClaw 机制（无回归）

危险命令确认门（现在与计划审批共用同一条挂起/回传管道 `_wait_confirm`）、
凭证文件保护、20 分钟任务超时、后台进程三件套、模型瞬时错误重试、
`<think>` 剥离与 JSON 约束、环境上下文注入——全部原样保留。

### 验证

- `py_compile` 通过；`ui.html` 内联 JS 两段 `node --check` 通过
- 无头自测 20 项全过：任务结构、计划协议、事件快照隔离、审批等待
  （返回/超时/取消）、会话落盘与回读、坏 id 拒绝、危险命令门、
  凭证保护、模式提示词、只读白名单、上下文注入
- exe 已重新打包（PyInstaller 6.22.3 / venv312）

### 备份

`D:/DeepBuddy/_backup_workbuddy_20261113/`（deepbuddy.py / ui.html / DeepBuddy.spec）
更早版本（AutoClaw 改造前）在 `D:/DeepBuddy/_backup_autoclaw_20261113/`

---

# （续）WorkBuddy 式专家模式 + 交互融合（2026-11-14）

## 8. 专家中心（Expert Mode，对应 WorkBuddy 的「专家」）

在上一轮「WorkBuddy 交互形态 + AutoClaw 可靠性」融合的基础上，继续把 **WorkBuddy 的
专家中心**搬了进来：左侧边栏新增「专家中心」入口，选一个专家身份后，模型会以该专家的
专业人格思考、动手，并可与「直接干活 / 先审后做 / 只问不碰」三种模式正交叠加。

### 专家目录（`deepbuddy.py` 的 `EXPERTS`）
共 19 个身份，按分类组织：
- 通用：通用助手（默认，不注入额外人格）
- 研发：软件工程师、全栈工程师、前端工程师、后端工程师、运维/DevOps、安全工程师
- 数据：数据分析师、数据科学家、AI 工程师
- 产品：产品经理、UI/UX 设计师
- 内容：技术文档工程师、翻译专家、营销文案
- 学术：学术研究助手
- 专业：法律助手、财务/会计助手、办公助理

每个专家是一段「人格 + 专业提示词」，选中后追加进 system 提示词（位于基础规则之后、
模式约束之前）。例如「软件工程师」强调先看清现有代码与依赖、写出的代码必须能跑
（用 run_python / run_shell 验证）、库缺失先装或换标准库。

### 后端改动
- `EXPERTS` 目录 + `Api.experts()`（返回 id/name/icon/cat/desc 供前端渲染）
- `run_task(tid, …, mode, expert)`：校验 expert 合法性，注入人格提示词
- `Api.start(…, expert)`、`_save_session` / `sessions` / `load_session` 全程携带 expert 字段
- 非法 expert 自动回落 `general`

### 前端改动（`ui.html`）
- 左栏「专家中心」按钮 → 右侧抽屉（按分类网格展示，带搜索框）
- 选中的专家以 composer 内的彩色 chip 显示，点 × 换回通用助手；选择记忆到 localStorage
- 任务提交时把 expert 连同 mode 一起传给后端
- 左栏「最近会话」的标签改为显示专家名，历史回放标题带「专家 · 模式」前缀

### 验证
- `py_compile` 通过；`ui.html` 内联 JS 两段 `node --check` 通过
- 无头自测（mock 模型）：专家提示词注入、general 不注入、非法 expert 回落、
  会话持久化 expert、plan 模式与专家人格叠加，全部通过
- exe 已重新打包并解包校验内嵌 ui.html / deepbuddy 标记到位

### 备份
本轮改造前版本：`D:/DeepBuddy/_backup_workbuddy_20261113/`（上轮已存）
重打包时旧 exe 挪到 `D:/DeepBuddy/dist/DeepBuddy_prev.exe`（沙箱禁止删 dist 下 exe，
故用重命名而非删除）

---

## 9. 「停止」按钮失效修复（2026-11-15）

### 现象
点「停止」后没有反应，本地思考型模型（r1）要跑完好几分钟才停，期间无法发新任务。

### 根因
`chat()` 用 `stream=False` 一次性阻塞读取，超时 300 秒；任务线程卡在 `urllib` 里，
`cancel` 标志要等下一轮循环才被检查，所以点停止时根本没有检查点。前端 `tick()`
收到 cancel 事件又只改了状态文字、没有清 `taskId` / 停 polling。

### 修复
- 三个后端（Ollama / llama-server / 云端代理）统一改为**流式请求**：新增 `_stream_chat()`
  逐段读取，每段之间检查 `threading.Event`；取消时关闭连接（服务端随即停止生成），
  抛 `TaskCancelled`。旧后端若不支持流式则自动回退非流式。
- `chat()` / `run_task()` 全程透传 `cancel`；重试的 `time.sleep(3)` 改为可中断的
  `cancel.wait(3)`；`TaskCancelled` 统一当「停止」处理，不报错。
- `Api.cancel()` 立即 emit 一条 `cancel` 事件，前端下一轮 poll（250ms）就能复位，
  不必等模型返回；任务线程结束时再发一条，前端幂等处理。
- 前端：`tick()` 收到 cancel 立即 `stopNow()` 清 polling + 复位 `taskId`（可马上发新任务）；
  `stopTask()` 防连点并在 1.2 秒后兜底强制复位，poll 出错也不会卡死界面。
- 与 Agent/Plan/Ask 三模式、专家身份、危险命令确认门完全兼容（挂起等待本就可被 cancel 放行）。

### 验证
- `py_compile` + 内联 JS `node --check` 通过
- 无头自测：慢速假 Ollama 服务 —— 流式完整收取 0.73s；中途取消 0.32s 即抛
  `TaskCancelled`；`Api.cancel()` 即时回传 cancel 事件
- exe 重打包，解包 code object 校验 `TaskCancelled` / `_stream_chat` / `cancel.wait` 等标记到位
- 备份：`_backup_stopfix_20261115/`；旧 exe 挪到 `dist/DeepBuddy_prev2.exe`

---

## 10. 「打开此电脑」弹出 cmd 黑框修复（2026-11-16）

### 现象
用户说「帮我打开此电脑 / 文件资源管理器」，DeepBuddy 却弹出一个 cmd.exe 黑框，
还报告「已成功后台启动」。

### 根因
后台日志显示模型生成的命令是光秃秃一个 `start`（`[命令] start`）。
系统提示词原写「打开图形界面程序必须用 start」，模型误解为只写 `start` 即可，
丢了程序名；而 cmd 里单独执行 `start` 的语义正是「再开一个 cmd 窗口」，
于是弹出黑框。模型还错用了 start_process（后台进程）而非 run_shell。

### 修复
- 重写 SYSTEM_PROMPT 的图形程序说明：明确给出正确命令——
  「此电脑」用 `explorer shell:MyComputerFolder`、文件夹用 `explorer D:/路径`、
  程序用 `start notepad`（start 后必须跟程序名）、网址用 `start https://...`；
  并强调 start_process 只用于无窗口的长驻服务。
- 工具层兜底：新增 `_bare_start()` 检测裸 `start` / `start ""`，
  `tool_run_shell` / `tool_start_process` 命中时不再执行，直接返回正确用法，
  从根上杜绝黑框（即使模型仍生成错命令也不会弹窗）。

### 验证
- `py_compile` 通过；检测逻辑单测：start / start "" / start & 均命中，
  start notepad / explorer ... / python server.py 均放行
- 工具层拦截返回正确用法 -> OK
- exe 重打包，解包 code object 校验 `_bare_start` / `_GUI_HINT` / 关键文案到位
- 备份：`_backup_opengui_20261116/`；旧 exe 挪到 `dist/DeepBuddy_prev3.exe`
