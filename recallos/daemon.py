"""Background capture: one thread watches the screen, another reads and indexes captures."""

import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import mss
from PIL import Image, ImageChops, UnidentifiedImageError

from . import context, history, ocr
from .db import Store
from .ollama import Ollama, OllamaError

log = logging.getLogger("recallos")

GAP = 120           # a pause this long (sleep, exclusion, stop) always starts a new capture
HISTORY_DELAY = 20  # browsers write their history to disk every ~10 seconds
SPARSE_TEXT = 400   # characters; below this, "auto" asks the vision model. Tabs, menus and the
                    # taskbar alone are 200 to 300.


# --- control files, shared with the command line ---

class Lock:
    """Held by the running daemon. The system releases it even after a crash."""

    def __init__(self, home: Path):
        self.path = home / "daemon.lock"
        self.file = None

    def acquire(self) -> bool:
        self.file = open(self.path, "a+")
        try:
            if sys.platform == "win32":
                import msvcrt
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.release()
            return False
        return True

    def release(self):
        self.file.close()


def is_running(home: Path) -> bool:
    lock = Lock(home)
    if lock.acquire():
        lock.release()
        return False
    return True


def paused(home: Path) -> bool:
    """`paused` holds the time at which to resume, or nothing for 'until told'."""
    path = home / "paused"
    try:
        until = path.read_text().strip()
    except FileNotFoundError:
        return False
    if until and time.time() >= float(until):
        path.unlink(missing_ok=True)
        return False
    return True


# --- capture ---

def grab() -> tuple[Image.Image, tuple[int, int]]:
    """A picture of all monitors, and the screen position of its top left corner."""
    with mss.mss() as screen:
        area = screen.monitors[0]  # 0 = all monitors together
        shot = screen.grab(area)
        image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return image, (area["left"], area["top"])


def black_out(image: Image.Image, origin: tuple[int, int], steps) -> Image.Image:
    """Apply context.hidden_areas(): cover private windows, then uncover the active one."""
    result = image.copy()
    whole = (0, 0, *image.size)
    for (left, top, right, bottom), black in steps:
        box = (max(left - origin[0], 0), max(top - origin[1], 0),
               min(right - origin[0], whole[2]), min(bottom - origin[1], whole[3]))
        if box[0] < box[2] and box[1] < box[3]:
            result.paste((0, 0, 0) if black else image.crop(box), box)
    return result


def thumbnail(image: Image.Image) -> Image.Image:
    return image.convert("L").resize((160, 90), Image.BOX)


def changed_share(a: Image.Image, b: Image.Image) -> float:
    counts = ImageChops.difference(a, b).histogram()
    return sum(counts[11:]) / (160 * 90)


class Capturer:
    def __init__(self, cfg, store: Store):
        self.cfg, self.store = cfg, store
        self.last_id = None
        self.last_thumb = None
        self.last_window = None
        self.last_ts = 0.0

    def tick(self) -> int | None:
        """Look at the screen once. Returns the new capture's id if one was saved."""
        if paused(self.cfg.home):
            return None
        ctx = context.current()
        if context.excluded(ctx, self.cfg):
            return None
        hidden = context.hidden_areas(self.cfg)
        image, origin = grab()
        # The user may have switched to an excluded window while the picture was taken.
        after = context.current()
        if (after.app, after.title) != (ctx.app, ctx.title):
            return None
        if context.hidden_areas(self.cfg) != hidden:
            return None  # a private window appeared or moved meanwhile
        image = black_out(image, origin, hidden)

        now = time.time()
        thumb = thumbnail(image)
        window = (ctx.app, ctx.title, ctx.url)
        if (
            self.last_id is not None
            and window == self.last_window
            and now - self.last_ts < GAP + self.cfg.interval
            and changed_share(thumb, self.last_thumb) < self.cfg.change_threshold
        ):
            self.last_ts = now
            self.store.touch(self.last_id, now)
            return None

        name = f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}-{time.time_ns() % 10**9:09}"
        path = self.cfg.shots / f"{name}.webp"
        # Very wide multi-monitor desktops can exceed WebP's size limit.
        if max(image.size) > 16383:
            image.thumbnail((16383, 16383))
        image.save(path, "WEBP", quality=80, method=2)
        path.chmod(0o600)
        self.last_id = self.store.add_capture(now, path.name, ctx)
        self.last_thumb, self.last_window, self.last_ts = thumb, window, now
        return self.last_id


