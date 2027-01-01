"""Command line."""

import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime

from . import __version__, autostart, config, daemon, launch, ocr, opener, rag, timeparse
from .db import Store
from .ollama import Ollama, OllamaError
from .search import search


def _store(cfg) -> Store:
    return Store(cfg.db_path, cfg.shots)


def problems(cfg) -> tuple[list[str], list[str]]:
    """(what stops capturing, what only limits it)."""
    fatal, minor = [], []
    if text := ocr.problem(cfg.ocr):
        fatal.append(text)
    if sys.platform == "linux":
        if os.environ.get("XDG_SESSION_TYPE") == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
            fatal.append("Wayland does not allow background screenshots; log in to an X11 session")
        elif not os.environ.get("DISPLAY"):
            fatal.append("no display found (DISPLAY is not set)")
        if not shutil.which("xdotool"):
            fatal.append("xdotool is not installed; it is needed to see which window is active")
    if ocr.engine(cfg.ocr) == "windows":
        minor.append("using Windows' own OCR, which often misreads codes and numbers; for better"
                     " text: winget install UB-Mannheim.TesseractOCR")
    store = _store(cfg)
    if not store.has_vec:
        minor.append("this Python cannot load SQLite extensions: keyword search only"
                     " (python.org, Homebrew and uv builds can)")
    store.close()
    try:
        have = Ollama(cfg.ollama_url).models()
        wanted = [("embed_model", cfg.embed_model), ("chat_model", cfg.chat_model)]
        if cfg.vision != "off" and cfg.vision_model:
            wanted.append(("vision_model", cfg.vision_model))
        minor += [f"{key} is missing: ollama pull {m}" for key, m in wanted if m not in have]
    except OllamaError as e:
        minor.append(str(e))
    return fatal, minor


def cmd_doctor(cfg, args):
    fatal, minor = problems(cfg)
    for text in fatal:
        print(f"ERROR    {text}")
    for text in minor:
        print(f"warning  {text}")
    if not fatal and not minor:
        print("Everything is ready.")
    return 1 if fatal else 0


def cmd_run(cfg, args):
    fatal, _ = problems(cfg)
    if fatal:
        raise SystemExit("Cannot start:\n  " + "\n  ".join(fatal))
    return daemon.run(cfg)


def cmd_start(cfg, args):
    if daemon.is_running(cfg.home):
        print("RecallOS is already running.")
        return 0
    out_path = cfg.home / "start.log"
    options = {"creationflags": 0x08000000 | 0x00000200} if sys.platform == "win32" \
        else {"start_new_session": True}
    with open(out_path, "w") as out:
        process = subprocess.Popen(launch.command("run"), stdout=out,
                                   stderr=out, stdin=subprocess.DEVNULL, **options)
    for _ in range(100):
        time.sleep(0.1)
        if process.poll() is not None:
            print(out_path.read_text().strip(), file=sys.stderr)
            return 1
        if "started" in out_path.read_text():
            print("RecallOS is recording. `recallos pause` or `recallos stop` to stop.")
            for text in problems(cfg)[1]:
                print(f"warning: {text}")
            return 0
    print(f"No sign of life after 10 seconds; see {out_path}", file=sys.stderr)
    return 1


def cmd_stop(cfg, args):
    if not daemon.is_running(cfg.home):
        print("RecallOS is not running.")
        return 0
    (cfg.home / "stop").touch()
    for _ in range(150):
        time.sleep(0.1)
        if not daemon.is_running(cfg.home):
            print("Stopped.")
            return 0
    print("Still stopping; check `recallos status`.", file=sys.stderr)
    return 1


def cmd_autostart(cfg, args):
    if sys.platform != "win32":
        raise SystemExit("autostart is only available on Windows for now.")
    if args.state == "on":
        autostart.enable()
        print("RecallOS will start recording each time you sign in to Windows.")
        if not daemon.is_running(cfg.home):
            print("It is not running now: use `recallos start`.")
    elif args.state == "off":
        autostart.disable()
        print("RecallOS will no longer start when you sign in.")
    else:
        print(f"Start at sign-in: {autostart.state()}")


def _size(number: float) -> str:
    return f"{number / 1e9:.1f} GB" if number >= 1e9 else f"{number / 1e6:.1f} MB"


