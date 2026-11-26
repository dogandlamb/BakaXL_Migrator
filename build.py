"""
PyInstaller 打包脚本 — 生成 BakaXLMigrator.exe

用法：python build.py
产物：dist/BakaXLMigrator.exe（单文件 exe）
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
DIST = HERE / "dist"
BUILD = HERE / "build"

# CI（Windows runner）默认 stdout 为 cp1252，中文 print 会抛 UnicodeEncodeError
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def check_pyinstaller():
    try:
        import PyInstaller  # noqa: F401
        return True
    except ImportError:
        print("PyInstaller 未安装，正在安装...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])
        return True


def clean():
    for p in (DIST, BUILD):
        if p.exists():
            shutil.rmtree(p)
    spec = HERE / "BakaXLMigrator.spec"
    if spec.exists():
        spec.unlink()


def build():
    check_pyinstaller()
    clean()

    ico = HERE / "icon.ico"
    logo = HERE / "logo.png"

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name", "BakaXLMigrator",
        "--collect-submodules", "tkinter",
    ]
    if ico.exists():
        cmd += ["--icon", str(ico)]
        cmd += ["--add-data", f"{ico};."]
    if logo.exists():
        cmd += ["--add-data", f"{logo};."]
    cmd += ["gui.py"]

    print("执行:", " ".join(cmd))
    subprocess.check_call(cmd, cwd=str(HERE))

    exe = DIST / "BakaXLMigrator.exe"
    if exe.exists():
        size_mb = exe.stat().st_size / 1024 / 1024
        print(f"\n✓ 构建成功！产物: {exe}")
        print(f"  大小: {size_mb:.1f} MB")
    else:
        print("✗ 构建失败：未找到 exe")


if __name__ == "__main__":
    build()
