# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files

datas = [('ui.html', '.'), ('avatar_body.png', '.'), ('avatar_head.png', '.'),
         ('avatar_face.png', '.'), ('avatar_wm.png', '.')]
# python-pptx 自带默认模板；imageio-ffmpeg 自带 ffmpeg 二进制；playwright 自带 driver
datas += collect_data_files('pptx')
datas += collect_data_files('imageio_ffmpeg')
datas += collect_data_files('playwright')
datas += [('plugins/*.py', 'plugins'), ('plugins/*.js', 'plugins'), ('plugins/*.md', 'plugins')]


a = Analysis(
    ['deepbuddy.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=['webview.platforms.winforms', 'clr_loader', 'pythonnet', 'certifi',
                   'PIL', 'PIL.ImageTk', 'PIL.ImageDraw', 'docx', 'lxml',
                   'media_tools', 'browser_tools', 'computer_tools',
                   'pptx', 'pptx.util', 'pptx.enum.text', 'pptx.enum.shapes',
                   'pptx.dml.color', 'edge_tts', 'imageio_ffmpeg',
                   'pyautogui', 'pygetwindow', 'pyperclip', 'mss',
                   'playwright', 'playwright.sync_api'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
