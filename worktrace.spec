# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for WorkTrace (single-exe shared-runtime bundle)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

datas = [
    ("worktrace/web/static", "worktrace/web/static"),
]
datas += collect_data_files("rapidocr_onnxruntime")

hidden_imports = [
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "mcp",
    "mcp.server.mcpserver",
    "pystray",
    "pynput",
    "pynput.keyboard",
    "pynput.keyboard._win32",
    "pynput.mouse",
    "pynput.mouse._win32",
    "rapidocr_onnxruntime",
    "uiautomation",
    "zstandard",
    "comtypes",
]

a = Analysis(
    ["worktrace/main.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

# RapidOCR uses still images, never OpenCV's optional video decoder.
a.binaries = [entry for entry in a.binaries if not Path(entry[0]).match('cv2/opencv_videoio_ffmpeg*.dll')]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="WorkTrace",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/worktrace.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="WorkTrace",
)
