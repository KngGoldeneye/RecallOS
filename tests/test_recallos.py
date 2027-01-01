import dataclasses
import os
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from recallos import (
    cli,
    config,
    context,
    daemon,
    history,
    launch,
    ocr,
    opener,
    rag,
    search,
    timeparse,
    windows_private,
)
from recallos.context import Context
from recallos.db import Store
from recallos.ollama import OllamaError

NOW = datetime(2026, 12, 24, 15, 0)  # a Thursday


@pytest.fixture
def cfg(tmp_path):
    return config.load(tmp_path / "home")


@pytest.fixture
def store(cfg):
    s = Store(cfg.db_path, cfg.shots)
    yield s
    s.close()


def add(store, text, ts=1000.0, vector=None, **ctx):
    name = f"{time.time_ns()}.webp"
    Image.new("RGB", (8, 8)).save(store.shots / name)
    cid = store.add_capture(ts, name, Context(**{"app": "app", "title": text[:20], **ctx}))
    store.set_text(cid, text, ctx.get("url", ""), "")
    if vector:
        store.set_embeddings(cid, "nomic-embed-text", [text], [vector])
    return cid


# --- time phrases ---

@pytest.mark.parametrize("query, start, end, rest", [
    ("what repo on Tuesday about audio", "2026-12-22 00", "2026-12-23 00", "what repo about audio"),
    ("notes from last thursday", "2026-12-17 00", "2026-12-18 00", "notes from"),
    ("Yesterday morning email", "2026-12-23 05", "2026-12-23 12", "email"),
    ("last night", "2026-12-23 18", "2026-12-24 05", ""),
    ("bug 3 days ago", "2026-12-21 00", "2026-12-22 00", "bug"),
    ("chart last week", "2026-12-14 00", "2026-12-21 00", "chart"),
    ("in the last 2 hours", "2026-12-24 13", "2026-12-24 15", ""),
    ("last month", "2026-11-01 00", "2026-12-01 00", ""),
    ("report in December", "2026-12-01 00", "2027-01-01 00", "report"),
    ("on December 25", "2025-12-25 00", "2025-12-26 00", ""),
    ("3rd of June 2024 trip", "2024-06-03 00", "2024-06-04 00", "trip"),
    ("log 2026-12-01", "2026-12-01 00", "2026-12-02 00", "log"),
    ("on tue", "2026-12-22 00", "2026-12-23 00", ""),
    ("dec 3 invoice", "2026-12-03 00", "2026-12-04 00", "invoice"),
    ("last 3 hours", "2026-12-24 12", "2026-12-24 15", ""),
    ("page around 3pm yesterday", "2026-12-23 14", "2026-12-23 16", "page"),
    ("Yesterday around 14:00 page", "2026-12-23 13", "2026-12-23 15", "page"),
    ("yesterday at 3 page", "2026-12-23 00", "2026-12-24 00", "at 3 page"),
    ("notes since monday", "2026-12-21 00", "2026-12-24 15", "notes"),
    ("last weekend", "2026-12-19 00", "2026-12-21 00", ""),
    ("last year", "2025-01-01 00", "2026-01-01 00", ""),
    ("on the 31st", "2026-10-31 00", "2026-11-01 00", ""),
])
def test_time_phrases(query, start, end, rest):
    got = timeparse.extract(query, NOW)
    want = [datetime.strptime(t, "%Y-%m-%d %H").timestamp() for t in (start, end)]
    assert (list(got[:2]), got[2]) == (want, rest)


@pytest.mark.parametrize("query", ["how may I help", "february 31", "week planner", "mondays",
                                   "sat down", "sun protection", "weekend plans", "may I",
                                   "on the 45th"])
def test_no_time_phrase(query):
    assert timeparse.extract(query, NOW) == (None, None, query)


# --- storage and search ---

def test_semantic_respects_time_and_deletes(store, cfg):
    old = add(store, "audio", 1000, [1.0, 0.0])
    new = add(store, "cooking", 5000, [0.0, 1.0])
    assert [i for i, *_ in store.semantic([1.0, 0.1], 5)] == [old, new]
    assert [i for i, *_ in store.semantic([1.0, 0.1], 5, start=4000)] == [new]
    shot = store.shots / store.get(old)["shot"]
    assert store.delete([old]) == 1
    assert not shot.exists()
    assert [i for i, *_ in store.semantic([1.0, 0.1], 5)] == [new]
    assert store.keyword(["audio"], 5) == []


def test_deleted_text_is_gone_from_disk(store, cfg):
    cid = add(store, "zebrapassphrase " * 3, vector=[1.0, 0.0])
    store.delete([cid])
    store.close()
    assert all(b"zebrapass" not in f.read_bytes() for f in cfg.home.rglob("*") if f.is_file())


def test_long_lasting_capture_is_found_by_overlap(store):
    cid = add(store, "dashboard", 1000)
    store.touch(cid, 9000)
    assert store.select_ids(start=5000, end=6000) == [cid]


