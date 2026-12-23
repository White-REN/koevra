# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：onedir 产物 dist/KOEVRA/KOEVRA.exe。

- 假名注音用的 SudachiPy 词典（约 208MB）随包分发，装完即用
- 控制台窗口关闭（console=False），异常写入数据目录 valo.log
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).resolve()
ICON = ROOT / "assets" / "app.ico"

datas = []
datas += collect_data_files("sudachidict_core")   # 分词词典 system.dic
datas += collect_data_files("sudachipy")          # sudachi.json / char.def 等资源
datas += [(str(ROOT / "assets" / "KOEVRA.png"), "assets")]
datas += [(str(ROOT / "README.md"), ".")]

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=["_portaudiowpatch", "capture_system_or_process_audio", "capture_system_or_process_audio.capture_system_or_process_audio"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter", "unittest", "pydoc", "doctest", "test", "lib2to3",
        "google", "PIL", "edge_tts", "IPython", "matplotlib", "pandas", "scipy",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQml",
        "PySide6.QtQuick", "PySide6.QtMultimedia", "PySide6.QtSql", "PySide6.QtSvg",
        "PySide6.Qt3DCore", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="KOEVRA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="KOEVRA",
)
