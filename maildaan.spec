# -*- mode: python ; coding: utf-8 -*-
import os

from PyInstaller.utils.hooks import collect_all

datas = [('ui', 'ui'), ('assets', 'assets')]
binaries = []
hiddenimports = []

# Optional packages that MailDaan never uses but that PyInstaller would
# otherwise pull in from a developer's global Python installation (they are
# absent from the project's .venv). Audited as unused:
#   numpy  - only referenced inside openpyxl's guarded compatibility shims
#            (MailDaan writes plain styled workbooks, never DataFrames);
#   PIL    - only referenced inside openpyxl.drawing.image, guarded too, and
#            MailDaan never embeds images into workbooks;
#   cryptography - imported only inside pywebview's __generate_ssl_cert(),
#            which MailDaan never calls (the UI is served over plain HTTP).
excludes = ['numpy', 'PIL', 'cryptography']

tmp_ret = collect_all('webview')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
hiddenimports += ['imapclient', 'openpyxl', 'argon2', 'rapidfuzz']


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# NOTE: do NOT filter the WebView2Loader.dll flavors (win-x64/win-x86/win-arm64)
# out of a.datas/a.binaries. pywebview's edgechromium backend imports by
# resolving the runtimes\<flavor>\native directories for ALL THREE flavors at
# import time (webview/util.py:interop_dll_path, called from
# webview/platforms/edgechromium.py). Removing the "unused" x86/arm64 flavors
# crashes the frozen application at startup with
# "FileNotFoundError: Cannot find win-arm64". The whole lib/ tree collected by
# pywebview's own hook is required as-is.

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MailDaan',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/maildaan.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='MailDaan',
)