def test_embedding_a_forgotten_capture_is_ignored(store):
    cid = add(store, "x")
    store.delete([cid])
    store.set_embeddings(cid, "m", ["x"], [[1.0, 0.0]])
    assert store.con.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0


def test_search_falls_back_to_keywords_and_merges_same_page(store, cfg):
    cfg.ollama_url = "http://127.0.0.1:9"  # nothing listens here
    add(store, "audio processing library", url="https://github.com/x/y")
    add(store, "audio processing readme", url="https://github.com/x/y")
    add(store, "a pasta recipe")
    add(store, "vectors", vector=[1.0, 0.0])
    r = search.search(cfg, store, 'what was that "audio" repo* about processing?')
    assert [h.url for h in r.hits] == ["https://github.com/x/y"]
    assert "keyword search only" in r.note


def test_search_skips_a_half_loaded_page(store, cfg):
    cfg.ollama_url = "http://127.0.0.1:9"
    page = {"url": "https://a.example/", "title": "Trip"}
    add(store, "trip", **page)
    full = add(store, "trip to Lisbon from gate B12, seat 21A, and much more text here", **page)
    assert [h.id for h in search.search(cfg, store, "trip").hits] == [full]


@pytest.mark.parametrize("installed, engine", [("tesseract.exe", "tesseract"), (None, "windows")])
def test_windows_prefers_tesseract(monkeypatch, installed, engine):
    monkeypatch.setattr(ocr.sys, "platform", "win32")
    monkeypatch.setattr(ocr, "tesseract_path", lambda: installed)
    monkeypatch.setattr(ocr, "_windows_engine", lambda: None)
    assert ocr.engine("auto") == engine


def test_reset_embeddings_allows_another_dimension(store):
    cid = add(store, "x", vector=[1.0, 0.0])
    store.reset_embeddings()
    assert store.get(cid)["stage"] == 1
    store.set_embeddings(cid, "other", ["x"], [[1.0, 0.0, 0.0]])
    assert store.semantic([1.0, 0.0, 0.0], 1)[0][0] == cid


# --- capture ---

@pytest.fixture
def screen(monkeypatch):
    state = {"ctx": Context(app="editor", title="a"), "image": Image.new("RGB", (640, 360), "navy"),
             "areas": [(0, 0, 640, 360, 1.0)]}
    monkeypatch.setattr(context, "current", lambda: state["ctx"])
    monkeypatch.setattr(daemon, "grab", lambda: daemon.Shot(
        state["image"], (0, 0), list(state["areas"])))
    return state


def test_capture_only_on_change(cfg, store, screen):
    c = daemon.Capturer(cfg, store)
    first = c.tick()
    assert first and c.tick() is None
    assert store.get(first)["last_ts"] > store.get(first)["ts"]
    screen["image"] = Image.new("RGB", (640, 360), "white")
    assert c.tick() == first + 1
    screen["ctx"] = Context(app="editor", title="b")
    assert c.tick() == first + 2


@pytest.mark.parametrize("ctx", [
    Context(),
    Context(app="1Password", title="Vault"),
    Context(app="chrome", title="New Tab - Google Chrome (Incognito)"),
    Context(app="Google Chrome", title="x", private=True),
    Context(app="Safari", title="x", url="https://www.MyBank.com/a"),
])
def test_private_windows_are_not_saved(cfg, store, screen, ctx):
    cfg.exclude_urls = ["mybank.com"]
    screen["ctx"] = ctx
    assert daemon.Capturer(cfg, store).tick() is None
    assert list(cfg.shots.iterdir()) == []


def test_small_change_on_one_of_several_monitors(cfg, store, screen):
    screen["image"] = Image.new("RGB", (4 * 640, 360), "navy")
    screen["areas"] = [(i * 640, 0, (i + 1) * 640, 360, 1.0) for i in range(4)]
    c = daemon.Capturer(cfg, store)
    assert c.tick() and not c.tick()
    # 0.7% of the last monitor, which is less than 0.2% of the whole desktop.
    screen["image"] = screen["image"].copy()
    screen["image"].paste((255, 255, 255), (2000, 100, 2080, 120))
    assert c.tick()
    screen["areas"] = screen["areas"][:3]  # a monitor was unplugged
    assert c.tick()


def test_active_window_gets_the_scaling_of_its_monitor():
    left, right = (0, 0, 100, 100, 1.0), (100, 0, 300, 150, 1.5)
    shot = daemon.Shot(Image.new("RGB", (300, 150)), (-100, 0), [left, right])
    assert daemon.front_area(shot, (-20, 10, 150, 90)) == (80, 10, 250, 90, 1.5)
    assert daemon.front_area(shot, (-120, -10, 5, 90)) == (0, 0, 105, 90, 1.0)  # partly outside
    assert daemon.front_area(shot, (900, 0, 950, 50)) is None
    assert daemon.front_area(shot, None) is None