# --- indexing ---

def chunk(text: str, size: int = 1000, overlap: int = 150) -> list[str]:
    chunks, start = [], 0
    while start < len(text):
        end = start + size
        if end < len(text):  # prefer to cut at a line or word end
            middle = start + size // 2
            cut = max(text.rfind("\n", middle, end), text.rfind(" ", middle, end))
            end = cut if cut > 0 else end
        if piece := text[start:end].strip():
            chunks.append(piece)
        if end >= len(text):
            break
        start = end - overlap
    return chunks


class Indexer:
    """Turns saved screenshots into searchable text and vectors.

    The database is the queue, so nothing is lost if the daemon stops or Ollama is not running.
    """

    def __init__(self, cfg, store: Store):
        self.cfg, self.store = cfg, store
        self.ollama = Ollama(cfg.ollama_url)
        self.skip: set[int] = set()      # captures whose text could not be read in this run
        self.retry: set[int] = set()     # captures the models failed on; tried again later
        self.models_wait = 0.0
        self.warned = False
        self.last_error = ""

    def step(self, wait_for_history: bool = True) -> bool:
        """Do one piece of work. Returns False when there is nothing to do right now."""
        return self._read_one(wait_for_history) or self._model_step()

    def _next(self, where: str, exclude: set[int], *args):
        rows = self.store.con.execute(
            f"SELECT * FROM captures WHERE {where} ORDER BY id LIMIT ?",
            (*args, len(exclude) + 50))
        return [r for r in rows if r["id"] not in exclude]

    def _read_one(self, wait: bool) -> bool:
        for row in self._next("stage = 0", self.skip):
            needs_history = not row["url"] and history.is_browser(row["app"])
            if wait and needs_history and time.time() - row["ts"] < HISTORY_DELAY:
                continue
            url, source = row["url"], row["url_source"]
            if needs_history and (url := history.lookup(row["app"], row["title"])):
                source = "history"
            # Decide this before reading the text: it may be an incognito window.
            unverified = not url and history.hides_private(row["app"])
            if context.url_excluded(url, self.cfg) or (
                unverified and not self.cfg.keep_unverified_pages
            ):
                self.store.delete([row["id"]])
                if unverified and not self.warned:
                    log.info("a browser window that is not in the browser's history was discarded,"
                             " as it may be private (see keep_unverified_pages)")
                    self.warned = True
                return True
            try:
                with Image.open(self.cfg.shots / row["shot"]) as image:
                    text = ocr.read(image, self.cfg.ocr, self.cfg.ocr_language)
            except (OSError, UnidentifiedImageError, ocr.OcrError) as e:
                log.error("capture %d could not be read: %s", row["id"], e)
                self.skip.add(row["id"])
                return True
            if needs_history and not url and (url := history.from_text(text)):
                source = "ocr"
            if context.url_excluded(url, self.cfg):
                self.store.delete([row["id"]])
            else:
                self.store.set_text(row["id"], text, url, source)
            return True
        return False

    def _model_step(self) -> bool:
        if time.time() < self.models_wait:
            return False
        row = None
        try:
            # Text first: a description can take a minute without a graphics card, and must not
            # hold up the search for everything else.
            if self.store.has_vec and (rows := self._next("stage = 1", self.retry)):
                made_with = self.store.meta("embed_model")
                if made_with not in (None, self.cfg.embed_model):
                    raise OllamaError(
                        f"index was made with {made_with}, not {self.cfg.embed_model};"
                        " run `recallos reindex`")
                row = rows[0]
                self._embed(row)
                self.last_error = ""
                return True
            if self.cfg.vision != "off" and self.cfg.vision_model:
                sparse = "" if self.cfg.vision == "always" else \
                    f" AND length(text) < {SPARSE_TEXT}"
                rows = self._next(f"stage > 0 AND vision_done = 0{sparse}", self.retry)
                if rows and self.cfg.vision_model in self.ollama.models():
                    row = rows[0]
                    self._describe(row)  # it is then embedded again
                    return True
            if self.retry:
                self.retry.clear()
                self.models_wait = time.time() + 60
            return False
        except (OllamaError, OSError) as e:
            if str(e) != self.last_error:
                log.warning("indexing is waiting: %s", e)
                self.last_error = str(e)
            if row is not None:
                self.retry.add(row["id"])
            self.models_wait = time.time() + 60
            return False

    def _describe(self, row):
        with Image.open(self.cfg.shots / row["shot"]) as image:
            image = image.convert("RGB")
            image.thumbnail((1280, 1280))
            description = self.ollama.describe(self.cfg.vision_model, ocr.png_bytes(image))
        self.store.set_description(row["id"], description)

    def _embed(self, row):
        # Each chunk carries its window title and address, so it makes sense on its own.
        head = "\n".join(x for x in (row["title"], row["url"] or row["file_path"]) if x)[:300]
        body = chunk("\n".join(x for x in (row["description"], row["text"]) if x)) or [""]
        texts = [f"{head}\n{b}".strip() or "(empty)" for b in body]
        vectors = self.ollama.embed(self.cfg.embed_model, texts)
        self.store.set_embeddings(row["id"], self.cfg.embed_model, body, vectors)


