# -*- coding: utf-8 -*-
"""一键打包：PyInstaller 出 onedir，再用 Inno Setup 编译安装包。

用法：
    python build.py                  # 完整构建（程序 + 安装包）
    python build.py --app-only       # 只打程序，跳过安装包
    python build.py --iscc D:\\ISCC.exe

产物：
    dist/KOEVRA/KOEVRA.exe            程序本体（可直接运行）
    installer/output/KOEVRA-x.y.z-Setup.exe   安装包
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_VERSION = "1.1.0"
SPEC = ROOT / "valo_translator.spec"
DIST = ROOT / "dist" / "KOEVRA"
ISS = ROOT / "installer" / "valo_translator.iss"
OUTPUT_DIR = ROOT / "installer" / "output"

ISCC_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
]


def log(message):
    print(f"[build] {message}", flush=True)


def find_iscc(explicit=None):
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return path
        raise SystemExit(f"指定的 ISCC 不存在：{path}")
    for path in ISCC_CANDIDATES:
        if path.is_file():
            return path
    raise SystemExit(
        "找不到 Inno Setup 的 ISCC.exe。\n"
        "装一个：winget install JRSoftware.InnoSetup\n"
        "或者用 --iscc 指定路径。"
    )


def build_app():
    log("PyInstaller 打包程序（onedir）...")
    for d in (ROOT / "build", DIST):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    t0 = time.time()
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)]
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        raise SystemExit("PyInstaller 打包失败")
    exe = DIST / "KOEVRA.exe"
    if not exe.is_file():
        raise SystemExit(f"没找到打包产物：{exe}")
    size = sum(p.stat().st_size for p in DIST.rglob("*") if p.is_file()) / 1048576
    log(f"程序打包完成（{time.time() - t0:.0f}s）→ {DIST}（{size:.0f} MB）")


def build_installer(iscc=None):
    exe = find_iscc(iscc)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    log(f"编译安装包：{exe} ...")
    t0 = time.time()
    cmd = [str(exe), f"/DAppVersion={APP_VERSION}", f"/DDistDir={DIST}", str(ISS)]
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        raise SystemExit("Inno Setup 编译失败")
    out = OUTPUT_DIR / f"KOEVRA-{APP_VERSION}-Setup.exe"
    if not out.is_file():
        raise SystemExit(f"没找到安装包：{out}")
    log(f"安装包完成（{time.time() - t0:.0f}s）→ {out}（{out.stat().st_size / 1048576:.1f} MB）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-only", action="store_true", help="只打程序，跳过安装包")
    ap.add_argument("--iscc", help="ISCC.exe 路径")
    args = ap.parse_args()
    build_app()
    if not args.app_only:
        build_installer(args.iscc)


if __name__ == "__main__":
    main()
