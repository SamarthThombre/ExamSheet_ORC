# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir spec for ExamScan OCR v2."""

import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).parent
IS_DARWIN = sys.platform == "darwin"
APP_VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()

datas = [
    (str(ROOT / "VERSION"), "."),
    (str(ROOT / "manifest.json"), "."),
    (str(ROOT / "configs"), "configs"),
    (str(ROOT / "ocr_v2" / "assets"), "ocr_v2/assets"),
    (str(ROOT / "ocr_v2" / "templates"), "ocr_v2/templates"),
    (str(ROOT / "packaging" / ("examscan.icns" if IS_DARWIN else "examscan.ico")), "packaging"),
    (str(ROOT / "packaging" / "updater.py"), "packaging"),
    (str(ROOT / "packaging" / "control_panel.py"), "packaging"),
    # Production UI assets only (exclude dev labeler, test PDFs, serve.py)
    (str(ROOT / "frontend" / "index.html"), "frontend"),
    (str(ROOT / "frontend" / "app.js"), "frontend"),
    (str(ROOT / "frontend" / "styles.css"), "frontend"),
    # Vendored ONNX models & metadata (exclude legacy .pt / .onnx weights)
    (str(ROOT / "models" / "checksums.json"), "models"),
    (str(ROOT / "models" / "manifest.json"), "models"),
    (str(ROOT / "models" / "registry.json"), "models"),
    (str(ROOT / "models" / "PP-OCRv6_medium_rec_onnx"), "models/PP-OCRv6_medium_rec_onnx"),
]
if not IS_DARWIN:
    datas.append((str(ROOT / "packaging" / "win_tray.py"), "packaging"))

datas += collect_data_files("onnxruntime")
datas += collect_data_files("pypdfium2") + collect_data_files("pypdfium2_raw")
binaries = collect_dynamic_libs("pypdfium2_raw")

hiddenimports = [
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
    "multipart",
    "python_multipart",
    "app.routers_v2",
    "app.jobs",
    "app.routers_admin",
    "pypdfium2",
    "pypdfium2_raw",
    "tkinter",
    "tkinter.ttk",
    "tkinter.scrolledtext",
    "tkinter.messagebox",
] + collect_submodules("onnxruntime")

excludes = [
    "torch",
    "torchvision",
    "torchaudio",
    "ultralytics",
    "paddle",
    "paddlepaddle",
    "paddleocr",
    "paddlex",
    "matplotlib",
    "scipy",
    "pytest",
    "tests",
    "tests_v2",
    "experiments",
    "ocr",
]
if IS_DARWIN:
    excludes.extend(["win32api", "win32con", "win32gui", "pywintypes", "win_tray"])

a = Analysis(
    [str(ROOT / "packaging" / "desktop_launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="examscan_ocr",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "packaging" / ("examscan.icns" if IS_DARWIN else "examscan.ico")),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="examscan_ocr",
)

if IS_DARWIN:
    app = BUNDLE(
        coll,
        name="ExamScan OCR.app",
        icon=str(ROOT / "packaging" / "examscan.icns"),
        bundle_identifier="com.examscan.ocr.desktop",
        version=APP_VERSION,
        info_plist={
            "CFBundleName": "ExamScan OCR",
            "CFBundleDisplayName": "ExamScan OCR",
            "CFBundleShortVersionString": APP_VERSION,
            "CFBundleVersion": APP_VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            "LSBackgroundOnly": False,
        },
    )
