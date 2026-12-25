"""How to start RecallOS again, from Python or from the packaged .exe."""

import sys
from pathlib import Path


def command(*args: str, console: bool = True) -> list[str]:
    """The command line for `recallos ARGS`. console=False: the variant without a window."""
    here = Path(sys.executable)
    if getattr(sys, "frozen", False):  # packaged: see packaging/recallos.spec
        if sys.platform == "win32":
            here = here.with_name("recallos.exe" if console else "recallosw.exe")
        return [str(here), *args]
    if sys.platform == "win32" and not console:
        here = here.with_name("pythonw.exe")
    return [str(here), "-m", "recallos", *args]


def double_clicked() -> bool:
    """Whether the packaged program was opened from the desktop, not from a terminal."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    import ctypes
    # In a terminal, the console window is shared with the shell.
    return ctypes.WinDLL("kernel32").GetConsoleProcessList((ctypes.c_uint * 2)(), 2) == 1
