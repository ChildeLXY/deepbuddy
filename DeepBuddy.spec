# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['deepbuddy.py'],
    pathex=[],
    binaries=[],
    datas=[('ui.html', '.'), ('avatar_body.png', '.'), ('avatar_head.png', '.'), ('avatar_face.png', '.'), ('avatar_wm.png', '.')],
    hiddenimports=['webview.platforms.winforms', 'clr_loader', 'pythonnet', 'certifi', 'PIL', 'docx', 'lxml'],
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
