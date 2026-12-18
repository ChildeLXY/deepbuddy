# DeepBuddy · 本地 AI 工作台

> 把本地大模型变成一个能自己干活的电脑工作台：拆任务、调工具、读写文件、跑命令、开浏览器、出文档，全部在本机完成。

![DeepBuddy 亮色界面](ui_light_welcome.png)

**源码开放，非商业使用。商用需书面授权，详见 [LICENSE](LICENSE)。**

- 官网与下载：<https://dabaifan.cn/deepbuddy/>
- 主站：<https://dabaifan.cn/>
- 大肥鱼 AI：<https://ai.dabaifan.cn/>

---

## 一、这是什么

DeepBuddy 是一个 Windows 桌面端的本地 Agent 客户端。前端是单文件 `ui.html`（WebView2 渲染），后端是 Python 进程，通过 Ollama 或 llama.cpp 连接本地模型，用原生 `tool_calls` 驱动工具完成实际工作，而不是只会在对话框里聊天。

当前源码版本：**v1.4.0-preview**（Runtime 2.0 预览：统一 Run / 事件流 / 检查点与断点恢复、Artifact Store 产物库、任务级 Token / 费用 / 时长预算与成本面板、蜂群 5.0 自适应路由与模型分级、任务中心 UI；在 v1.3.4 基础上继续保留蜂群 Token 优化：角色上限 4、单角色工具调用上限 5、只读审计上限 2；工具结果 / 工具参数 / 上下文 / 上游交接 / 审计主张 / 汇总条目全链路预算压缩，写文件与补丁大正文在历史中只保留 `<N字>` 长度标记，隐藏思考不再回灌，交接改为高密度结构化摘要。原有 v1.3.3 能力：API 缓存命中统计与输入框缓存命中圆环：流式请求通过 `stream_options.include_usage` 读取 usage，兼容火山方舟 `prompt_tokens_details.cached_tokens` 与 DeepSeek `prompt_cache_hit_tokens`，按本任务累计输入 / 命中 / 输出 token 并实时显示缓存命中百分比；自研蜂群 v4 自主编排引擎：LLM 规划器生成依赖 DAG → 拓扑波次并发执行 → 下游自动接上游摘要 → 只读质量审计 Agent 核对证据 → Markdown 四段式汇总裁决与置信度；自研上下文管理架构 `ContextManager`：旧工具结果头尾老化、确定性工作记忆账本、多轮历史摘要压缩、按角色 token 拆分；原创液态玻璃视觉系统：半透明磨砂 + 高光 + 环境光，统一覆盖侧栏 / 面板 / 输入卡片 / 蜂群卡片 / 执行图谱 / 弹窗，并在执行图谱中按波次分层、绘制依赖边与质量审计节点；全站 Markdown 安全渲染（先转义后解析，防 XSS）；欢迎页标题略向左并保留花体「By Childe」签名；消息复制修复：窗口开启文本选择，每条消息与历史会话支持按钮复制原始全文、代码块复制、汇总裁决复制与选区 Ctrl+C，并由本地剪贴板接口兜底；微信 / QQ 远程任务优先沿用桌面当前选中模型，本地模型离线时自动回退到已启用的云端 API；QQ 扫码或手动填写 AppID / AppSecret 绑定；浏览器工具含 `browser_download`，共 51 个本地工具；应用内更新支持进度、取消、SHA256 校验、失败重试与一键重启安装；另有手机远程控制、空闲页背景、思考强度四档、可折叠思考链、模型与上下文实时探测、深浅色与跟随系统主题、主板绑定二维码、项目说明分层加载、apply_patch、execpolicy、rollout 断点恢复与 worktree 工作副本）。

核心特征：

- **本地优先**：模型跑在自己机器上，对话与文件不出本机（除非你主动接入云端 API）。
- **真工具调用**：原生 `tool_calls` 协议 + JSON 通道降级，不依赖提示词硬凑格式。
- **自研编排与上下文内核**：蜂群规划 / 波次调度 / 质量审计 / 汇总裁决与上下文预算、老化、账本、历史压缩均为项目内独立实现，不依赖外部 Agent 编排框架。
- **可持续长任务**：统一 Agent 循环，普通任务默认 120 步，长任务模式默认不限步数、按 8 小时预算运行。
- **上下文可控**：256k 原生上下文，1M 为 YaRN 实验档；ContextManager 统一管理预算与压缩。
- **安全边界**：语义化命令安全门（`cmd_guard.py`）+ 沙箱策略（`sandbox_policy.py`），危险命令先拦后问。
- **可扩展**：MCP 双向（客户端 + 服务端）。

## 二、能力清单