def test_window_and_monitors_are_read_one_by_one(cfg, store, monkeypatch):
    image = Image.new("RGB", (300, 100))
    image.paste((255, 255, 255), (100, 0, 300, 100))
    image.save(cfg.shots / "a.png")
    cid = store.add_capture(1.0, "a.png", Context(app="x", title="t"),
                            [(100, 0, 200, 100, 1.5), (100, 0, 300, 100, 1.5),
                             (0, 0, 100, 100, 1.0)], True)
    seen = []
    monkeypatch.setattr(daemon.ocr, "read", lambda im, engine, language, scale:
                        seen.append((im.size, im.getpixel((5, 5))[0], scale)) or f"at {scale}")
    daemon.Indexer(cfg, store).step()
    # The window itself, its monitor with the window painted over, and the other monitor.
    assert seen == [((100, 100), 255, 1.5), ((200, 100), 128, 1.5), ((100, 100), 0, 1.0)]
    row = store.get(cid)
    assert (row["text"], row["front_chars"]) == ("at 1.5\nat 1.5\nat 1.0", 6)


def test_unchanged_areas_are_read_only_once(cfg, store, screen, monkeypatch):
    screen["areas"] = [(0, 0, 320, 360, 1.0), (320, 0, 640, 360, 1.0)]
    screen["image"] = Image.effect_noise((640, 360), 50).convert("RGB")
    monkeypatch.setattr(context, "active_frame", lambda: (20, 20, 220, 220))
    seen = []
    monkeypatch.setattr(daemon.ocr, "read", lambda im, *a: seen.append(im.size) or str(im.size))
    capturer, indexer = daemon.Capturer(cfg, store), daemon.Indexer(cfg, store)
    first = capturer.tick()
    indexer._read_some()
    assert seen == [(200, 200), (320, 360), (320, 360)]
    screen["image"] = screen["image"].copy()
    screen["image"].paste((255, 255, 255), (30, 30, 200, 200))  # inside the active window
    second = capturer.tick()
    indexer._read_some()
    assert seen[3:] == [(200, 200)]
    assert store.get(first)["text"] == store.get(second)["text"]


def test_picture_beside_a_full_window_is_described(cfg, store, monkeypatch):
    for front_known in (True, False):
        name = f"{front_known}.png"
        Image.new("RGB", (20, 10)).save(cfg.shots / name)
        cid = store.add_capture(1.0, name, Context(app="x", title=name), [], front_known)
        store.set_text(cid, "x" * 5000, "", "", 10)
        store.set_embeddings(cid, cfg.embed_model, ["x"], [[1.0]])
    indexer = daemon.Indexer(cfg, store)
    monkeypatch.setattr(indexer.ollama, "models", lambda: {cfg.vision_model})
    monkeypatch.setattr(indexer.ollama, "describe", lambda *a: "")
    while indexer.step():
        pass
    assert [r[0] for r in store.con.execute("SELECT vision_done FROM captures")] == [1, 0]


@pytest.mark.parametrize("scale, size", [(1, (200, 100)), (1.25, (160, 80)), (2, (100, 50)),
                                         (3, (100, 50))])
def test_enlarge_by_scaling(scale, size):
    assert ocr._enlarge(Image.new("L", (100, 50)), scale).size == size


def test_database_from_first_version_is_upgraded(cfg):
    with sqlite3.connect(cfg.db_path) as con:
        con.execute("CREATE TABLE captures (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
                    " last_ts REAL NOT NULL, app TEXT NOT NULL DEFAULT '',"
                    " title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',"
                    " url_source TEXT NOT NULL DEFAULT '', file_path TEXT NOT NULL DEFAULT '',"
                    " app_path TEXT NOT NULL DEFAULT '', shot TEXT NOT NULL,"
                    " text TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '',"
                    " stage INTEGER NOT NULL DEFAULT 0, vision_done INTEGER NOT NULL DEFAULT 0)")
        con.execute("INSERT INTO captures (ts, last_ts, shot) VALUES (1, 1, 'a.webp')")
    con.close()
    for _ in range(2):
        store = Store(cfg.db_path, cfg.shots)
        row = store.get(1)
        store.close()
    size = [p.size for p, _, _ in daemon.parts(Image.new("RGB", (30, 20)), row)]
    assert size == [(30, 20)]


def test_black_out_private_windows_around_the_active_one():
    white = Image.new("RGB", (100, 100), "white")
    # The second monitor is left of the main one, so the picture starts at -50.
    out = daemon.black_out(white, (-50, 0), [
        ((-50, 0, 10, 100), True), ((0, 0, 50, 50), False), ((40, 40, 500, 500), True)])
    dark = {p: out.getpixel(p) == (0, 0, 0) for p in [(10, 10), (55, 10), (55, 80), (95, 45)]}
    assert dark == {(10, 10): True, (55, 10): False, (55, 80): True, (95, 45): True}
    assert out.getpixel((80, 80)) == (255, 255, 255)


