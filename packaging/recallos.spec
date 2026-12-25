# PyInstaller recipe for Windows. Build with: pyinstaller packaging/recallos.spec
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas, binaries, hidden = [], [], collect_submodules("recallos")
for package in ("sqlite_vec", "winrt"):
    d, b, h = collect_all(package)
    datas += d
    binaries += b
    hidden += h

analysis = Analysis(["start.py"], pathex=[".."], datas=datas, binaries=binaries,
                    hiddenimports=hidden, excludes=["tkinter", "numpy"])
pyz = PYZ(analysis.pure)
# The same program twice: for terminals, and without a window for the start at sign-in.
programs = [
    EXE(pyz, analysis.scripts, [], exclude_binaries=True, name=name, console=console, upx=False)
    for name, console in (("recallos", True), ("recallosw", False))
]
COLLECT(*programs, analysis.binaries, analysis.datas, upx=False, name="RecallOS")
