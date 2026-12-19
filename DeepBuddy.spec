# -*- mode: python ; coding: utf-8 -*-
# =============================================================================
# DeepBuddy V1.5.0 轻量底座打包配置（spec-slim）
#
# 架构：轻量底座（本 EXE，目标 ≤ 80 MB）+ 6 个官方可选组件，组件由 components.py
# 按需下载到 `<数据目录>/components/packages/<id>/<ver>/`：
#   voice-input        离线语音输入（麦克风录音 + faster-whisper 转写）
#   browser-automation Playwright 浏览器自动化（持久登录态）
#   media-tools        图像/视频/配音（ffmpeg、edge-tts、mss、lxml、pptx）
#   office-docs        Word/PPT/Excel 文档（python-docx、python-pptx、xlsxwriter）
#   local-model        本地 GGUF 模型引擎（llama-server 运行时，随组件 runtime/ 携带）
#   rust-kernel       原生内核（deepbuddy_kernel.exe，随组件资产携带）
#
# 本文件只保留底座直接依赖；组件专属第三方库不再 collect_all / collect_data_files /
# hiddenimports，并且在 excludes 中显式排除，避免 PyInstaller 通过传递依赖把它们拉回底座。
# 组件未安装时，底座内置兜底（纯标准库手写 .docx、pyautogui 截屏、WebView UI 等）仍可运行。
# =============================================================================

import os
from PyInstaller.utils.hooks import collect_submodules

HERE = os.path.abspath(SPECPATH)

# ---- 底座资源：UI / 远程控制页 / 桌宠 / 背景图 / 图标 ----
# （组件包内自带的 avatar_*/bg_*/icon 副本不进底座；这里只打包底座运行所需的一份）
datas = [
    ('ui.html', '.'),
    ('remote.html', '.'),
    ('avatar_body.png', '.'), ('avatar_head.png', '.'),
    ('avatar_face.png', '.'), ('avatar_wm.png', '.'),
    ('bg_aurora.jpg', '.'), ('bg_dawn.jpg', '.'),
    ('bg_sakura.jpg', '.'), ('bg_star.jpg', '.'),
]

# ---- 底座保留的内置模块（源码同目录；Analysis 自动跟踪，这里显式列出防止误裁剪）----
# 对照：runtime / swarm / bot_channel / remote_control / app_updater / components /
# computer_tools / mcp_client / loop_guard / workspace_monitor / apply_patch /
# project_doc / execpolicy / rollout / worktree_util / tool_registry / tool_args /
# fc_protocol / ctx_budget / sandbox_policy / cmd_guard / agent_loop / model_providers
BASE_MODULES = [
    'computer_tools', 'runtime', 'remote_control', 'bot_channel', 'app_updater',
    'components', 'component_tool', 'swarm', 'mcp_client', 'loop_guard',
    'workspace_monitor', 'apply_patch', 'project_doc', 'execpolicy', 'rollout',
    'worktree_util', 'tool_registry', 'tool_args', 'fc_protocol', 'ctx_budget',
    'sandbox_policy', 'cmd_guard', 'agent_loop', 'model_providers',
]

hiddenimports = [
    # GUI 外壳：WebView2（Win10/11 自带运行时）+ pythonnet/CLR
    'webview.platforms.winforms', 'clr_loader', 'pythonnet',
    # 底座直接使用的第三方库
    'certifi',
    # 图像处理：computer_tools 截屏兜底、附件图片缩放；pyautogui 亦硬依赖 Pillow
    'PIL', 'PIL.ImageDraw',
    # 桌面键鼠 / 窗口 / 剪贴板（computer_tools 底座功能）
    'pyautogui', 'pygetwindow', 'pyperclip',
    # 二维码：remote_control 扫码页 + bot_channel 微信/QQ 绑定
    'qrcode', 'qrcode.image.pil', 'qrcode.image.base', 'qrcode.main',
    'qrcode.util', 'qrcode.constants',
    # HTTP / 协议栈：bot_channel 远程通道（httpx）、QQ/微信 SDK（aiohttp 栈）、MCP 客户端（pydantic）
    'httpx', 'httpcore', 'h11', 'anyio', 'sniffio',
    'aiohttp', 'multidict', 'yarl', 'frozenlist', 'aiosignal', 'propcache', 'attrs',
    'pydantic', 'pydantic_core',
    # 组件包签名校验（components.py / component_tool.py）
    'cryptography',
] + BASE_MODULES \
+ collect_submodules('wechat_openclaw') \
+ collect_submodules('qqbot_agent_sdk')

# ---- 已移出底座的组件专属依赖（只在对应组件包内携带）----
# 说明：以下包不在底座 hiddenimports / datas / binaries 中出现；excludes 阻止
# PyInstaller 经传递依赖回拉。组件安装后由组件入口自己的 sys.path/vendor 加载。
excludes = [
    # ── voice-input（离线语音输入）──────────────────────────────────────
    # faster-whisper 本体、其推理后端 ctranslate2、分词器 tokenizers；
    # sounddevice 录音、av 音视频解码（含 av.libs 解码库）、huggingface_hub 模型下载；
    # numpy 仅 voice_input 使用；onnxruntime 仅供 faster-whisper 的 VAD，固定 vad_filter=False。
    'faster_whisper', 'ctranslate2', 'tokenizers', 'sounddevice',
    'av', 'av.libs', 'huggingface_hub', 'hf_xet', 'numpy', 'onnxruntime',

    # ── browser-automation（Playwright 浏览器自动化）────────────────────
    # 旧 spec 打包的 node.exe 与 driver/package 运行时随组件携带，不再进底座。
    'playwright',

    # ── media-tools（图像/视频/配音）───────────────────────────────────
    # imageio_ffmpeg（ffmpeg 本体）、edge_tts（TTS）、mss（多屏截屏）、
    # lxml（Office 包 XML）、pptx（PPT 生成）。
    # 注：aiohttp 及其传递依赖保留在底座（bot_channel QQ/微信 SDK 运行时使用），
    # 不随 edge-tts 移出；media-tools 组件 vendor 内自带一份 aiohttp 供其 TTS 使用。
    'imageio_ffmpeg', 'edge_tts', 'mss', 'lxml', 'pptx',

    # ── office-docs（Word/PPT/Excel）───────────────────────────────────
    'docx', 'xlsxwriter',

    # ── local-model / rust-kernel ──────────────────────────────────────
    # llama-server 运行时 DLL/EXE 与 deepbuddy_kernel.exe 作为组件资产随包解压，
    # 不进底座；底座不直接 import 这些二进制，故无需在此列模块名。

    # ── 沿用旧 spec 的无关排除 ─────────────────────────────────────────
    # scipy 只被根目录一次性脚本使用；tkinter 仅 PIL.ImageTk 间接拉入；
    # matplotlib/pandas 主程序未使用。
    'scipy', 'tkinter', 'matplotlib', 'pandas', 'PIL.ImageTk',
]

a = Analysis(
    ['deepbuddy.py'],
    pathex=[],
    binaries=[],          # 旧 spec 语音栈 collect_all 的二进制已随组件移出
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='DeepBuddy',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['icon.ico'],
)
