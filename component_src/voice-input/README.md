# voice-input · 离线语音识别（v1.1.0）

## 用途
本地录音 + 本地 faster-whisper 转写，全程离线，不上传任何音频到网络。

- 录音：读取默认麦克风（16 kHz 单声道 float32，失败时回退 44.1 kHz 后线性重采样）。
- 转写：faster-whisper（CPU int8 量化），识别结果经静音裁剪、音量归一化与标点清理后返回。

## 公开接口
- `start_recording()`：打开麦克风开始录音。
- `stop_and_transcribe(language="zh", model_dir="", initial_prompt="")`：停止录音并转写，返回 `{"ok": True, "text": "..."}` 或 `{"ok": False, "error": "中文错误提示"}`。
- `cancel_recording()`：丢弃本次录音，不转写。
- 另含 `transcribe_array(audio, sample_rate, ...)`、`transcribe_file(path, ...)`、`is_recording()`、`resolve_model_dir(explicit)` 供内部/诊断使用。

## 所需权限
- `audio.capture`：访问麦克风录音。
- `model.infer`：本地加载并运行 Whisper 语音模型。

## 随包依赖（vendor/）
faster-whisper、ctranslate2、tokenizers、sounddevice（含 portaudio 数据与 cffi 后端）、numpy、av、huggingface_hub 及其运行时依赖，已随包携带；在未安装这些第三方库的干净环境中也可导入运行。

## 模型权重（不随包分发）
语音识别模型权重不在组件包内，首次使用前请自行准备：

1. 目录方式：把 faster-whisper 模型目录（需含 `model.bin` 与 `config.json`）放到程序目录 `models\faster-whisper-small`，或通过环境变量 `DEEPBUDDY_WHISPER_MODEL` / `DEEPBUDDY_WHISPER_ROOT` 指定模型目录，也可在调用 `stop_and_transcribe(..., model_dir=...)` 时显式传入。
2. 下载方式：在可联网环境使用 `faster_whisper.utils.download_model("small")` 下载到本地 Hugging Face 缓存目录，再把缓存拷到离线机器。

组件以 `local_files_only=True` 加载模型，运行时不会联网下载权重。

## 已知限制
- 未捆绑 onnxruntime：VAD（静音段检测）功能不可用；当前转写流程已在入口层做静音裁剪，不影响普通语音输入。
- 模型体积较大（small 约几百 MB），受组件包体积限制不随包分发。
- 麦克风占用、系统隐私权限被拒时，启动录音会返回中文错误提示，需在系统设置中放开麦克风权限。
- 仅在 Windows 64 位、Python 3.12 环境下验证过；其他平台需重新编译对应原生依赖。