def prune(cfg, store: Store) -> int:
    if cfg.retention_days <= 0:
        return 0
    limit = time.time() - cfg.retention_days * 86400
    return store.delete([r[0] for r in store.con.execute(
        "SELECT id FROM captures WHERE last_ts < ?", (limit,))])


def run(cfg) -> int:
    """Run until interrupted or until the `stop` file appears."""
    lock = Lock(cfg.home)
    if not lock.acquire():
        print("RecallOS is already running.", file=sys.stderr)
        return 1
    stop_file = cfg.home / "stop"
    stop_file.unlink(missing_ok=True)
    handler = RotatingFileHandler(
        cfg.home / "daemon.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[handler, logging.StreamHandler()],
                        format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()

    def index():
        store = Store(cfg.db_path, cfg.shots)
        indexer = Indexer(cfg, store)
        next_prune = next_sweep = 0.0
        while not stop.is_set():
            try:
                if time.time() >= next_prune:
                    prune(cfg, store)
                    next_prune = time.time() + 3600
                if time.time() >= next_sweep:
                    store.remove_orphans()
                    next_sweep = time.time() + 300
                busy = indexer.step()
            except Exception:
                log.exception("indexing failed; trying again in a minute")
                stop.wait(60)
                continue
            if not busy:
                stop.wait(2)
        store.close()

    worker = threading.Thread(target=index, daemon=True)
    worker.start()
    store = Store(cfg.db_path, cfg.shots)
    capturer = Capturer(cfg, store)
    log.info("started (pid %d)", os.getpid())
    last_error, next_look = "", 0.0
    try:
        while not stop_file.exists():
            if time.monotonic() >= next_look:
                try:
                    capturer.tick()
                    last_error = ""
                except Exception as e:
                    if repr(e) != last_error:
                        log.error("capture failed: %r", e)
                        last_error = repr(e)
                next_look = time.monotonic() + cfg.interval
            time.sleep(min(0.5, cfg.interval))
    except KeyboardInterrupt:
        pass
    stop.set()
    worker.join(timeout=5)  # unfinished work stays queued in the database
    stop_file.unlink(missing_ok=True)
    log.info("stopped")
    lock.release()
    return 0