def cmd_status(cfg, args):
    state = "not running"
    if daemon.is_running(cfg.home):
        state = "paused" if daemon.paused(cfg.home) else "recording"
    store = _store(cfg)
    s = store.stats()
    print(f"State      {state}")
    if sys.platform == "win32":
        print(f"At sign-in {autostart.state()}")
    print(f"Captures   {s['n']}")
    if s["n"]:
        fmt = "%Y-%m-%d %H:%M"
        print(f"Period     {datetime.fromtimestamp(s['first']).strftime(fmt)} to "
              f"{datetime.fromtimestamp(s['last']).strftime(fmt)}")
    print(f"Waiting    {s['unread']} for OCR, {s['unembedded']} for embedding")
    pictures = store.picture_sizes()
    other = sum(f.stat().st_size for f in cfg.home.iterdir() if f.is_file())
    print(f"Disk       {_size(sum(pictures.values()))} in {len(pictures)} pictures,"
          f" {_size(other)} other, in {cfg.home}")


def cmd_pause(cfg, args):
    until = time.time() + timeparse.duration(args.duration) if args.duration else None
    (cfg.home / "paused").write_text(str(until or ""))
    print("Paused" + (f" for {args.duration}." if until else " until `recallos resume`."))


def cmd_resume(cfg, args):
    (cfg.home / "paused").unlink(missing_ok=True)
    print("Resumed." if daemon.is_running(cfg.home) else
          "The pause is over, but RecallOS is not running: use `recallos start`.")


def _clean(text: str) -> str:
    """Without control characters: a web page chooses its title, and could upset the terminal."""
    return "".join(c if c.isprintable() or c == "\n" else " " for c in text)


def _print_hits(hits, excerpt=True):
    for h in hits:
        print(_clean(f"[{h.id}] {h.when}  {h.app}  {h.title}"))
        if h.url:
            print(_clean(f"     {h.url}") + ("  (read by OCR)" if h.url_source == "ocr" else ""))
        if h.file_path:
            print(_clean(f"     {h.file_path}"))
        if excerpt:
            print(_clean(f"     {' '.join(h.excerpt.split())[:160]}"))


def _find(cfg, args, limit):
    store = _store(cfg)
    results = search(cfg, store, " ".join(args.query), limit, args.app)
    if results.start is not None:
        fmt = "%a %Y-%m-%d %H:%M"
        print(f"({datetime.fromtimestamp(results.start).strftime(fmt)} to "
              f"{datetime.fromtimestamp(results.end).strftime(fmt)})", file=sys.stderr)
    if results.note:
        print(f"({results.note})", file=sys.stderr)
    return store, results.hits


def _open(cfg, row, screenshot=False):
    print(f"Opening {opener.open_capture(cfg, row, screenshot)}")


def cmd_search(cfg, args):
    store, hits = _find(cfg, args, args.limit)
    if not hits:
        print("Nothing found.")
        return 1
    _print_hits(hits)
    if args.open:
        _open(cfg, store.get(hits[0].id))


def cmd_ask(cfg, args):
    store, hits = _find(cfg, args, 8)
    if not hits:
        print("Nothing found.")
        return 1
    if sys.stderr and sys.stderr.isatty():
        print("Thinking... (this can take a minute without a graphics card)", file=sys.stderr)
    try:
        text, sources = rag.answer(cfg, " ".join(args.query), hits)
    except OllamaError as e:
        print(f"No answer: {e}\nClosest matches:", file=sys.stderr)
        _print_hits(hits)
        return 1
    print(_clean(text) + "\n")
    if sources:
        print("Sources (open with `recallos open NUMBER`):")
        _print_hits(sources, excerpt=False)
    else:
        print("Closest matches:")
        _print_hits(hits[:3], excerpt=False)
    if args.open:
        if not sources:
            print("Nothing opened, because no record held the answer.")
            return 1
        _open(cfg, store.get(sources[0].id))


def cmd_open(cfg, args):
    row = _store(cfg).get(args.id)
    if row is None:
        raise SystemExit(f"There is no capture {args.id}.")
    _open(cfg, row, args.screenshot)


