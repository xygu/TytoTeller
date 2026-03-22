# -*- mode: python ; coding: utf-8 -*-
"""One-file exe for TytoTeller (build_accessible_html.py + pymupdf4llm / PyMuPDF)."""

import sys

from PyInstaller.utils.hooks import collect_all

# UPX is rarely useful on macOS and can break signed/notarized builds.
_UPX = sys.platform != "darwin"

d1, b1, h1 = collect_all("pymupdf4llm")
d2, b2, h2 = collect_all("pymupdf")
datas = d1 + d2
binaries = b1 + b2
hiddenimports = list(
    dict.fromkeys(
        h1
        + h2
        + [
            "_tytoteller_import_hook",
            "a11y_html",
            "fitz",
            "pymupdf4llm",
            "tkinter",
            "tkinter.filedialog",
            "tkinter.commondialog",
            "markdown",
            "markdown.extensions.tables",
            "markdown.extensions.fenced_code",
            "markdown.extensions.nl2br",
        ]
    )
)

a = Analysis(
    ["build_accessible_html.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # ML / notebooks (often present in a shared conda venv but unused by TytoTeller)
        "torch",
        "torchvision",
        "torchaudio",
        "tensorboard",
        "tensorflow",
        "jax",
        "jaxlib",
        "keras",
        "sklearn",
        "pandas",
        "scipy",
        "matplotlib",
        "IPython",
        "jupyter",
        "notebook",
        "zmq",
        "cv2",
    ],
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
    name="TytoTeller",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=_UPX,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=(sys.platform == "darwin"),
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
