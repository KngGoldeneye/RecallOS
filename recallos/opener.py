"""Reopen what a capture shows."""

import os
import subprocess
import sys
from pathlib import Path

# Opening these would run them, so their folder is shown instead.
_RUNNABLE = {
    ".app", ".appimage", ".bat", ".cmd", ".com", ".command", ".desktop", ".exe", ".hta", ".jar",
    ".js", ".jse", ".lnk", ".msi", ".pif", ".ps1", ".py", ".pyw", ".reg", ".scr", ".sh",
    ".terminal", ".tool", ".url", ".vbs", ".vbe", ".workflow", ".wsf",
}


def _system_open(target: str):
    if sys.platform == "win32":
        os.startfile(target)
        return
    subprocess.Popen(
        ["open" if sys.platform == "darwin" else "xdg-open", target], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _launch(app_path: str):
    if sys.platform == "linux":
        subprocess.Popen([app_path], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        _system_open(app_path)


def runnable(path: Path) -> bool:
    return path.suffix.lower() in _RUNNABLE or (
        sys.platform != "win32" and os.access(path, os.X_OK))


def open_capture(cfg, row, screenshot: bool = False) -> str:
    """Open the capture's URL, file or app, or else its screenshot. Says what was opened."""
    if not screenshot:
        if row["url"].startswith(("http://", "https://")):
            _system_open(row["url"])
            guess = " (read by OCR, so it may be slightly wrong)" \
                if row["url_source"] == "ocr" else ""
            return row["url"] + guess
        if row["file_path"]:
            path = Path(row["file_path"])
            if path.is_file():
                if runnable(path):
                    _system_open(str(path.parent))
                    return f"{path.parent} (the folder, because {path.name} is a program or script)"
                _system_open(str(path))
                return str(path)
        if row["app_path"] and Path(row["app_path"]).exists():
            try:
                _launch(row["app_path"])
                return row["app"]
            except OSError:
                pass  # for example a Microsoft Store app, which cannot be started by its path
    path = cfg.shots / row["shot"]
    if not row["shot"] or not path.is_file():
        raise RuntimeError("the picture of this capture was deleted")
    _system_open(str(path))
    return f"screenshot {path}"
