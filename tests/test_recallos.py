import os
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
])
def test_time_phrases(query, start, end, rest):
    got = timeparse.extract(query, NOW)
    want = [datetime.strptime(t, "%Y-%m-%d %H").timestamp() for t in (start, end)]
    assert (list(got[:2]), got[2]) == (want, rest)


@pytest.mark.parametrize("query", ["how may I help", "february 31", "week planner", "mondays"])
def test_no_time_phrase(query):
    assert timeparse.extract(query, NOW) == (None, None, query)


# --- storage and search ---

def test_semantic_respects_time_and_deletes(store, cfg):
    old = add(store, "audio", 1000, [1.0, 0.0])
    new = add(store, "cooking", 5000, [0.0, 1.0])
    assert [i for i, _ in store.semantic([1.0, 0.1], 5)] == [old, new]
    assert [i for i, _ in store.semantic([1.0, 0.1], 5, start=4000)] == [new]
    shot = store.shots / store.get(old)["shot"]
    assert store.delete([old]) == 1
    assert not shot.exists()
    assert [i for i, _ in store.semantic([1.0, 0.1], 5)] == [new]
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
    indexer._read_one(False)
    assert seen == [(200, 200), (320, 360), (320, 360)]
    screen["image"] = screen["image"].copy()
    screen["image"].paste((255, 255, 255), (30, 30, 200, 200))  # inside the active window
    second = capturer.tick()
    indexer._read_one(False)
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
    monkeypatch.setattr(history, "lookup", lambda *a: "https://mybank.com/")
    assert daemon.Indexer(cfg, store).step()
    assert store.get(cid) is None and not (cfg.shots / "a.webp").exists()


def test_incognito_window_is_discarded_unread(cfg, store, monkeypatch):
    # On Linux an incognito Chrome window has the same title as a normal one.
    monkeypatch.setattr(history, "lookup", lambda *a: "")
    monkeypatch.setattr(daemon.ocr, "read", lambda *a: pytest.fail("must not be read"))
    Image.new("RGB", (8, 8)).save(cfg.shots / "a.webp")
    cid = store.add_capture(1.0, "a.webp", Context(app="chrome", title="B - Google Chrome"))
    assert daemon.Indexer(cfg, store).step()
    assert store.get(cid) is None and not (cfg.shots / "a.webp").exists()


def test_page_that_reaches_the_history_late_is_kept(cfg, store, monkeypatch):
    now, answers = [1000.0], iter(["", "", "https://a.example/"])
    monkeypatch.setattr(daemon.time, "time", lambda: now[0])
    monkeypatch.setattr(history, "lookup", lambda *a: next(answers))
    monkeypatch.setattr(daemon.ocr, "read", lambda *a: "text")
    Image.new("RGB", (8, 8)).save(cfg.shots / "a.webp")
    cid = store.add_capture(1000.0, "a.webp", Context(app="chrome", title="B - Google Chrome"))
    indexer = daemon.Indexer(cfg, store)
    for now[0], done in ((1010, False), (1021, False), (1025, False), (1032, False), (1043, True)):
        assert indexer._read_one(True) is done
    assert store.get(cid)["url"] == "https://a.example/"


def test_page_that_is_never_in_the_history_is_deleted(cfg, store, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(daemon.time, "time", lambda: now[0])
    monkeypatch.setattr(history, "lookup", lambda *a: "")
    Image.new("RGB", (8, 8)).save(cfg.shots / "a.webp")
    cid = store.add_capture(1000.0, "a.webp", Context(app="chrome", title="B - Google Chrome"))
    indexer = daemon.Indexer(cfg, store)
    now[0] = 1030
    assert not indexer._read_one(True) and store.get(cid)
    now[0] = 1071
    assert indexer._read_one(True) and store.get(cid) is None


def test_black_picture_is_not_saved(cfg, store, screen):
    screen["image"] = Image.new("RGB", (640, 360))
    assert daemon.Capturer(cfg, store).tick() is None


def test_one_failing_capture_does_not_block_the_rest(cfg, store, monkeypatch):
    cfg.vision = "off"
    bad, good = add(store, "bad"), add(store, "good")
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


@pytest.mark.parametrize("name, private", [
    ("Page - Google Chrome (Incognito)", True),
    ("Page - Microsoft Edge (InPrivate)", True),
    ("Seite - Google Chrome (Inkognito)", True),
    ("Google Chrome\uff08\u30b7\u30fc\u30af\u30ec\u30c3\u30c8\uff09", True),
    ("Page - Google Chrome", False),
    ("What is (incognito) mode? - Google Chrome", False),
    ("Google Chrome (guide) - Google Chrome", False),
    ("Page - Google Chrome - Max (Work)", False),
    ("", False),
])
def test_private_name(name, private):
    assert windows_private.name_is_private(name) is private


def test_unclear_name():
    assert windows_private.name_is_unclear("127.0.0.1:8123 says")
    assert not windows_private.name_is_unclear("Page - Google Chrome")
    assert not windows_private.name_is_unclear("")  # not told: the history check remains
    assert windows_private.is_unclear(0, "", False)


# --- URLs ---

def test_history_lookup(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(history.sys, "platform", "linux")
    profile = tmp_path / "google-chrome" / "Default"
    profile.mkdir(parents=True)
    with sqlite3.connect(profile / "History") as con:
        con.execute("CREATE TABLE urls (url, title, last_visit_time)")
        con.executemany("INSERT INTO urls VALUES (?,?,?)", [
            ("https://old.example/", "Docs - Intro", 1),
            ("https://new.example/", "Docs - Intro", 2),
            ("https://wrong.example/", "Docs", 3)])
    con.close()
    assert history.lookup("chrome", "Docs - Intro - Google Chrome") == "https://new.example/"
    assert history.lookup("chrome", "Other - Google Chrome") == ""


def test_page_titles():
    assert history.page_titles("A - B - Google Chrome") == ["A - B", "A"]
    assert "Page" in history.page_titles("Page and 3 more pages - Personal - Microsoft\u200b Edge")
    assert history.page_titles("Page — Mozilla Firefox") == ["Page"]


def test_url_from_text():
    assert history.from_text("File Edit\n< > github.com/a/b x") == "https://github.com/a/b"
    assert history.from_text("nothing here. ok") == ""


# --- opening and answering ---

def test_open_shows_folder_for_scripts(cfg, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(opener, "_system_open", opened.append)
    row = {"url": "", "url_source": "", "app_path": "", "shot": "s.webp"}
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


def test_forget_command(cfg, store, monkeypatch):
    monkeypatch.setenv("RECALLOS_HOME", str(cfg.home))
    a, b = add(store, "a", time.time()), add(store, "b", 1000)
    assert cli.main(["forget", "--last", "1h", "-y"]) == 0
    assert (store.get(a), store.get(b)["id"]) == (None, b)
    assert cli.main(["forget", str(b), "-y"]) == 0
    assert store.select_ids() == []
    with pytest.raises(SystemExit):
        cli.main(["forget"])
