"""Settings, read from config.toml in the data directory."""

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_TOML = """\
# RecallOS settings. Delete a line to go back to its default.

# --- Capture ---
interval = 3.0              # seconds between looks at the screen
change_threshold = 0.005    # share of the screen that must change to save a new capture
retention_days = 90         # captures older than this are deleted (0 = keep forever)

# --- Privacy ---
# Nothing is saved while the active app or window title contains one of these.
exclude_apps = ["1password", "bitwarden", "keepass", "lastpass", "dashlane", "keychain",
                "loginwindow", "lockapp"]
exclude_titles = ["incognito", "inprivate", "private browsing", "private window"]
exclude_urls = []           # e.g. ["mybank.com"]
# If the active window cannot be identified, exclusions cannot work, so skip the capture.
require_window_info = true
# Chrome, Edge, Brave and Vivaldi do not reveal on Linux and Windows whether a window is
# incognito. Such a window is kept only if the page is in the browser's history, where incognito
# pages never appear. Setting this to true keeps the others too, INCLUDING INCOGNITO WINDOWS.
keep_unverified_pages = false

# --- Text and models ---
ocr = "auto"                # "auto" (best one installed), "tesseract", "windows" or "apple"
ocr_language = "eng"        # Tesseract language code(s), e.g. "eng+deu"
ollama_url = "http://127.0.0.1:11434"
chat_model = "llama3.2:3b"
embed_model = "nomic-embed-text"   # run `recallos reindex` after changing this
vision_model = "qwen3-vl:2b-instruct"
vision = "auto"             # "auto" = only when OCR finds little text, "always", or "off".
                            # Takes about a minute per screen without a graphics card.
"""


@dataclass
class Config:
    home: Path
    interval: float = 3.0
    change_threshold: float = 0.005
    retention_days: float = 90
    exclude_apps: list[str] = field(
        default_factory=lambda: [
            "1password", "bitwarden", "keepass", "lastpass", "dashlane", "keychain",
            "loginwindow", "lockapp",
        ]
    )
    exclude_titles: list[str] = field(
        default_factory=lambda: ["incognito", "inprivate", "private browsing", "private window"]
    )
    exclude_urls: list[str] = field(default_factory=list)
    require_window_info: bool = True
    keep_unverified_pages: bool = False
    ocr: str = "auto"
    ocr_language: str = "eng"
    ollama_url: str = "http://127.0.0.1:11434"
    chat_model: str = "llama3.2:3b"
    embed_model: str = "nomic-embed-text"
    vision_model: str = "qwen3-vl:2b-instruct"
    vision: str = "auto"

    @property
    def db_path(self) -> Path:
        return self.home / "recall.db"

    @property
    def shots(self) -> Path:
        return self.home / "shots"


def load(home: Path | None = None) -> Config:
    home = Path(home or os.environ.get("RECALLOS_HOME") or Path.home() / ".recallos")
    # Everything in here is sensitive: keep it readable by this user only.
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    home.chmod(0o700)
    (home / "shots").mkdir(exist_ok=True, mode=0o700)
    path = home / "config.toml"
    if not path.exists():
        path.write_text(DEFAULT_TOML, encoding="utf-8")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f"{path} is not valid TOML: {e}") from e

    known = {f.name for f in fields(Config)} - {"home"}
    # A typo in a privacy setting must not be silently ignored.
    if unknown := set(data) - known:
        raise SystemExit(f"{path}: unknown setting(s): {', '.join(sorted(unknown))}")
    defaults = Config(home)
    for key, value in data.items():
        want = type(getattr(defaults, key))
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) \
            if want in (int, float) else isinstance(value, want)
        if ok and want is list:
            ok = all(isinstance(v, str) and v for v in value)
        if not ok:
            raise SystemExit(f"{path}: {key} has the wrong type")
    cfg = Config(home, **data)
    if cfg.interval <= 0:
        raise SystemExit(f"{path}: interval must be above 0")
    for key, allowed in {"ocr": ("auto", "windows", "apple", "tesseract"),
                         "vision": ("auto", "always", "off")}.items():
        if getattr(cfg, key) not in allowed:
            raise SystemExit(f"{path}: {key} must be one of {', '.join(allowed)}")
    if urlsplit(cfg.ollama_url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(
            f"{path}: ollama_url must point to this computer; RecallOS never sends "
            "your screen contents elsewhere"
        )
    return cfg
