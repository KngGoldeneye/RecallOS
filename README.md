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

**Windows, without Python:** download the zip from the
[releases](https://github.com/KngGoldeneye/RecallOS/releases) and follow the `README.txt` inside.
Otherwise, install from source:

You need Python 3.11+ and [Ollama](https://ollama.com/download).

| System | Also needed |
| --- | --- |
| Windows 10 or 11 | [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki), recommended (see below) |
| macOS | Nothing: Apple Vision reads the text |
| Linux (X11) | `sudo apt install tesseract-ocr xdotool` |

**Windows**, in PowerShell (open a new window after the first line, so the programs are found):

```powershell
winget install Python.Python.3.13 Git.Git Ollama.Ollama UB-Mannheim.TesseractOCR
```

```powershell
git clone https://github.com/KngGoldeneye/RecallOS.git
cd RecallOS
py -m venv .venv
.venv\Scripts\pip install .
ollama pull nomic-embed-text
ollama pull llama3.2:3b
ollama pull qwen3-vl:2b-instruct
.venv\Scripts\recallos doctor
.venv\Scripts\recallos start
.venv\Scripts\recallos autostart on    # optional: start at every sign-in
```

Type `.venv\Scripts\recallos` wherever this page says `recallos`. If you move or delete the folder, run
`autostart off` first, and `autostart on` again from the new place.

RecallOS finds Tesseract by itself. Without it, Windows' own OCR is used, which often misreads codes
and numbers ("seat 21A" as "seat 2 IA"), and then answers are wrong too.

Descriptions of pictures take about a minute each without a graphics card and keep the processor busy
meanwhile. To do without them, set `vision = "off"` in `%USERPROFILE%\.recallos\config.toml`.

**macOS and Linux**:

```bash
git clone https://github.com/KngGoldeneye/RecallOS.git && cd RecallOS
python3 -m venv .venv && . .venv/bin/activate
pip install .
ollama pull nomic-embed-text    # search by meaning
ollama pull llama3.2:3b         # answers
ollama pull qwen3-vl:2b-instruct    # descriptions of screens with little text (optional)
recallos doctor                 # says what is missing
```

**macOS** asks for Screen Recording, Accessibility and Automation permission for your terminal.
Grant all three: they provide the picture, the active window and the browser's URL.

**Status:** every push is tested on a real Windows desktop with Chrome, Edge and Notepad
(`tests/windows_desktop.py`), and changes to capture also with three monitors at different scaling
(`tests/windows_monitors.py`), and with a 4K monitor that is unplugged and plugged in while recording
(`tests/windows_hotplug.py`). Changes to the parts that use models are also tested there with a real
Ollama (`tests/windows_ollama.py`). Linux/X11 was tested end to end with Chrome and
Ollama. The macOS part is written but has not been run yet. Wayland is not supported, because it does
not allow background screenshots.

## Use

| Command | |
| --- | --- |
| `recallos start` / `stop` / `status` | Record in the background |
| `recallos autostart on` / `off` | Start recording when you sign in (Windows) |
| `recallos pause 30m` / `resume` | Take a break |
| `recallos search invoice last week` | Find moments; add `--open` to open the best one |
| `recallos ask "..."` | Get an answer with sources; add `--open` to open the first one |
| `recallos open 42` | Reopen the URL, file or app; `--screenshot` shows the picture |
| `recallos forget --last 15m` | Delete for good; also by number, `--app` or `--all` |
| `recallos cleanup` | Free disk space: delete old pictures but keep their text searchable |

Searches understand phrases such as *yesterday at 3pm*, *on Tuesday*, *3 days ago*, *last weekend*,
*since Monday*, *dec 3* and *in June*. Without Ollama, `search` still works by keyword, and new captures are embedded once
Ollama is back.

## How it works

1. **Capture** (`daemon.py`): looks at all monitors every 3 seconds and saves them only if something
   changed.
2. **Context** (`context.py`, `history.py`): records the app, window title, file and URL. On macOS
   the browser gives the URL; elsewhere it is looked up in the browser's local history. On Windows,
   a file's path comes from the program's command line or the list of recently opened files.
3. **Read** (`ocr.py`): Tesseract, Apple Vision or Windows OCR. On Windows the active window is
   read by itself, then the rest of each monitor at its own display scaling; what did not change is not
   read again. Text in a background
   window that lies on top of another one, or right beside a pop-up, can be misread. A vision model describes windows with
   little text.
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
- Password managers and private browser windows are always skipped. Add your own apps, titles and
  sites in `~/.recallos/config.toml`, then restart.
- On **Windows**, private windows of Chrome, Edge and Firefox are recognised before a picture is taken,
  also while one of their dialogs or menus is open. Excluded and private windows that are visible
  beside or behind the active one are blacked out. With `exclude_urls`, that goes for all browser
  windows in the background, because their address is not known.
- On **macOS and Linux**, only the active window is checked. Others visible beside it are captured too.
- Where a Chrome-type browser does not tell whether a window is private, as always on Linux, RecallOS
  deletes, unread and after about a minute, any page that is not in the browser's history. A page you
  have *also* visited normally is not caught by this.
- Safari does not reveal private windows. Exclude Safari or pause if you use them.
- Captures are deleted after 90 days (`retention_days`), and the oldest ones earlier if the screenshots
  take more than 20 GB (`max_screenshots_gb`). `recallos cleanup --older-than 30d` deletes only
  pictures; add `--with-text` to delete their text as well.

Recording other people, such as in video calls, may need their consent where you live.

## Develop

```bash
pip install -e ".[dev]"
pytest && ruff check .
```

To make a release, change `__version__` in `recallos/__init__.py` and push a tag such as `v0.1.0`. The
`release` workflow builds the Windows zip, tests it and adds it to a draft release to publish.

## License

[MIT](LICENSE). The Windows zip also contains other open-source components; their licenses are in its
`THIRD-PARTY-LICENSES.txt`.