@pytest.mark.parametrize("app, title, hide", [
    ("chrome.exe", "Page - Google Chrome", True),  # might be incognito
    ("firefox.exe", "Page \u2014 Mozilla Firefox Private Browsing", True),
    ("firefox.exe", "Page \u2014 Mozilla Firefox", False),
    ("1Password.exe", "", True),
    ("firefox.exe", "", True),
    ("notepad.exe", "a.txt - Notepad", False),
])
def test_background_windows_to_hide(cfg, app, title, hide):
    assert context._hide_in_background(Context(app=app, title=title), cfg) is hide


def test_normal_browser_window_in_background(cfg):
    page = Context(app="chrome.exe", title="Page - Google Chrome", normal=True)
    assert not context._hide_in_background(page, cfg)
    cfg.exclude_urls = ["mybank.com"]  # the address of a background window is not known
    assert context._hide_in_background(page, cfg)


def test_built_in_exclusions_stay_when_the_user_adds_some(cfg):
    cfg.exclude_apps, cfg.exclude_titles = ["signal"], ["payroll"]
    for ctx in (Context(app="KeePassXC.exe", title="x"), Context(app="Signal.exe", title="x"),
                Context(app="excel", title="Payroll 2026"), Context(app="x", title="y (Incognito)"),
                Context(app="chrome", title="x", unclear=True)):
        assert context.excluded(ctx, cfg)
    assert not context.excluded(Context(app="excel", title="Budget"), cfg)


def test_switch_to_private_window_during_capture(cfg, store, screen, monkeypatch):
    windows = iter([Context(app="editor", title="a"), Context(app="1Password")])
    monkeypatch.setattr(context, "current", lambda: next(windows))
    assert daemon.Capturer(cfg, store).tick() is None


def test_pause(cfg, store, screen):
    (cfg.home / "paused").write_text("")
    assert daemon.Capturer(cfg, store).tick() is None
    (cfg.home / "paused").write_text(str(time.time() - 1))
    assert daemon.Capturer(cfg, store).tick()


def test_lock(cfg):
    lock = daemon.Lock(cfg.home)
    assert lock.acquire() and daemon.is_running(cfg.home)
    lock.release()
    assert not daemon.is_running(cfg.home)


def test_excluded_url_found_later_deletes_capture(cfg, store, monkeypatch):
    cfg.exclude_urls = ["mybank.com"]
    Image.new("RGB", (8, 8)).save(cfg.shots / "a.webp")
    cid = store.add_capture(1.0, "a.webp", Context(app="chrome", title="B - Google Chrome"))
    monkeypatch.setattr(daemon.ocr, "read", lambda *a: "text")
    monkeypatch.setattr(history, "lookup", lambda *a, **k: "https://mybank.com/")
    daemon.Indexer(cfg, store).step(wait_for_history=False)
    assert store.get(cid) is None and not (cfg.shots / "a.webp").exists()


def test_incognito_window_is_discarded_unread(cfg, store, monkeypatch):
    # On Linux an incognito Chrome window has the same title as a normal one.
    monkeypatch.setattr(history, "lookup", lambda *a, **k: "")
    monkeypatch.setattr(daemon.ocr, "read", lambda *a: pytest.fail("must not be read"))
    Image.new("RGB", (8, 8)).save(cfg.shots / "a.webp")
    cid = store.add_capture(1.0, "a.webp", Context(app="chrome", title="B - Google Chrome"))
    daemon.Indexer(cfg, store).step(wait_for_history=False)
    assert store.get(cid) is None and not (cfg.shots / "a.webp").exists()


@pytest.fixture
def page(cfg, store, monkeypatch):
    """A new Chrome window. Set page["now"] and page["url"] (what the history says)."""
    state = {"now": 1000.0, "url": ""}
    monkeypatch.setattr(daemon.time, "time", lambda: state["now"])
    monkeypatch.setattr(history, "lookup", lambda *a, **k: state["url"])
    monkeypatch.setattr(daemon.ocr, "read", lambda *a: "text")

    def add_page(**ctx):
        name = f"{time.time_ns()}.webp"
        Image.new("RGB", (8, 8)).save(cfg.shots / name)
        return store.add_capture(1000.0, name, Context(
            **{"app": "chrome", "title": "B - Google Chrome", **ctx}))

    state["add"], state["indexer"] = add_page, daemon.Indexer(cfg, store)
    state["indexer"].models_wait = 1e12
    return state


def test_page_that_reaches_the_history_late_is_kept(store, page):
    cid = page["add"]()
    for page["now"] in (1010, 1021, 1025, 1032):
        assert not page["indexer"].step()
    page["now"], page["url"] = 1043, "https://a.example/"
    assert page["indexer"].step()
    assert (store.get(cid)["url"], store.get(cid)["text"]) == ("https://a.example/", "text")


def test_page_that_is_never_in_the_history_is_deleted(store, page):
    cid = page["add"]()
    page["now"] = 1030
    assert not page["indexer"].step() and store.get(cid)
    page["now"] = 1071
    page["indexer"].step()
    assert store.get(cid) is None


