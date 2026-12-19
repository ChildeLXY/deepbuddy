# media-tools · 图片与视频处理（v1.0.0）

DeepBuddy V1.5.0 官方组件，提供本地 PPT 生成、图文视频合成、配音、即梦 AI 视频，以及截图、缩放、裁剪、视频抽帧与转码能力。所有图片/视频处理均在本机完成，不依赖网络（配音与 AI 视频除外）。

## 公开 API

### 既有能力（保持原签名与行为）
- `write_pptx(args, base_dir=None)`：生成带封面与内容页的 `.pptx`。`args` 含 `path/title/subtitle/theme/aspect/slides`。
- `make_video(args, base_dir=None)`：把文字卡片/图片合成 MP4，可选 BGM、配音。`args` 含 `output/path/width/height/fps/theme/slides/text/duration/transition/audio/bgm/voiceover/voice/rate`。
- `text_to_speech(args, base_dir=None)`：edge-tts 在线配音，输出 mp3/wav/m4a。**需要联网**。
- `ai_video(args, base_dir=None)`：调用本机即梦（dreamina-canvas）CLI 生成 Seedance 2.5 视频。**需要联网与即梦插件**。

### 新增纯函数（离线，返回结构化 dict）
- `image_resize(path, out_path, width=0, height=0, keep_ratio=True, base_dir=None)`：缩放图片；`keep_ratio=True` 按比例适配，否则拉伸到指定宽高。
- `image_crop(path, out_path, left, top, right, bottom, base_dir=None)`：按像素矩形 `(左,上,右,下)` 裁剪。
- `image_info(path, base_dir=None)`：读取尺寸、模式、格式、字节数、通道。
- `screenshot(out_path, monitor=0, base_dir=None)`：截图；`monitor=0` 为全部显示器合并的虚拟屏幕，`1..N` 对应第 N 块显示器，输出 PNG。
- `video_info(path, base_dir=None)`：读取时长、分辨率、帧率、编码、字节数。
- `video_frames(path, out_dir, count=4, base_dir=None)`：均匀抽帧，输出 `frame_001.png` 序列。
- `video_transcode(path, out_path, crf=23, preset="medium", size="", base_dir=None)`：转码为 H.264/AAC MP4；`size` 形如 `1280x720` 或 `1280:-2`。

路径相对 `base_dir`（缺省为当前工作目录）解析；输入文件不存在、参数非法时抛出带中文说明的 `ValueError`/`RuntimeError`。

## 权限
- `screen.capture`：截图。
- `file.write`：生成图片、PPT、视频帧与转码产物到本地目录。

## 随包依赖（vendor/，离线可用）
Pillow（PIL）、mss、imageio-ffmpeg（内置 UPX 瘦身版 ffmpeg v9.0.2）、python-pptx、lxml、edge-tts 及其运行时依赖（aiohttp、aiohappyeyeballs、aiosignal、attrs、frozenlist、multidict、propcache、yarl、idna、charset-normalizer、certifi、typing-extensions、tabulate）。

## 已知限制
- 配音（edge-tts）与即梦 AI 视频需要联网；本组件不自带模型权重。
- 中文字体依赖系统 `msyh.ttc / msyhbd.ttc / simhei.ttf`；无这些字体时回退 Pillow 默认字体，中文可能显示为方块。
- 视频转码/抽帧依赖内置 ffmpeg；若在不兼容的 Windows 版本上运行，可把同版本 `ffmpeg.exe` 放入 PATH 兜底。
- `ai_video` 依赖本机已安装的即梦（dreamina-canvas）CLI；未安装时函数返回明确中文错误。