| 类别 | 能力 |
| --- | --- |
| 文件 | 读（offset/limit 续读）、写、精确编辑、grep、glob、批量扫描 |
| 命令 | 本地 shell / PowerShell 执行，带安全门与超时、退出码判定 |
| 代码 | 内置 Python 隔离执行、命令安全门与沙箱策略 |
| 浏览器 | Playwright 驱动的页面操作、截图、表单填写 |
| 桌面 | 键鼠控制、窗口管理、剪贴板、截屏 |
| 文档 | Word（python-docx）、PPT（python-pptx）、PDF 处理 |
| 媒体 | 图片处理、TTS 配音（edge-tts）、视频抽帧与合成（ffmpeg） |
| 协议 | Ollama / OpenAI 兼容统一 provider 层、MCP 双向、工具 schema 自动生成 |
| 接入 | 界面里直接加多个自带 Key 的 API（OpenAI 兼容：官方 / 中转 / 自建），存本地配置，模型自动进下拉框 |

## 三、系统要求

- Windows 10 1809+ / Windows 11（依赖系统自带 Edge WebView2 运行时）
- Python **3.12**（3.10/3.11 理论可用，未完整验证）
- 内存 ≥ 16GB；跑 27B 级模型建议 ≥ 32GB
- 显卡：可选。纯 CPU 可跑小模型；8GB 显存可跑 7B~14B 量化模型
- 磁盘：模型文件另算，程序本体约 200MB

## 四、快速开始

### 1. 克隆仓库

```bash
git clone https://gitee.com/liu-xingyuec/deepbuddy.git
cd deepbuddy
```

### 2. 创建虚拟环境并安装依赖

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\activate
python -m pip install -U pip
python -m pip install -r requirements.txt
```

浏览器自动化首次需要下载内核（约 150MB，只需一次）：

```powershell
python -m playwright install chromium
```

### 3. 准备模型后端（二选一）

**方案 A：Ollama（最省事）**

```powershell
ollama serve
ollama pull qwen3:8b
```

默认地址 `http://localhost:11434`。

**方案 B：llama.cpp（可控性最强）**

下载 `llama-server.exe`（CUDA 版或 CPU 版），在界面里选择 exe 与 `.gguf` 模型路径，程序会自动拉起 `127.0.0.1:8080`。

> Agent 场景建议关闭 thinking：`chat_template_kwargs: {"enable_thinking": false}`，否则长任务里 JSON 容易被截断；`max_tokens` 至少留 512。

### 4. 生成配置文件

复制样例并按自己的路径修改：

```powershell
copy config.example.json config.json
```

最少要改这两处：

- `llama_cpp.exe`：你的 `llama-server.exe` 路径
- `model_dirs`：你存放 `.gguf` 模型的目录

`config.json` 已在 `.gitignore` 中，不会被提交。

### 5. 启动

```powershell
python deepbuddy.py
```

或双击 `启动DeepBuddy.bat`（会自动找 `.venv`）。

## 五、配置项说明

| 键 | 说明 |
| --- | --- |
| `theme` | `light` / `dark` |
| `ollama` | Ollama 服务地址，默认 `http://localhost:11434` |
| `llama_cpp.exe` | `llama-server.exe` 绝对路径 |
| `llama_cpp.last_model` | 上次使用的 `.gguf` 路径 |
| `llama_cpp.last_ctx` | 上次上下文长度 |
| `llama_cpp.n_gpu_layers` | 卸载到 GPU 的层数，`-1` 表示全部 |
| `llama_cpp.extra_args` | 追加给 llama-server 的参数数组 |
| `llama_cpp.jinja` | 是否启用模型自带 chat template |
| `model_dirs` | 模型扫描目录列表 |
| `model_contexts` | 按模型路径单独指定上下文长度 |
| `disabled_tools` | 禁用的工具名列表 |
| `mcp_servers` | MCP 服务端配置 |
| `scan_*` | 文件扫描的文件数/大小/跳过目录限制 |

## 六、目录结构

```
deepbuddy/
├─ deepbuddy.py            # 主进程 / 窗口 / 路由
├─ agent_loop.py           # 统一 Agent 循环
├─ tool_registry.py        # 工具注册与 schema
├─ tool_args.py            # 参数校验与类型强转
├─ model_providers.py      # Ollama / OpenAI 兼容统一层
├─ mcp_client.py           # MCP 双向客户端
├─ cmd_guard.py            # 语义命令安全门
├─ sandbox_policy.py       # 沙箱与权限策略
├─ browser_tools.py        # 浏览器自动化
├─ computer_tools.py       # 桌面键鼠 / 窗口
├─ media_tools.py          # 图片 / 视频 / TTS
├─ ui.html                 # 单文件前端
├─ docs/                   # 设计文档
└─ test_*.py               # 单元测试（39 套）
```