def test_page_that_the_browser_calls_normal_is_kept_without_history(cfg, store, page):
    cid, web_app = page["add"](normal=True), page["add"](normal=True, title="Mail")
    page["now"] = 1071
    while page["indexer"].step():
        pass
    assert store.get(cid)["text"] == store.get(web_app)["text"] == "text"
    cfg.exclude_urls = ["mybank.com"]  # then an unknown address is a reason to discard
    cid = page["add"](normal=True)
    page["indexer"].step()
    assert store.get(cid) is None


def test_waiting_page_does_not_hold_up_others_and_the_newest_is_read_first(store, page):
    waiting = page["add"]()
    first, second = page["add"](app="x"), page["add"](app="x")
    page["now"] = 1005
    assert page["indexer"].step()
    assert [store.get(i)["stage"] for i in (waiting, first, second)] == [0, 0, 1]
    assert page["indexer"].step() and not page["indexer"].step()
    assert [store.get(i)["stage"] for i in (waiting, first, second)] == [0, 1, 1]


def test_embedding_goes_on_while_reading_is_behind(cfg, store, monkeypatch):
    monkeypatch.setattr(daemon.os, "cpu_count", lambda: 12)
    monkeypatch.setattr(daemon.ocr, "engine", lambda choice: "tesseract")
    monkeypatch.setattr(daemon.ocr, "read", lambda im, *a: f"text {im.getpixel((0, 0))[0]}")
    ids = []
    for i in range(20):
        Image.new("RGB", (8, 8), (i * 10, 0, 0)).save(cfg.shots / f"{i}.png")
        ids.append(store.add_capture(1.0, f"{i}.png", Context(app="x", title="t")))
    (cfg.shots / "19.png").write_text("broken")
    indexer = daemon.Indexer(cfg, store)
    monkeypatch.setattr(indexer.ollama, "embed", lambda m, texts, query=False: [[1.0]] * len(texts))
    monkeypatch.setattr(indexer.ollama, "describe", lambda *a: pytest.fail("too early"))
    assert indexer.step()
    # The newest four at once. One is broken, and one of the others is embedded already.
    assert [store.get(i)["stage"] for i in ids] == [0] * 16 + [1, 1, 2, 0]
    assert store.get(ids[17])["text"] == "text 170"


def test_oldest_captures_go_when_space_runs_out(cfg, store):
    ids = [add(store, f"t{i}", time.time() - 100 + i) for i in range(5)]
    for i in ids:
        (cfg.shots / store.get(i)["shot"]).write_bytes(b"x" * 1000)
    cfg.max_screenshots_gb = 2500 / 1e9
    assert daemon.prune(cfg, store) == 3
    assert store.select_ids() == ids[3:]
    cfg.max_screenshots_gb = 0
    assert daemon.prune(cfg, store) == 0


def test_black_picture_is_not_saved(cfg, store, screen):
    screen["image"] = Image.new("RGB", (640, 360))
    assert daemon.Capturer(cfg, store).tick() is None


def test_one_failing_capture_does_not_block_the_rest(cfg, store, monkeypatch):
    cfg.vision = "off"
    good, bad = add(store, "good"), add(store, "bad")
    indexer = daemon.Indexer(cfg, store)

    def embed(model, texts, query=False):
        if "bad" in texts[0]:
            raise OllamaError("boom")
        return [[1.0, 0.0]] * len(texts)

    monkeypatch.setattr(indexer.ollama, "embed", embed)
    assert not indexer.step()
    indexer.models_wait = 0
    assert indexer.step()
    assert (store.get(bad)["stage"], store.get(good)["stage"]) == (1, 2)


