# Rust 加速引擎（rust-kernel）v0.8.0

DeepBuddy V1.5.0 官方组件：Rust 高性能内核，作为可选的高性能运行底座，逐步替换 Python 核心热点环节。内核在进程内通过 WebView2 渲染原版前端界面，本机 127.0.0.1 HTTP RPC 驱动 Agent 循环、上下文管理、蜂群调度与产物落盘。

## 用途

- 提供 Rust 实现的 Agent 内核（单 Agent 与蜂群），与 Python 底座并行存在，**可选启用**，不强制替换标准版。
- 兼容模式下任务、模型接入、远程控制、机器人、蜂群与语音走 `bridge/standard140` 内的 V1.4.0 标准版 Python worker 快照；`--native` 原生模式直接跑 Rust 核心。

## 运行方式与权限

- 入口：`deepbuddy_kernel.exe`（根目录）。
- 运行形态：默认以**独立窗口**运行——由底座通过 `process.spawn` 启动，或双击直接启动；启动后弹出原生 GUI 窗口，不会随主进程关闭而在后台静默驻留。
- 申请权限：`process.spawn`（拉起独立进程/窗口）。组件自身不请求联网、录音、文件读写等额外权限；具体文件访问范围受内核工作区沙箱约束。

## 随包资源清单

| 目录 | 内容 | 说明 |
|---|---|---|
| `web/` | `index.html`、`db_bridge.js`、头像、4 张动态背景、`icon.ico` | 前端静态资源，内核 HTTP 服务直接引用，必须与 exe 同目录 |
| `bridge/` | `standard140/` 下的 V1.4.0 标准版 Python worker 快照（`worker.py` 等 28 个文件） | 兼容模式由内核 spawn Python worker 提供 Agent 能力；原生模式不调用 |
| `assets/` | 图标与背景图（`icon.ico` 回退及视觉资产） | 窗口图标在 `web/icon.ico` 缺失时回退到 `assets/icon.ico` |

## 模型与 API 密钥（不随包携带）

- 本组件**不打包**任何用户个人配置或 API 密钥：源码目录中的 `config.json` 含个人 Key，已被排除在组件包之外。
- 首次运行若缺少 `config.json`，内核按内置默认配置启动（默认本地 Ollama 接入，`api_key` 为空）；模型地址、模型名与 API Key 可在界面内填写并保存到本地 `config.json`。
- 配置字段模板见 `config.example.json`，复制为 `config.json` 后按需修改即可。

## 运行依赖

- 兼容模式：需要本机 Python 3.12 环境（默认查找 `D:\本地部署大肥鱼环境\venv312\Scripts\python.exe`，可用环境变量 `DEEPBUDDY_PYTHON` 指定其他解释器）。
- 原生模式：不依赖外部 Python；依赖系统 WebView2 运行时（Win10/11 多数自带）。
- 模型权重不在包内，需通过已配置的云端 API 接入，或自行准备本地模型。

## 已知限制

- 本次打包与验收**仅做静态校验**（PE 头、SHA256、文件存在性、安装链路），未实际启动 GUI 窗口；真实启动表现、界面渲染与模型调用需在使用环境内另行验证。
- 原生模式尚未移植完整语音、手机配对、机器人与逐节点蜂群控制；这些能力在兼容模式下通过 bridge 快照提供。
- `bridge/standard140` 为 V1.4.0 标准版行为快照，不随组件包内置在线更新；标准版后续的新能力不会自动同步到该快照。
- 会话、偏好、插件安装记录等运行时数据存放在首次运行时自动生成的 `data/` 目录；用户工作区默认在组件目录下的 `workspace/`，两者均不随包分发。
