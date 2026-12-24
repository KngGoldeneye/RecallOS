# RecallOS

Local, searchable memory of everything you have seen on your screen.

RecallOS runs in the background, saves a screenshot when the screen changes, reads the text in it,
and lets you search or ask about it later. Everything stays on your computer.

```console
$ recallos ask --open "What was that GitHub repo I looked at on Tuesday about audio processing?"
(Tue 2026-12-22 00:00 to Wed 2026-12-23 00:00)
The GitHub repo you looked at on Tuesday was about audio processing, specifically a real-time DSP
toolkit for Rust called wavekit.

Sources (open with `recallos open NUMBER`):
[1] Tue 2026-12-22 10:00  chrome  GitHub - harmonia/wavekit: Real-time DSP toolkit for Rust
     https://github.com/harmonia/wavekit
Opening https://github.com/harmonia/wavekit
```

## Install

You need Python 3.11+ and [Ollama](https://ollama.com/download).

| System | Also needed |
| --- | --- |
| macOS | Nothing: Apple Vision reads the text |
| Linux (X11) | `sudo apt install tesseract-ocr xdotool` |
| Windows | [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki), on your `PATH` |

```bash
git clone https://github.com/KngGoldeneye/RecallOS.git && cd RecallOS
python3 -m venv .venv && . .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install .
ollama pull nomic-embed-text    # search by meaning
ollama pull llama3.2:3b         # answers
ollama pull moondream           # descriptions of screens with little text (optional)
recallos doctor                 # says what is missing
```

**macOS** asks for Screen Recording, Accessibility and Automation permission for your terminal.
Grant all three: they provide the picture, the active window and the browser's URL.

**Status:** tested end to end on Linux/X11 with Chrome. The macOS and Windows parts are written but
have not been run on real machines yet. Wayland is not supported, because it does not allow
background screenshots.

## Use

| Command | |
| --- | --- |
| `recallos start` / `stop` / `status` | Record in the background |
| `recallos pause 30m` / `resume` | Take a break |
| `recallos search invoice last week` | Find moments; add `--open` to open the best one |
| `recallos ask "..."` | Get an answer with sources; add `--open` to open the first one |
| `recallos open 42` | Reopen the URL, file or app; `--screenshot` shows the picture |
| `recallos forget --last 15m` | Delete for good; also by number, `--app` or `--all` |

Searches understand phrases such as *yesterday morning*, *on Tuesday*, *3 days ago*, *last week* and
*in June*. Without Ollama, `search` still works by keyword, and new captures are embedded once
Ollama is back.

## How it works

1. **Capture** (`daemon.py`): looks at the screen every 3 seconds and saves it only if it changed.
2. **Context** (`context.py`, `history.py`): records the app, window title, file and URL. On macOS
   the browser gives the URL; elsewhere it is looked up in the browser's local history.
3. **Read** (`ocr.py`): Apple Vision or Tesseract. A vision model describes screens with little text.
4. **Index** (`db.py`): one SQLite file with a keyword index (FTS5) and vectors (sqlite-vec).
5. **Search** (`search.py`, `timeparse.py`): time filter, then keyword and vector results merged.
6. **Answer** (`rag.py`): the best records go to a local model, which must name its sources.
7. **Open** (`opener.py`): opens the source. Programs and scripts are never run, only their folder
   is shown.

## Privacy

Your captures can contain anything that was on your screen. Please know what is and is not covered:

- Only an Ollama server on this computer is accepted. The one thing that leaves your computer is a
  page you choose to open.
- Data is in `~/.recallos`, readable only by your user account. It is **not encrypted**, so use disk
  encryption (FileVault, BitLocker, LUKS).
- Password managers and private browser windows are skipped. Add your own apps, titles and sites in
  `~/.recallos/config.toml`, then restart.
- These rules look at the **active** window. Another window visible beside it is captured too.
- On Linux and Windows, Chrome-type browsers do not reveal that a window is incognito. RecallOS
  therefore deletes, unread and after about 20 seconds, any page that is not in the browser's
  history. A page you have *also* visited normally is not caught by this. Browsers with a custom
  profile folder are never found in history, so their pages are not kept.
- Safari does not reveal private windows. Exclude Safari or pause if you use them.
- Captures are deleted after 90 days (`retention_days`).

Recording other people, such as in video calls, may need their consent where you live.

## Develop

```bash
pip install -e ".[dev]"
pytest && ruff check .
```
