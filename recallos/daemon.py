"""Background capture: one thread watches the screen, another reads and indexes captures."""

import hashlib
import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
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
HISTORY_LIMIT = 70  # a page that is not in the history by then may be a private one
SPARSE_TEXT = 400   # characters; below this, "auto" asks the vision model. Tabs, menus and a
                    # taskbar alone can be 200 to 300.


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

@dataclass
class Shot:
    """A picture of all monitors together."""
    image: Image.Image
    origin: tuple[int, int]  # screen position of its top left corner
    # Each monitor as (left, top, right, bottom, display scaling), in pixels of the image.
    areas: list[tuple[int, int, int, int, float]]


def grab() -> Shot:
    with getattr(mss, "MSS", mss.mss)() as screen:
        whole, *monitors = screen.monitors  # the first entry is all monitors together
        shot = screen.grab(whole)
        image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    ratio = image.width / whole["width"]  # above 1 on high-density Macs
    areas = []
    for m in monitors:
        x, y = m["left"] - whole["left"], m["top"] - whole["top"]
        box = [round(v * ratio) for v in (x, y, x + m["width"], y + m["height"])]
        scale = context.monitor_scale(m["left"], m["top"])
        if scale is None:  # not told: guess from the size
            scale = ratio if ratio > 1 else 1.0 if m["width"] <= 2000 else 2.0
        if (*box, scale) not in areas:  # mirrored monitors are listed twice
            areas.append((*box, scale))
    return Shot(image, (whole["left"], whole["top"]),
                areas or [(0, 0, *image.size, 1.0 if image.width <= 2000 else 2.0)])


def front_area(shot: Shot, frame) -> tuple | None:
    """The active window as an area of the picture, with the scaling of the monitor it is on."""
    if frame is None:
        return None
    x, y = shot.origin
    box = (max(frame[0] - x, 0), max(frame[1] - y, 0),
           min(frame[2] - x, shot.image.width), min(frame[3] - y, shot.image.height))
    if box[0] >= box[2] or box[1] >= box[3]:
        return None

    def overlap(area) -> int:
        return (max(min(area[2], box[2]) - max(area[0], box[0]), 0)
                * max(min(area[3], box[3]) - max(area[1], box[1]), 0))

    return (*box, max(shot.areas, key=overlap)[4])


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


def thumbnails(image: Image.Image, areas) -> dict:
    """A small grey picture of each monitor, by its place."""
    return {a[:4]: image.crop(a[:4]).convert("L").resize((160, 90), Image.BOX) for a in areas}


def changed_share(old: dict, new: dict) -> float:
    """The changed share of the monitor that changed most; 1 if the monitors are not the same."""
    if old.keys() != new.keys():
        return 1.0
    return max(sum(ImageChops.difference(old[k], new[k]).histogram()[11:]) / (160 * 90)
               for k in new)


class Capturer:
    def __init__(self, cfg, store: Store):
        context.use_real_pixels()
        self.cfg, self.store = cfg, store
        self.last_id = None
        self.last_thumbs = {}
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
        shot, frame = grab(), context.active_frame()
        # The user may have switched to an excluded window while the picture was taken.
        after = context.current()
        if (after.app, after.title) != (ctx.app, ctx.title):
            return None
        if context.hidden_areas(self.cfg) != hidden:
            return None  # a private window appeared or moved meanwhile
        if shot.image.getbbox() is None:
            return None  # all black, as while a monitor is being connected
        front = front_area(shot, frame)
        image = black_out(shot.image, shot.origin, hidden)

        now = time.time()
        thumbs = thumbnails(image, shot.areas)
        window = (ctx.app, ctx.title, ctx.url)
        if (
            self.last_id is not None
            and window == self.last_window
            and now - self.last_ts < GAP + self.cfg.interval
            and changed_share(self.last_thumbs, thumbs) < self.cfg.change_threshold
        ):
            self.last_ts = now
            self.store.touch(self.last_id, now)
            return None

        name = f"{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}-{time.time_ns() % 10**9:09}"
        path = self.cfg.shots / f"{name}.webp"
        # Very wide multi-monitor desktops can exceed WebP's size limit.
        areas = with_digests(
            image, [front, *shot.areas] if front else shot.areas, front is not None)
        if max(image.size) > 16383:
            width = image.width
            image.thumbnail((16383, 16383))
            areas = [(*(v * image.width / width for v in a[:5]), a[5]) for a in areas]
        image.save(path, "WEBP", quality=80, method=2)
        path.chmod(0o600)
        self.last_id = self.store.add_capture(now, path.name, ctx, areas, front is not None)
        self.last_thumbs, self.last_window, self.last_ts = thumbs, window, now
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