def cmd_forget(cfg, args):
    store = _store(cfg)
    if args.ids:
        ids = [i for i in args.ids if store.get(i)]
    elif args.last:
        ids = store.select_ids(start=time.time() - timeparse.duration(args.last))
    elif args.app:
        ids = store.select_ids(app=args.app)
    else:
        ids = store.select_ids()
    if ids and not args.yes:
        if input(f"Delete {len(ids)} capture(s) for good? [y/N] ").strip().lower() != "y":
            print("Nothing deleted.")
            return 1
    print(f"Deleted {store.delete(ids)} capture(s).")


def cmd_cleanup(cfg, args):
    store = _store(cfg)
    sizes = store.picture_sizes()

    def size(pictures) -> str:
        return _size(sum(sizes.get(p[1], 0) for p in pictures))

    if args.older_than or args.app:
        before = time.time() - timeparse.duration(args.older_than) if args.older_than else None
        chosen = store.pictures(before, args.app)
    else:
        everything = store.pictures()
        if waiting := store.stats()["unread"]:
            print(f"{waiting} more picture(s) are left out, because their text has not been read"
                  " yet. Leave RecallOS running for that.\n")
        if not everything:
            print("There are no pictures to delete.")
            return 0
        chosen = _choose_pictures(everything, sizes)
    if not chosen:
        print("Nothing to delete.")
        return 0
    what = "picture(s) AND their text" if args.with_text else "picture(s), but keep their text"
    if not args.yes and input(f"Delete {len(chosen)} {what}? This frees {size(chosen)} and cannot"
                              " be undone. [y/N] ").strip().lower() != "y":
        print("Nothing deleted.")
        return 1
    freed = size(chosen)
    if args.with_text:
        store.delete([p[0] for p in chosen])
    else:
        store.delete_pictures(chosen)
    print(f"Deleted {len(chosen)} picture(s) and freed {freed}.")


def _choose_pictures(pictures: list, sizes: dict[str, int]) -> list:
    """Show what takes the space, and ask what should go."""
    def total(some) -> int:
        return sum(sizes.get(p[1], 0) for p in some)

    def size(some) -> str:
        return _size(total(some))

    print(f"{len(pictures)} pictures take {size(pictures)}. Most of it is from:")
    apps: dict[str, list] = {}
    for p in pictures:
        apps.setdefault(p[2] or "(unknown)", []).append(p)
    for app, mine in sorted(apps.items(), key=lambda item: -total(item[1]))[:5]:
        print(_clean(f"  {app:24} {size(mine):>9}"))
    print("\nYou can still search for the text after a picture is deleted.\n")
    options = []
    for name, days in (("older than 90 days", 90), ("older than 30 days", 30),
                       ("older than 7 days", 7), ("older than 1 day", 1), ("all", 0)):
        found = [p for p in pictures if p[3] < time.time() - days * 86400]
        if found and (not options or len(found) > len(options[-1])):
            options.append(found)
            print(f"  {len(options)}  {name:22} {size(found):>9}")
    answer = input("\nWhich ones should go? Type a number, or press Enter for none: ").strip()
    return options[int(answer) - 1] if answer in map(str, range(1, len(options) + 1)) else []


def cmd_reindex(cfg, args):
    store = _store(cfg)
    if not store.has_vec:
        raise SystemExit("This Python cannot load sqlite-vec.")
    if cfg.embed_model not in Ollama(cfg.ollama_url).models():
        raise SystemExit(f"Model missing: ollama pull {cfg.embed_model}")
    if daemon.is_running(cfg.home):
        raise SystemExit("Run `recallos stop` first.")
    store.reset_embeddings()
    indexer, count = daemon.Indexer(cfg, store), 0
    while indexer.step(wait_for_history=False):
        count += 1
        print(f"\r{count} steps, {store.stats()['unembedded']} left ", end="", flush=True)
    print()
    if indexer.last_error:
        raise SystemExit(f"Stopped early: {indexer.last_error}. The daemon will finish the rest.")


