# 本地模型引擎（local-model v1.2.0）

DeepBuddy 官方可选组件。在本机以**无窗口**方式管理 llama-server（OpenAI 兼容端点）的探测、
模型扫描、启动、停止与状态查询，供底座加载本地 GGUF 模型使用。

## 能力

- `runtime_dir()`：返回组件自带 `runtime/` 目录。
- `find_exe()`：定位 `llama-server.exe`，优先级：组件自带 `runtime/` > 环境变量
  `DEEPBUDDY_LLAMA_EXE` > 常见安装目录（`D:\llama-cuda`、`D:\llama.cpp`）> `PATH`。
- `runtime_info()`：返回 `{"available","exe","source","version"}`，`source` 为
  `bundled / config / system / none`。版本通过 `--version` 短超时、无窗口探测。
- `scan_gguf(roots=None, limit=200)`：扫描 `.gguf` 模型，返回 `{"path","name","gb"}`；
  自动跳过文件名含 `mmproj` 的视觉投影文件。目录可传 `roots`，否则读环境变量
  `DEEPBUDDY_MODEL_DIRS`（多目录用 `;` 或 `,` 分隔），再否则用常见目录 `D:\models`。
- `start_server(model_path, n_ctx=32768, port=8080, exe=None, mmproj=None, extra=None)`：
  校验模型存在且为 `.gguf`（否则返回中文错误），选择空闲端口，以无窗口方式启动；
  参数风格与底座 llama-server 启动保持一致（`-m`、`--host 127.0.0.1`、`--port`、
  `-c`、`-ngl`、`--mmproj`）。返回 `{"ok":True,"pid":...,"endpoint":...,"log":...}`。
- `stop_server()`：只停止本组件启动的进程并等待退出；非本组件进程不会被误杀。
- `status()`：探测 `/v1/models` 返回运行状态、模型、pid、归属与日志路径。

## 随包运行时（runtime/）

本包随包携带 **CPU 版** llama-server 最小必需文件（已在隔离目录实测 `--version` /
`--help` 正常退出，无缺 DLL 报错）：

- `llama-server.exe`、`llama-server-impl.dll`、`llama-common.dll`、`llama.dll`
- `ggml.dll`、`ggml-base.dll`、`libomp.dll`、`mtmd.dll`
- 全部 `ggml-cpu-*.dll`（各 CPU 指令集后端）

**未打包**：`cublas`、`cublasLt`、`cudart`、`ggml-cuda`、`ggml-rpc`（CUDA / 远程后端，
体积约 1.9 GB）。需要 GPU 推理时，请使用本机已有的 CUDA 版 llama-server，或通过
`DEEPBUDDY_LLAMA_EXE` 指定。

## 权限

- `model.infer`：加载并推理本地模型。
- `process.spawn`：以子进程方式拉起 llama-server。

## 使用前提

1. 模型文件：准备一个 GGUF 模型（本组件**不随包携带模型权重**），放到任意目录，
   并通过 `scan_gguf` 或直接传路径给 `start_server`。
2. 纯 CPU 运行可直接用随包运行时；要调用 NVIDIA 显卡，请使用本机 CUDA 版 llama-server。
3. 组件仅依赖 Python 标准库，不依赖 venv 的 site-packages。

## 已知限制

- 随包为 CPU 后端；CUDA 后端未打包（见上）。
- 启动后大模型加载可能需要较长时间，`starting` 为 `True` 表示仍在加载，应通过
  `status()` 轮询直到 `running`。
- 组件只负责本机 llama-server 生命周期管理，不内置模型下载、量化或对话界面。
- 长上下文（超过模型原生上下文）需要模型本身支持 YaRN，需由调用方在 `extra`
  中传入对应参数。
