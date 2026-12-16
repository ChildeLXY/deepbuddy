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

当前源码版本：**v1.2.0**（v1.2.0 将工作模式按钮与专家中心的小图标改为 Codex 风格单色线性 SVG，去除 emoji 图标；新增 WorkBuddy 风格空闲页背景：未开始任务时可在「更换背景」中选择极光冰湖 / 晨雾远山 / 樱色云海 / 星夜海面预设或上传自定义图片，支持模糊与透明度调节，仅空闲页显示，纯本地保存；左下角固定显示版本号，启动后自动检查 Gitee 发行版更新；检测到新版本会弹出更新速览卡片，列出更新与优化点，可选择「立即更新 / 暂不更新 / 停止更新」；更新速览卡片带极光流体、光斑漂移、扫光与星点动效；点击左下角版本号可随时查看当前最新版本的更新内容，并同时检测是否有新版本；对话区内置 DSH 风格思考链，折叠展示「共用时 + 思考过程 + 工具调用步骤」；右侧面板为「蜂群」视图，展示并行参谋、各自结论与汇总裁决；模型菜单与上下文圈会实时检测云端 API `/models`、Ollama `/api/show`、llama.cpp `/props` 的上下文上限并给出可调档位；输入框「思考强度」采用 Codex 风格浮层（大标题 + 粗胶囊轨道 + 刻度点 + ∞ 拉满按钮，拉满或点 ∞ 进入紫色星轨思考强度：白点流动、紫色渐变由左深到右浅缓慢流动），直连云端 API 传 `reasoning_effort`，本地模型转为思考开关。v1.16 新增项目说明分层加载、`apply_patch`、`execpolicy`、rollout 断点恢复与 worktree 工作副本，详见第十一节）。

核心特征：

- **本地优先**：模型跑在自己机器上，对话与文件不出本机（除非你主动接入云端 API）。
- **真工具调用**：原生 `tool_calls` 协议 + JSON 通道降级，不依赖提示词硬凑格式。
- **可持续长任务**：统一 Agent 循环，普通任务默认 120 步，长任务模式默认不限步数、按 8 小时预算运行。
- **上下文可控**：256k 原生上下文，1M 为 YaRN 实验档；带上下文预算与工具结果剪枝。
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

- Gitee 发行版（推荐，国内直连）：<https://gitee.com/liu-xingyuec/deepbuddy/releases/tag/v1.1.5>
- 官网镜像：<https://dabaifan.cn/download/DeepBuddy.exe>

v1.0.1 起是**单文件直下**，下载完直接双击运行，不用再合并分卷。

大小 83.75 MB（87,816,104 字节），SHA256：`206e88ff89e8621d32b66e635504117c3eb5413193abe0eee55b16026033af7d`

> v1.1.5 更新（长任务 / 无人值守模式，可选）：输入框上方新增第四个模式按钮「🌙 长任务」。默认 8 小时预算（`long_task_hours` 可调 0.5–24），默认不限步数（`long_task_max_steps`），循环监控阈值放宽到同动作 10/20/40、同结果 8/20、同错误 6/12；每 10 步或 60 秒把完整消息与预算原子写入 `workspace/_long/<任务id>.json`，每 10 步汇报一次进度。普通三模式行为不变，仍是 20 分钟 / 120 步。
>
> v1.1.4 更新（Harness 对齐 DSH）：DeepSeek 系采样改成 DSH 官方基准口径 temperature=1.0 / top_p=0.95（可在提供商里覆盖）；超长工具结果剪枝后完整原文落盘，附路径可回读；上下文裁剪不再只写「省略 N 条」，会带上已执行动作摘要；grep 支持 `context=N` 带上下文行；提示词增加「先 grep 定位、批量改名用 replace_all、不要重复读同一文件」。
>
> v1.1.3：DeepSeek V4.1 Flash 支持直接看图（附件图片转成 OpenAI `image_url`，1M 上下文 + Agent 思考拉满 + 32K 输出上限）。

## 十一、v1.16 改造（借鉴 Codex CLI / Claude Code 公开部分）

> 只用了 `openai/codex`（Apache-2.0）与 Claude Code 公开文档描述的行为，未引入任何泄漏源码。
> 全部改动遵守一条红线：**不限制破甲**——破甲模式下新加的规则只记录、不拦截。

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

---

Copyright (c) 2026 CHILDE（一只childe）. 非商业使用，保留所有权利。