def split(image: Image.Image, areas, front_known: bool):
    """The picture of each area, to be read one by one.

    The active window comes first, if it is known, then the monitors without it. In one piece, OCR
    mixes up the lines of windows that overlap, and of monitors with different scaling.
    """
    for number, area in enumerate(areas):
        box = [round(v) for v in area[:4]]
        yield image.crop(box)
        if number == 0 and front_known:
            image = image.copy()
            image.paste((128, 128, 128), box)


def with_digests(image: Image.Image, areas, front_known: bool) -> list:
    """Add a fingerprint of its content to each area, to recognise what did not change."""
    return [(*area, hashlib.blake2b(part.tobytes(), digest_size=16).hexdigest())
            for area, part in zip(areas, split(image, areas, front_known), strict=True)]


def parts(image: Image.Image, row):
    """The areas of a saved screenshot as (picture, scaling, fingerprint or '')."""
    areas = json.loads(row["areas"] or "[]")
    if not areas:  # saved by an older version
        areas = [(0, 0, *image.size, 1.0 if image.width <= 2000 else 2.0)]
    for area, part in zip(areas, split(image, areas, row["front_known"]), strict=True):
        yield part, area[4], area[5] if len(area) > 5 else ""


class Indexer:
    """Turns saved screenshots into searchable text and vectors.

    The database is the queue, so nothing is lost if the daemon stops or Ollama is not running.
    """

    def __init__(self, cfg, store: Store):
        self.cfg, self.store = cfg, store
        self.ollama = Ollama(cfg.ollama_url)
        self.skip: set[int] = set()      # captures whose text could not be read in this run
        self.retry: set[int] = set()     # captures the models failed on; tried again later
        self.known_texts: dict[str, str] = {}  # by fingerprint of the picture
        self.history_wait: dict[int, float] = {}  # when to look for a page again
        self.unchecked: set[int] = set()  # pages that are not in the browser's history yet
        self.checked: set[int] = set()  # pages to keep although they are not in the history
        self.models_wait = 0.0
        self.warned = False
        self.last_error = ""

    def step(self, wait_for_history: bool = True) -> bool:
        """Do one piece of work. Returns False when there is nothing to do right now."""
        self._check_pages(wait_for_history)
        # Reading can be behind for hours of busy use. What has been read is embedded meanwhile;
        # only the slow descriptions wait until all else is done.
        read = self._read_some()
        return self._model_step(describe=not read) or read

    def _next(self, where: str, exclude: set[int], newest_first: bool = False):
        order = "DESC" if newest_first else "ASC"
        rows = self.store.con.execute(
            f"SELECT * FROM captures WHERE {where} ORDER BY id {order} LIMIT ?",
            (len(exclude) + 50,))
        return [r for r in rows if r["id"] not in exclude]

    def _check_pages(self, wait: bool):
        """Find the address of new browser pages, and discard those that may be private.

        This comes before reading any text, so that a private page never waits in a long queue.
        """
        self.unchecked.clear()
        now = time.time()
        for row in self.store.con.execute(
                "SELECT id, ts, app, title, verified FROM captures"
                " WHERE stage = 0 AND url = '' ORDER BY id").fetchall():
            cid, age = row["id"], now - row["ts"]
            if cid in self.checked or not history.is_browser(row["app"]):
                continue
            if wait and (age < HISTORY_DELAY or now < self.history_wait.get(cid, 0)):
                self.unchecked.add(cid)
                continue
            url = history.lookup(row["app"], row["title"], web_app=bool(row["verified"]))
            if wait and not url and age < HISTORY_LIMIT:
                self.history_wait[cid] = now + 10
                self.unchecked.add(cid)
                continue
            self.history_wait.pop(cid, None)
            # An excluded address must be known to be excluded.
            unverified = not url and history.hides_private(row["app"]) and (
                not row["verified"] or bool(self.cfg.exclude_urls))
            if context.url_excluded(url, self.cfg) or (
                unverified and not self.cfg.keep_unverified_pages
            ):
                self.store.delete([cid])
                if unverified and not self.warned:
                    log.info("a browser window that is not in the browser's history was discarded,"
                             " as it may be private (see keep_unverified_pages)")
                    self.warned = True
            elif url:
                self.store.set_url(cid, url, "history")
            else:
                self.checked.add(cid)

    def _read_some(self) -> bool:
        """Read the text of the newest captures: after a busy hour, they matter most."""
        rows = self._next("stage = 0", self.skip | self.unchecked, newest_first=True)
        at_once = 1
        if len(rows) > 5 and ocr.engine(self.cfg.ocr) == "tesseract":  # a program of its own
            at_once = max(1, min(4, (os.cpu_count() or 1) // 3))
        rows = rows[:at_once]
        with ThreadPoolExecutor(at_once) as pool:
            for row, texts in zip(rows, pool.map(self._read, rows), strict=True):
                self._save_text(row, texts)
        return bool(rows)

    def _read(self, row) -> list[str] | Exception:
        try:
            with Image.open(self.cfg.shots / row["shot"]) as image:
                image = image.convert("RGB")
                return [self._read_area(*part) for part in parts(image, row)]
        except (OSError, UnidentifiedImageError, ocr.OcrError) as e:
            return e

    def _save_text(self, row, texts: list[str] | Exception):
        if isinstance(texts, Exception):
            if self.store.get(row["id"]):  # it was not just deleted
                log.error("capture %d could not be read: %s", row["id"], texts)
            self.skip.add(row["id"])
            return
        self.checked.discard(row["id"])
        text = "\n".join(t for t in texts if t)
        url, source = row["url"], row["url_source"]
        # Only a browser's own window has an address bar to read, an installed web app has none.
        if not url and history.is_browser(row["app"]) and history.page_titles(row["title"]) \
                and (url := history.from_text(text)):
            source = "ocr"
        if context.url_excluded(url, self.cfg):
            self.store.delete([row["id"]])
        else:
            self.store.set_text(row["id"], text, url, source, len(texts[0]))

    def _read_area(self, picture: Image.Image, scale: float, digest: str) -> str:
        """The text in one area. Mostly only one window changes, so the rest is read only once."""
        text = self.known_texts.pop(digest, None) if digest else None
        if text is None:
            text = ocr.read(picture, self.cfg.ocr, self.cfg.ocr_language, scale)
        if digest:
            self.known_texts[digest] = text  # the most recently used one is last
            if len(self.known_texts) > 30:
                self.known_texts.pop(next(iter(self.known_texts)), None)
        return text

    def _model_step(self, describe: bool = True) -> bool:
        if time.time() < self.models_wait:
            return False
        row = None
        try:
            # Text first: a description can take a minute without a graphics card, and must not
            # hold up the search for everything else.
            if self.store.has_vec and (
                rows := self._next("stage = 1", self.retry, newest_first=True)
            ):
                made_with = self.store.meta("embed_model")
                if made_with not in (None, self.cfg.embed_model):
                    raise OllamaError(
                        f"index was made with {made_with}, not {self.cfg.embed_model};"
                        " run `recallos reindex`")
                row = rows[0]
                self._embed(row)
                self.last_error = ""
                return True
            if not describe:
                return False
            if self.cfg.vision != "off" and self.cfg.vision_model:
                sparse = "" if self.cfg.vision == "always" else \
                    " AND CASE front_known WHEN 1 THEN front_chars ELSE length(text) END" \
                    f" < {SPARSE_TEXT}"
                rows = self._next(f"stage > 0 AND vision_done = 0{sparse}", self.retry)
                if rows and self.cfg.vision_model not in self.ollama.models():
                    self.models_wait = time.time() + 60
                elif rows:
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
            image = next(parts(image, row))[0].convert("RGB")  # the active window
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
    """Delete what is older than, or takes more space than, the settings allow."""
    count = 0
    if cfg.retention_days > 0:
        limit = time.time() - cfg.retention_days * 86400
        count += store.delete([r[0] for r in store.con.execute(
            "SELECT id FROM captures WHERE last_ts < ?", (limit,))])
    if cfg.max_screenshots_gb > 0:
        count += store.delete(store.oldest_beyond(cfg.max_screenshots_gb * 1e9))
    return count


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
        store = indexer = None
        next_prune = next_sweep = 0.0
        while not stop.is_set():
            try:
                if indexer is None:
                    store = Store(cfg.db_path, cfg.shots)
                    indexer = Indexer(cfg, store)
                if time.time() >= next_prune:
                    prune(cfg, store)
                    next_prune = time.time() + 1800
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
        if store:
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