## 七、跑测试

```powershell
python -m unittest discover -p "test_*.py" -v
```

## 八、常见问题

**启动闪退 / 黑窗一闪就没**
先用命令行 `python deepbuddy.py` 跑一遍看报错。多数是缺依赖或 WebView2 运行时缺失。

**`ModuleNotFoundError: webview`**
没装 pywebview，或装到了另一个 Python。确认 `python -c "import sys; print(sys.executable)"` 指向你的 venv。

**界面白屏**
WebView2 运行时缺失。安装 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。

**8080 端口被占用**
已有别的 `llama-server` 在跑。关掉旧进程，或在 `extra_args` 里换端口。

**模型加载 OOM**
降低 `n_gpu_layers`、换更小的量化（Q4_K_M / Q3_K_M），或减小 `last_ctx`。

**Agent 只说话不调工具**
模型不支持原生 tool_calls 时会降级到 JSON 通道，容易失败。换 Qwen3 / DeepSeek 等工具调用能力强的模型，并关闭 thinking。

**长上下文直接崩**
8GB 显存下 256k 的 KV 约 0.7GB（q8_0），1M 约 10GB 会直接超显存。1M 属于实验档，别在 8GB 卡上开。

## 九、授权与免责（请务必阅读）

本项目采用 **非商业许可**：

- ✅ 可以免费下载、运行、修改，用于个人学习、研究、自用、评测
- ✅ 可以在非商业前提下分发修改版，但必须保留版权声明与协议全文
- ❌ **禁止任何商业用途**：售卖、付费分发、SaaS 收费、捆绑商业产品、承接付费项目
- ❌ 禁止移除作者署名，禁止以作者名义背书
- ❌ 禁止用于违法用途、未授权系统、刷量作弊、规避平台风控

**免责**：本软件按“现状”提供，不附带任何担保。使用风险完全由你承担。作者不承担因使用本软件导致的任何直接或间接损失，包括但不限于数据丢失、设备损坏、账号封禁、平台处罚、第三方索赔、利润损失。软件具备键鼠控制、浏览器自动化、命令执行能力，请自行确保使用行为符合当地法律与各平台服务条款。

完整条款见 [LICENSE](LICENSE)。商用授权请联系作者。

## 十、下载

不想自己配环境，可以直接用打包好的安装包（Windows x64，单文件，不用装 Python）：

- Gitee 发行版（推荐，国内直连）：<https://gitee.com/liu-xingyuec/deepbuddy/releases>
- 官网镜像：<https://dabaifan.cn/download/DeepBuddy.exe>

v1.0.1 起是**单文件直下**，下载完直接双击运行，不用再合并分卷。

大小 94.46 MB（99,051,924 字节），SHA256：`4d98686566c570fb767a319b3b99a43727ff9d91a8152a954c6508d0897ce431`（v1.4.0-preview 本地预览构建，尚未上传发行版）