def test_text_is_embedded_before_pictures_are_described(cfg, store, monkeypatch):
    for text in ("one", "two"):
        add(store, text)
    indexer, calls = daemon.Indexer(cfg, store), []
    monkeypatch.setattr(indexer.ollama, "models", lambda: {cfg.vision_model})
    monkeypatch.setattr(indexer.ollama, "embed", lambda model, texts, query=False:
                        calls.append("embed") or [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr(indexer.ollama, "describe", lambda *a: calls.append("describe") or "a cat")
    while indexer.step():
        pass
    assert calls == ["embed", "embed", "describe", "embed", "describe", "embed"]
    assert len(store.keyword(["cat"], 5)) == 2


def test_chunks_cover_everything():
    words = [f"w{i}" for i in range(2000)]
    chunks = daemon.chunk(" ".join(words))
    assert set(" ".join(chunks).split()) >= set(words)
    assert max(map(len, chunks)) <= 1000
    assert daemon.chunk("x" * 5000) and daemon.chunk("") == []


def test_locked_screenshot_is_removed_later(cfg, store, monkeypatch):
    cid = add(store, "secret")
    shot = store.shots / store.get(cid)["shot"]
    os.utime(shot, (1, 1))
    real = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    store.delete([cid])
    assert shot.exists() and not store.remove_orphans()
    monkeypatch.setattr(Path, "unlink", real)
    keep = add(store, "keep")
    os.utime(store.shots / store.get(keep)["shot"], (1, 1))
    assert store.remove_orphans()
    assert [f.name for f in cfg.shots.iterdir()] == [store.get(keep)["shot"]]


@pytest.mark.parametrize("title, path, match", [
    ("notes.txt - Notepad", "notes.txt", True),
    ("*notes.txt - Notepad", "notes.txt", True),
    ("report - Word", "report.docx", True),
    ("report.docx  -  Compatibility Mode - Word", "report.docx", True),
    ("app.py - project - Visual Studio Code", "app.py", True),
    ("report final - Word", "report.docx", False),
    ("Inbox - Outlook", "report.docx", False),
])
def test_title_names_file(title, path, match):
    assert context._title_names(title, Path(path)) is match


def test_link_target_ignores_garbage():
    assert context.link_target(b"") == ""
    assert context.link_target(b"\xff" * 100) == ""


@pytest.mark.parametrize("name, title, web_app, verdict", [
    ("Page - Google Chrome (Incognito)", "Page - Google Chrome", False, "private"),
    ("Page - Microsoft Edge (InPrivate)", "Page - [InPrivate] - Edge", False, "private"),
    ("Seite - Google Chrome (Inkognito)", "Seite - Google Chrome", False, "private"),
    ("Google Chrome\uff08\u30b7\u30fc\u30af\u30ec\u30c3\u30c8\uff09", "x", False, "private"),
    ("Page \u200f- Microsoft Edge\u200f (InPrivate)", "x", False, "private"),  # Hebrew
    # Lithuanian
    ("\u201ePage\u2013 \u201eGoogle Chrome\u201c\u201c (Inkognito)", "x", False, "private"),
    ("Page \u2013 \u201eMicrosoft Edge\u201c", "x", False, "normal"),
    ("Page - Google Chrome (Guest)", "Page - Google Chrome", False, "private"),
    ("Page - Google Chrome", "Page - Google Chrome", False, "normal"),
    ("Page - Microsoft Edge", "Page and 2 more pages - Work - Edge", False, "normal"),
    ("What is (incognito) mode? - Google Chrome", "x", False, "normal"),
    ("Google Chrome (guide) - Google Chrome", "x", False, "normal"),
    ("Page - Google Chrome - Max (Work)", "Page - Google Chrome", False, ""),
    ("", "Page - Google Chrome", False, ""),
    ("127.0.0.1:8123 says", "Page - Google Chrome", False, "unclear"),
    ("Mail", "Mail", True, "normal"),
    ("Mail (3)", "Mail (3)", True, "normal"),
    ("Mail (Incognito)", "Mail", True, "private"),
    ("mail.example says", "Mail", True, "unclear"),
])
def test_what_the_name_says_about_privacy(name, title, web_app, verdict):
    assert windows_private.judge_name(name, title, web_app) == verdict


# --- URLs ---

def test_history_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(history.sys, "platform", "linux")
    profile = tmp_path / "google-chrome" / "My Profile #1"
    profile.mkdir(parents=True)
    browser = sqlite3.connect(profile / "History", isolation_level=None)
    browser.execute("CREATE TABLE urls (url, title, last_visit_time)")
    browser.executemany("INSERT INTO urls VALUES (?,?,?)", [
        ("https://old.example/", "Docs - Intro", 1),
        ("https://new.example/", "Docs - Intro", 2),
        ("https://wrong.example/", "Docs", 3), ("https://mail.example/", "Mail", 4)])
    browser.execute("PRAGMA locking_mode = EXCLUSIVE")  # as Chrome does while it runs
    browser.execute("BEGIN EXCLUSIVE")
    assert history.lookup("chrome", "Docs - Intro - Google Chrome") == "https://new.example/"
    assert history.lookup("chrome", "Other - Google Chrome") == ""
    assert history.lookup("chrome", "Mail") == ""
    assert history.lookup("chrome", "Mail", web_app=True) == "https://mail.example/"
    browser.execute("COMMIT")
    browser.execute("PRAGMA journal_mode = WAL")  # newer pages are then in a second file
    browser.execute("INSERT INTO urls VALUES ('https://wal.example/', 'Late', 5)")
    assert history.lookup("chrome", "Late - Google Chrome") == "https://wal.example/"
    browser.close()


def test_firefox_history_is_read_rarely(tmp_path, monkeypatch):
    path, copies = tmp_path / "places.sqlite", []
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE moz_places (url, title, last_visit_date)")
        con.executemany("INSERT INTO moz_places VALUES (?,?,?)", [
            ("https://a.example/1", "A", time.time() * 1e6 - 5), ("https://old.example/", "O", 1),
            ("https://a.example/2", "A", time.time() * 1e6)])
    con.close()
    monkeypatch.setattr(history, "_files", lambda *a: [path])
    copy = history._copy
    monkeypatch.setattr(history, "_copy", lambda *a: copies.append(1) or copy(*a))
    assert history.lookup("firefox", "A \u2014 Mozilla Firefox") == "https://a.example/2"
    assert history.lookup("firefox", "O \u2014 Mozilla Firefox") == ""
    assert len(copies) == 1


def test_page_titles():
    assert history.page_titles("A - B - Google Chrome") == ["A - B", "A"]
    assert "Page" in history.page_titles("Page and 3 more pages - Personal - Microsoft\u200b Edge")
    assert history.page_titles("Page — Mozilla Firefox") == ["Page"]
    assert "Page" in history.page_titles("Page: Microsoft Edge")  # Russian
    assert "Page" in history.page_titles("Page\u2013 \u201eGoogle Chrome\u201c")  # Lithuanian
    assert history.page_titles("Chrome tips: speed") == []


def test_url_from_text():
    assert history.from_text("File Edit\n< > github.com/a/b x") == "https://github.com/a/b"
    assert history.from_text("nothing here. ok") == ""


# --- opening and answering ---

def test_open_shows_folder_for_scripts(cfg, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(opener, "_system_open", opened.append)
    row = {"url": "", "url_source": "", "app_path": "", "shot": "s.webp"}
    (cfg.shots / "s.webp").touch()
    script, note = tmp_path / "run.sh", tmp_path / "note.txt"
    script.touch()
    note.touch()
    opener.open_capture(cfg, {**row, "file_path": str(script)})
    opener.open_capture(cfg, {**row, "file_path": str(note)})
    opener.open_capture(cfg, {**row, "file_path": "", "url": "file:///etc/passwd"})
    assert opened == [str(tmp_path), str(note), str(cfg.shots / "s.webp")]


def test_answer_ignores_unknown_sources(store, cfg, monkeypatch):
    cfg.ollama_url = "http://127.0.0.1:9"
    a, b = add(store, "audio one"), add(store, "audio two")
    hits = search.search(cfg, store, "audio").hits
    reply = {"answer": " Yes ", "found": True, "sources": [b, a, 999, b]}
    monkeypatch.setattr(rag.Ollama, "chat_json", lambda *args: reply)
    text, sources = rag.answer(cfg, "q", hits)
    assert (text, [h.id for h in sources]) == ("Yes", [b, a])
    reply["found"] = False
    assert rag.answer(cfg, "q", hits)[1] == []


def test_wrongly_cited_source_is_replaced(store, cfg):
    cfg.ollama_url = "http://127.0.0.1:9"
    trip = add(store, "Booking for Lisbon at 09:35 from Gate B12, seat 21A", title="Booking")
    food = add(store, "Booking tab. Risotto from rice and mushrooms", title="Risotto")
    hits = search.search(cfg, store, "booking").hits
    by_id = {h.id: h for h in hits}

    def ids(text, *cited):
        return [h.id for h in rag.supporting(text, [by_id[i] for i in cited], hits)]

    assert ids("You leave for Lisbon at 09:35 from Gate B12, seat 21A.", food) == [trip]
    assert ids("You leave for Lisbon at 09:35.", food, trip) == [trip]
    assert ids("Risotto with mushrooms, before Lisbon in seat 21A", trip, food) == [trip, food]
    assert ids("Yes, twice.", food) == [food]  # nothing to go by


# --- settings and command line ---

@pytest.mark.parametrize("text", [
    "exclude_app = ['x']", "exclude_apps = 'x'", "ollama_url = 'http://example.com:11434'",
    "interval = 0", "exclude_apps = ['']",
])
def test_bad_settings_are_refused(cfg, text):
    (cfg.home / "config.toml").write_text(text)
    with pytest.raises(SystemExit):
        config.load(cfg.home)


def test_default_file_matches_defaults(cfg):
    assert cfg == config.Config(cfg.home)
    # Its lines are only examples until the # is removed. Then they must say the same.
    path = cfg.home / "config.toml"
    text = re.sub(r"(?m)^#(?=[a-z_]+ = )", "", path.read_text())
    path.write_text("\ufeff" + text, encoding="utf-8")  # some editors add this mark
    assert config.load(cfg.home) == cfg
    assert set(re.findall(r"(?m)^([a-z_]+) = ", text)) == \
        {f.name for f in dataclasses.fields(config.Config)} - {"home"}


def test_unrelated_results_are_dropped():
    found = [(1, "a", 0.33), (2, "b", 0.41), (3, "c", 0.46), (4, "d", 0.7)]
    assert [r[0] for r in search._relevant(found, "nomic-embed-text")] == [1, 2]
    assert search._relevant([(1, "a", 0.55)], "nomic-embed-text") == []
    assert search._relevant([(1, "a", 0.55)], "other") == [(1, "a", 0.55)]


def test_titles_cannot_control_the_terminal(capsys):
    assert cli._clean("a\x1b[2Jb\r\u202ec\nd") == "a [2Jb  c\nd"


def test_commands_to_start_itself(monkeypatch, tmp_path):
    monkeypatch.setattr(launch.sys, "platform", "win32")
    monkeypatch.setattr(launch.sys, "executable", str(tmp_path / "python.exe"))
    assert launch.command("run")[1:] == ["-m", "recallos", "run"]
    assert launch.command("start", console=False)[0] == str(tmp_path / "pythonw.exe")
    monkeypatch.setattr(launch.sys, "frozen", True, raising=False)
    monkeypatch.setattr(launch.sys, "executable", str(tmp_path / "recallosw.exe"))
    assert launch.command("run") == [str(tmp_path / "recallos.exe"), "run"]
    assert launch.command("start", console=False) == [str(tmp_path / "recallosw.exe"), "start"]


def test_welcome_asks_before_recording(cfg, monkeypatch, capsys):
    started = []
    monkeypatch.setattr(cli, "cmd_doctor", lambda *a: 0)
    monkeypatch.setattr(cli, "cmd_start", lambda *a: started.append(1) or 1)
    monkeypatch.setattr("builtins.input", lambda text: "")
    cli.welcome(cfg)
    assert not started
    monkeypatch.setattr("builtins.input", lambda text: "y")
    cli.welcome(cfg)
    assert started


@pytest.fixture
def old_and_new(cfg, store, monkeypatch):
    monkeypatch.setenv("RECALLOS_HOME", str(cfg.home))
    now = time.time()
    ids = [add(store, text, now - days * 86400, [1.0, 0.0], app=app)
           for text, days, app in (("alpha", 40, "chrome"), ("beta", 10, "code"),
                                   ("gamma", 0, "chrome"))]
    unread = store.add_capture(now - 50 * 86400, "unread.webp", Context(app="x", title="t"))
    (cfg.shots / "unread.webp").write_bytes(b"x")
    return ids, unread


def pictures_left(cfg, store, ids):
    left = [bool(store.get(i)["shot"]) for i in ids]
    assert sum(left) == len([f for f in cfg.shots.iterdir() if f.name != "unread.webp"])
    return left


def test_cleanup_keeps_the_text(cfg, store, old_and_new):
    ids, unread = old_and_new
    assert cli.main(["cleanup", "--older-than", "30d", "-y"]) == 0
    assert pictures_left(cfg, store, ids) == [False, True, True]
    assert (cfg.shots / "unread.webp").exists()  # its text would be lost
    assert store.keyword(["alpha"], 5) == [ids[0]]
    assert ids[0] in [i for i, *_ in store.semantic([1.0, 0.0], 5)]
    # Everything else copes with a capture that has no picture.
    with pytest.raises(RuntimeError):
        opener.open_capture(cfg, store.get(ids[0]), screenshot=True)
    assert store.oldest_beyond(0) == [unread, *ids[1:]]
    assert store.remove_orphans() and store.delete([ids[0]]) == 1 and cfg.shots.is_dir()


def test_cleanup_by_app_and_with_text(cfg, store, old_and_new):
    ids, _ = old_and_new
    assert cli.main(["cleanup", "--app", "Chrome", "--older-than", "1w", "--with-text", "-y"]) == 0
    assert store.get(ids[0]) is None and store.get(ids[1]) and store.get(ids[2])
    assert cli.main(["cleanup", "--app", "code", "-y"]) == 0
    assert pictures_left(cfg, store, ids[1:]) == [False, True]


@pytest.mark.parametrize("answers, left", [
    (["2", "y"], [False, False, True]), (["3", "y"], [False, False, False]),
    (["2", "n"], [True] * 3), ([""], [True] * 3), (["9"], [True] * 3), (["x"], [True] * 3),
])
def test_cleanup_asks(cfg, store, old_and_new, monkeypatch, capsys, answers, left):
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda text: next(replies))
    cli.main(["cleanup"])
    assert pictures_left(cfg, store, old_and_new[0]) == left
    out = capsys.readouterr().out
    assert "chrome" in out and "1 more picture(s) are left out" in out


def test_cleaned_picture_is_not_described(cfg, store, old_and_new, monkeypatch):
    cli.main(["cleanup", "--app", "c", "-y"])
    (cfg.shots / "unread.webp").unlink()
    indexer = daemon.Indexer(cfg, store)
    monkeypatch.setattr(indexer.ollama, "models", lambda: {cfg.vision_model})
    monkeypatch.setattr(indexer, "_describe", lambda row: pytest.fail("it has no picture"))
    indexer._model_step()


def test_forget_command(cfg, store, monkeypatch):
    monkeypatch.setenv("RECALLOS_HOME", str(cfg.home))
    a, b = add(store, "a", time.time()), add(store, "b", 1000)
    assert cli.main(["forget", "--last", "1h", "-y"]) == 0
    assert (store.get(a), store.get(b)["id"]) == (None, b)
    assert cli.main(["forget", str(b), "-y"]) == 0
    assert store.select_ids() == []
    with pytest.raises(SystemExit):
        cli.main(["forget"])
