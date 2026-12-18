# -*- mode: python ; coding: utf-8 -*-
import os
import importlib.util
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

HERE = os.path.abspath(SPECPATH)
ASSETS = os.path.join(HERE, "_build_assets")


def pkg_dir(name):
    spec = importlib.util.find_spec(name)
    return os.path.dirname(spec.origin)


# ---- 数据文件 ----
datas = [('ui.html', '.'), ('remote.html', '.'), ('avatar_body.png', '.'), ('avatar_head.png', '.'),
         ('avatar_face.png', '.'), ('avatar_wm.png', '.'),
         ('bg_aurora.jpg', '.'), ('bg_dawn.jpg', '.'), ('bg_sakura.jpg', '.'), ('bg_star.jpg', '.')]
# python-pptx 自带默认模板
datas += collect_data_files('pptx')

# ---- 语音输入：faster-whisper / ctranslate2 / tokenizers ----
# sounddevice 的 PortAudio DLL 由 PyInstaller 自带 hook-sounddevice 收集；
# av 的解码库由 hook-av 收集；onnxruntime 仅在 VAD 时使用，本模块 vad_filter=False，不打包。
_voice_datas, _voice_bins, _voice_hidden = [], [], []
for _pkg in ('faster_whisper', 'ctranslate2', 'tokenizers'):
    _d, _b, _h = collect_all(_pkg)
    _voice_datas += _d
    _voice_bins += _b
    _voice_hidden += _h
datas += _voice_datas

# playwright 只带 Windows 驱动：node.exe 与 package 运行时
# 有 _build_assets/node.exe（UPX 压缩版，95.5MB -> 24.9MB）时用它，否则回退到整包收集
_node = os.path.join(ASSETS, 'node.exe')
if os.path.exists(_node):
    datas += [(_node, 'playwright/driver')]
    datas += [(os.path.join(pkg_dir('playwright'), 'driver', 'package'),
               'playwright/driver/package')]
else:
    print('WARN: 未找到 _build_assets/node.exe，回退为完整打包 playwright 驱动')
    datas += collect_data_files('playwright')

# imageio-ffmpeg 只带 ffmpeg 本体；有 UPX 版（100.5MB -> 26.7MB）时用它
_ff = os.path.join(ASSETS, 'ffmpeg-win-x86_64-v9.0.2.exe')
if os.path.exists(_ff):
    datas += [(_ff, 'imageio_ffmpeg/binaries')]
else:
    print('WARN: 未找到 _build_assets/ffmpeg，回退为完整打包 imageio_ffmpeg')
    datas += collect_data_files('imageio_ffmpeg')

a = Analysis(
    ['deepbuddy.py'],
    pathex=[],
    binaries=_voice_bins,
    datas=datas,
    hiddenimports=['webview.platforms.winforms', 'clr_loader', 'pythonnet', 'certifi',
                   'PIL', 'PIL.ImageDraw', 'docx', 'lxml',
                   'media_tools', 'browser_tools', 'computer_tools', 'runtime',
                   'pptx', 'pptx.util', 'pptx.enum.text', 'pptx.enum.shapes',
                   'pptx.dml.color', 'edge_tts', 'imageio_ffmpeg',
                   'pyautogui', 'pygetwindow', 'pyperclip', 'mss',
                   'playwright', 'playwright.sync_api', 'remote_control', 'bot_channel', 'app_updater',
                   'qrcode', 'qrcode.image.pil', 'qrcode.image.base', 'qrcode.main', 'qrcode.util', 'qrcode.constants',
                   'httpx', 'httpcore', 'h11', 'anyio', 'sniffio', 'pydantic', 'pydantic_core',
                   'cryptography', 'aiohttp', 'multidict', 'yarl', 'frozenlist', 'aiosignal', 'propcache', 'attrs',
                   'voice_input', 'sounddevice', 'faster_whisper', 'ctranslate2', 'tokenizers']
                   + _voice_hidden
                   + collect_submodules('wechat_openclaw') + collect_submodules('qqbot_agent_sdk'),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # scipy 只被根目录的一次性脚本使用，tkinter 只被 PIL.ImageTk 间接拉入，均与主程序无关；
    # onnxruntime 只被 faster-whisper 的 VAD 使用，语音输入固定 vad_filter=False。
    excludes=['scipy', 'tkinter', 'matplotlib', 'pandas', 'PIL.ImageTk', 'onnxruntime'],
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