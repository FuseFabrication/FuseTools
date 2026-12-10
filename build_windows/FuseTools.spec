# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for the Fuse Tools Windows program.
# Run it through "Build Windows App.bat" - not by hand.
#
# What it makes:  dist\FuseTools\FuseTools.exe  (+ an _internal folder)
#   * one program, no console window
#   * Python, the launcher and every library the six tools use are inside it
#   * the tool scripts themselves stay as plain files in the "tools" folder
#     (added by build_windows.py), so an update can replace a script without a rebuild
import ast
import glob
import importlib.util
import os
import sys

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
TOOLS = os.path.join(ROOT, "tools")

# Libraries the tools need. (module name, required?)
LIBS = [
    ("numpy", True), ("scipy", True), ("matplotlib", True), ("PIL", True),
    ("openpyxl", True), ("xlrd", True), ("reportlab", True), ("anthropic", True),
    ("certifi", True), ("pdfplumber", True), ("pdfminer", True), ("pypdfium2", False),
    # STEP Viewer (large; the program is built without it if cadquery is missing)
    ("cadquery", False), ("OCP", False), ("casadi", False), ("ezdxf", False),
    ("multimethod", False), ("nlopt", False), ("typish", False), ("nptyping", False),
]

datas, binaries, hidden = [], [], []
for pkg, required in LIBS:
    if importlib.util.find_spec(pkg) is None:
        print(("!! MISSING (needed by the tools): " if required else "-- not installed, left out: ") + pkg)
        continue
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hidden += h

# Every module the tool scripts import (they are run from files, so PyInstaller
# cannot see their imports on its own).
tool_files = glob.glob(os.path.join(TOOLS, "*", "*.py"))
own_modules = {os.path.splitext(os.path.basename(p))[0] for p in tool_files}
for path in tool_files:
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            hidden += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            hidden.append(node.module)
hidden = sorted({h for h in hidden if h.split(".")[0] not in own_modules})
hidden += ["tkinter", "tkinter.filedialog"]

a = Analysis(
    [os.path.join(ROOT, "fuse_launcher.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "IPython", "notebook", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FuseTools",
    console=False,          # no black window; each tool logs to the "logs" folder
    icon=os.path.join(ROOT, "assets", "fuse_icon.ico") if sys.platform == "win32" else None,
    upx=False,              # UPX-packed programs trigger antivirus warnings
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="FuseTools")