def _positive(text: str) -> int:
    if (number := int(text)) < 1:
        raise ValueError
    return number


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="recallos", description=
                                "Search everything you have seen on your screen, locally.")
    p.add_argument("--version", action="version", version=f"RecallOS {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, func, text):
        s = sub.add_parser(name, help=text, description=text)
        s.set_defaults(func=func)
        return s

    add("doctor", cmd_doctor, "check that everything needed is installed")
    add("start", cmd_start, "start recording in the background")
    add("run", cmd_run, "record in this terminal until Ctrl+C")
    add("stop", cmd_stop, "stop recording")
    s = add("autostart", cmd_autostart, "start recording when you sign in (Windows)")
    s.add_argument("state", nargs="?", choices=["on", "off"], help="default: show the setting")
    add("status", cmd_status, "show what is recorded and what is waiting")
    s = add("pause", cmd_pause, "stop saving for a while")
    s.add_argument("duration", nargs="?", help="for example 30m or 2h; default: until resume")
    add("resume", cmd_resume, "end a pause")
    s = add("search", cmd_search, "find moments, for example: search invoice last week")
    s.add_argument("query", nargs="+")
    s.add_argument("-n", "--limit", type=_positive, default=10, help="how many; default: 10")
    s.add_argument("--app", help="only this app")
    s.add_argument("--open", action="store_true", help="open the best match")
    s = add("ask", cmd_ask, "ask a question about what you have seen")
    s.add_argument("query", nargs="+")
    s.add_argument("--app", help="only this app")
    s.add_argument("--open", action="store_true", help="open the first source of the answer")
    s = add("open", cmd_open, "reopen the URL, file or app of a capture")
    s.add_argument("id", type=int)
    s.add_argument("--screenshot", action="store_true", help="open the screenshot instead")
    s = add("forget", cmd_forget, "delete captures for good")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("ids", type=int, nargs="*", default=[], help="capture numbers")
    g.add_argument("--last", metavar="DURATION", help="everything seen in the last 15m, 2h, 3d...")
    g.add_argument("--app", help="everything from this app")
    g.add_argument("--all", action="store_true")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask")
    s = add("cleanup", cmd_cleanup, "free disk space: delete old pictures, but keep their text")
    s.add_argument("--older-than", metavar="DURATION", help="for example 30d or 8w")
    s.add_argument("--app", help="only pictures of this app")
    s.add_argument("--with-text", action="store_true", help="delete their text as well")
    s.add_argument("-y", "--yes", action="store_true", help="do not ask")
    add("reindex", cmd_reindex, "rebuild embeddings after changing embed_model")
    return p


def welcome(cfg):
    """For a double-click on the packaged program, which would else close at once."""
    def yes(question: str) -> bool:
        return input(f"{question} [y/N] ").strip().lower() == "y"

    print(f"RecallOS {__version__}\n\nRecords your screen and makes it searchable. Everything stays"
          f" on this computer, in\n{cfg.home}\n")
    used = sum(_store(cfg).picture_sizes().values())
    if used > 1e9 and yes(f"The pictures take {_size(used)}. Free some space?"):
        cmd_cleanup(cfg, parser().parse_args(["cleanup"]))
        print()
    if daemon.is_running(cfg.home):
        cmd_status(cfg, None)
        if yes("\nStop recording?"):
            cmd_stop(cfg, None)
    elif cmd_doctor(cfg, None) == 0 and yes("\nStart recording now?"):
        if cmd_start(cfg, None) == 0 and autostart.state() != "on" and yes(
                "Also start each time you sign in to Windows?"):
            autostart.enable()
            print("Done.")
    print("\nTo search, open a terminal in this folder. For example:\n"
          "  .\\recallos search invoice last week\n"
          '  .\\recallos ask "Which hotel did I look at yesterday?"\n'
          "  .\\recallos --help")
    input("\nPress Enter to close this window.")


def main(argv=None) -> int:
    os.umask(0o077)  # everything written is private to this user
    for stream in (sys.stdout, sys.stderr):
        # Screens hold any character, but a redirected Windows console may not.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = None if argv is None and len(sys.argv) == 1 and launch.double_clicked() \
        else parser().parse_args(argv)
    try:
        if args is None:
            return welcome(config.load()) or 0
        return args.func(config.load(), args) or 0
    except BrokenPipeError:  # the reader, such as `more`, was closed
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        return 0
    except (OllamaError, OSError, ValueError, RuntimeError, sqlite3.Error) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        return 130
