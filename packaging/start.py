"""Entry point of the packaged program."""

import sys

from recallos.cli import main

if sys.platform == "win32":
    import ctypes
    # PyInstaller puts its own folder on the DLL search path. Tesseract, started from here, must
    # find its own libraries and not ours.
    ctypes.WinDLL("kernel32").SetDllDirectoryW(None)
sys.exit(main())
