"""Start RecallOS when the user signs in to Windows, through the per-user startup list."""

import subprocess
import sys
from pathlib import Path

NAME = "RecallOS"
_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Windows notes that the user switched an entry off in Task Manager or Settings.
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def command() -> str:
    # pythonw is Python without a console window.
    python = Path(sys.executable).with_name("pythonw.exe")
    line = subprocess.list2cmdline([str(python), "-m", "recallos", "start"])
    if not python.is_file():
        raise RuntimeError(f"{python} does not exist")
    if len(line) > 260:  # Windows ignores longer entries
        raise RuntimeError("RecallOS is in a folder whose path is too long for Windows' startup"
                           " list; install it in a shorter one")
    return line


def enable():
    import winreg

    line = command()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN) as key:
        winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, line)
    _delete(_APPROVED)  # undo an earlier "Disabled" in Task Manager


def disable():
    _delete(_RUN)
    _delete(_APPROVED)


def state() -> str:
    """'on', 'off', or 'off (disabled in Task Manager)'."""
    if _read(_RUN) is None:
        return "off"
    approved = _read(_APPROVED)
    if approved and approved[0] & 1:  # odd first byte = disabled
        return "off (disabled in Task Manager)"
    return "on"


def _read(path: str):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, NAME)[0]
    except FileNotFoundError:
        return None


def _delete(path: str):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, NAME)
    except FileNotFoundError:
        pass