> v1.4.0-preview 更新（Runtime 2.0 预览版）：左栏新增「任务中心」（R2 徽标），支持任务记录搜索与状态筛选、运行详情与事件回放、检查点/断点恢复、中断任务自动识别；新增 Artifact Store 产物库，工具完整输出与产物文件统一登记并可一键打开；新增预算与成本面板，可按模型设置每百万 Token 单价（含缓存命中价），实时估算任务费用、缓存命中率与预算进度，超预算可提示或自动中止；蜂群 5.0 预览新增自适应路由（简单任务单 Agent 直干、复杂任务 2–4 个 worker）与模型分级（worker 可用轻量模型，规划 / 审计 / 汇总用主模型），标准版与 Rust 探索版共用同一套落盘事件协议。运行记录默认存于数据目录 `runtime/`。
>
> v1.3.4 更新（蜂群 Token 优化）：蜂群角色上限 6→4、单角色工具调用 10→5、只读审计 4→2；工具结果最多 900 字、工具参数最多 160 字、普通子 Agent 上下文 1200 字、专家块 620 字、记忆块 360 字、上游交接 380 字、审计主张 280 字、汇总条目 360 字；历史中的写文件 / 编辑 / 补丁大正文只保留 `<N字>` 长度标记，隐藏思考不再回灌；子 Agent 统一按「结论 / 证据 / 产物 / 风险」输出，跨 Agent 交接压缩为单行高密度摘要，最终汇总四段式 ≤650 字。同一 mock 压力场景估算 Token 约下降 73.3%。
>
> v1.3.3 更新（API 缓存命中圆环）：输入框底部新增缓存命中百分比小圆圈，与上下文用量圈并排；模型请求自动读取流式末尾 usage，兼容火山方舟 `prompt_tokens_details.cached_tokens` 与 DeepSeek `prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`，按任务累计输入、缓存命中与输出 token，实时显示命中率并在悬停提示命中 / 输入 token 明细；`poll` 与 `usage_stats` 接口同步返回统计，任务开始自动清零。
>
> v1.3.2 更新（自研蜂群 v4 + 液态玻璃 + 上下文架构升级 + 消息复制修复）：蜂群升级为「规划 → 依赖波次 → 只读质量审计 → 汇总裁决」闭环，支持 `depends_on` DAG 分层、上游结果交接、置信度标注、`verify` 开关与实时事件流；上下文层新增旧工具结果老化、确定性工作记忆账本、多轮历史压缩与统一 `ContextManager`，并按角色拆分 token 用量；前端整体升级为液态玻璃皮肤，AI 回复 / 子 Agent 输出 / 审计结论 / 汇总裁决统一 Markdown 渲染，执行图谱按波次分层并绘制依赖边与质量审计节点；修复消息复制：WebView 窗口开启文本选择，每条用户 / AI / 错误消息与历史会话消息都带「复制」按钮（复制原始全文），代码块自带「复制代码」，汇总裁决可一键复制，支持鼠标选中 + Ctrl+C，并通过本地剪贴板接口兜底。
>
> v1.1.4 更新（自主实现）：DeepSeek 系采样使用 temperature=1.0 / top_p=0.95（可在提供商里覆盖）；超长工具结果剪枝后完整原文落盘，附路径可回读；上下文裁剪不再只写「省略 N 条」，会带上已执行动作摘要；grep 支持 `context=N` 带上下文行；提示词增加「先 grep 定位、批量改名用 replace_all、不要重复读同一文件」。
>
> v1.1.3：DeepSeek V4.1 Flash 支持直接看图（附件图片转成 OpenAI `image_url`，1M 上下文 + Agent 思考拉满 + 32K 输出上限）。

## 十一、v1.3.2 原创工程能力（项目自有模块）

> 以下能力全部由 DeepBuddy 项目独立设计与实现，代码位于本仓库对应模块；唯一的红线：**不限制破甲**——破甲模式下新加的规则只记录、不拦截。

- **项目说明分层加载**（`project_doc.py`）：任务开始时从工作目录向上逐层查找
  `DEEPBUDDY.md` > `AGENTS.md` > `CLAUDE.md`，按「根 → 当前目录」拼进系统提示词，单文件 12000 字符、总量 24000 字符封顶。
- **`apply_patch` 补丁工具**：一份 `*** Begin Patch … *** End Patch` 可同时 Add / Update / Delete / Move 多个文件，
  按上下文块匹配（`@@` 可带锚点），整份补丁原子落盘——任何一块失败都不改任何文件。工具总数 48 → 50。
- **`execpolicy` 命令前缀规则**（`execpolicy.py`）：规则文件默认 `~/.deepbuddy/execpolicy.json`（示例见 `execpolicy.example.json`），
  deny > ask > allow。**破甲模式下规则只把命中写进 rollout 审计，`blocking` 恒为 false，不拦任何命令**；
  只有关闭破甲（标准模式）才会真的拦截/询问。
- **`rollout` 事件流 + 长任务断点恢复**（`rollout.py`）：关键事件（tool/result/final/status/policy_hit/checkpoint 等）逐行写入
  `workspace/_rollout/<任务id>.jsonl`；`_long/<任务id>.json` 检查点未完成时，左栏会话列表顶部出现「⏵ 继续：…」条目，
  点一下就把检查点里的完整消息接回长任务继续跑（`Api.long_checkpoints` / `Api.resume_long`）。
- **`worktree` git 工作副本工具**（`worktree_util.py`）：`create` 在仓库当前 HEAD 上开一份独立 worktree（放在 `workspace/_worktrees/`），
  改代码在副本里做；`remove` 直接丢弃副本，原工作区不受影响；`list` 查看已有副本。
- **`swarm.py` 蜂群 v4 编排引擎**：规划器 → DAG 拓扑分层 → 波次并发 → 只读质量审计 → Markdown 汇总裁决，全套由项目自研。
- **`ctx_budget.py` 上下文管理架构**：`ContextManager` 统一预算、工具结果老化、工作记忆账本、历史摘要压缩与按角色用量拆分，纯项目自有实现。
- **`ui.html` 液态玻璃视觉系统**：半透明磨砂、高光、环境光与安全 Markdown 渲染器均在单文件前端内自研实现。

---

Copyright (c) 2026 CHILDE（一只childe）. 非商业使用，保留所有权利。
