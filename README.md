# Text to MP3 (Mimic3)

A desktop app that converts text to speech **locally and offline** using
[Mimic3](https://github.com/MycroftAI/mimic3), then encodes the audio to MP3
with `ffmpeg` and plays it with `mpg123`.

There is no cloud dependency: synthesis runs on your machine.

---

## Prerequisites

| Dependency | Purpose |
|---|---|
| Python 3.10 | Runtime (pinned via `.python-version`) |
| [pyenv](https://github.com/pyenv/pyenv) | Optional; manages the Python version |
| `ffmpeg` | MP3 encoding (`libmp3lame`) |
| `mpg123` | Audio playback |

Arch Linux:

```bash
sudo pacman -S ffmpeg mpg123 pyenv
```

Debian/Ubuntu:

```bash
sudo apt install ffmpeg mpg123
```

---

## Setup

### Quick path

```bash
./init.sh
```

The script checks for Python 3.10, creates `env/`, installs the Python
dependencies, downloads the voice files, and reports missing system tools.

> `init.sh` currently targets **Arch Linux** (it uses `pacman`); on other
> distributions follow the manual steps below.

### Manual path

```bash
# 1. Python 3.10 (skip if you already have it)
pyenv install 3.10.0
pyenv local 3.10.0          # writes .python-version for this directory only

# 2. Virtual environment
python3 -m venv env
source env/bin/activate

# 3. Python dependencies
pip install -r requirements.txt

# 4. Voice files (3 voices, ~220 MB total)
./download_voices.sh

# 5. Confirm everything works
./verify.sh
```

### Voice files

`download_voices.sh` fetches and **SHA-256 verifies** the voices exposed in the
language picker from
[HuggingFace](https://huggingface.co/mukowaty/mimic3-voices):

| Language | Voice | Size |
|---|---|---|
| English | `en_US/hifi-tts_low` | ~73 MB |
| Spanish | `es_ES/m-ailabs_low` | ~73 MB |
| Italian | `it_IT/mls_low` | ~73 MB |

Each voice needs three files (`config.json`, `generator.onnx`,
`phonemes.txt`) and is installed to:

```
$HOME/.local/share/mycroft/mimic3/voices/<voice>/
```

```bash
./download_voices.sh                  # all three voices
./download_voices.sh es_ES            # one language
./download_voices.sh es_ES it_IT      # two languages
./download_voices.sh --dest /custom   # alternate voices root
```

Downloads are checked against upstream checksums, and voices that already
match are skipped — so re-running the script is cheap and self-healing.

> Total disk usage for all three voices is roughly **220 MB**.

### Verifying the setup

```bash
./verify.sh
```

Checks Python and Bash syntax, that **all three** voices are fully installed,
a real `mimic3` synthesis **per voice**, and that `ffmpeg` and `mpg123` are
present. Exits non-zero on failure, so it works as a CI/pre-flight gate.

Expected output ends with `PASS: 14 / FAIL: 0`. A single
`WARN` about ffmpeg encoding is normal — that check feeds ffmpeg a stub WAV
to prove it rejects invalid input.

To test Mimic3 directly:

```bash
mimic3 "Hello, this is Mimic3!" --voice en_US/hifi-tts_low
```

---

## Usage

```bash
source env/bin/activate
python main.py
```

### Workflow

1. **Load** a `.txt` file (`Ctrl+O`) or paste text into the editor.
2. **Convert to MP3** (`Ctrl+Return`). Synthesis + encoding run in the
   background; the UI stays responsive.
3. **Play** the result (`Play MP3` → `Stop` to interrupt).
4. **Save MP3** wherever you want it.

The rendered audio survives playback and saving, so you can play or save it
again without re-converting. Editing the text keeps it too; **clearing the
text or loading a new file discards it**, since it would no longer match.

### Choosing a voice

**Set language** opens a picker with the three installed voices:

| Choice | Voice | Reads |
|---|---|---|
| English | `en_US/hifi-tts_low` | English text |
| Spanish | `es_ES/m-ailabs_low` | Spanish text |
| Italian | `it_IT/mls_low` | Italian text |

The current voice is shown in the top-right of the window and starts from
`app.default_voice` in `config.ini`. The selection applies to the **next**
conversion — an MP3 already rendered is not re-recorded. Pick the voice that
matches the language of the text; a Spanish string read by the English voice
will be mispronounced.

The picker lists every entry in `LANGUAGE_MAP`, whether or not its files are
present. If you pick a language the downloader skipped, the conversion fails
with a `mimic3 failed` dialog instead of falling back to English — so run
`./verify.sh` if a language misbehaves.

### Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+O` | Load text file |
| `Ctrl+S` | Save text file |
| `Ctrl+Return` | Convert to MP3 |
| Window close, **Quit** button | Quit |

Shortcuts are suppressed while a conversion is running, matching the
disabled state of the corresponding buttons.

---

## How button availability is decided

Buttons are **not** driven by a single "mode" enum. Each one reads the facts
it actually depends on, which keeps the UI consistent:

| Fact | Meaning |
|---|---|
| `has_text` | the editor contains non-whitespace text |
| `mp3_ok` | a rendered MP3 exists on disk |
| `converting` | synthesis/encoding is running |
| `playing` | audio playback is running |
| `editable` | `not converting` — text is the synthesis *input* |

| Button | Enabled when |
|---|---|
| Quit | always |
| Play / Stop | `mp3_ok and not converting` |
| Save MP3 | `mp3_ok and not converting` |
| Paste, Load file, Set language | `not converting` |
| Convert to MP3 | `has_text and not converting and not playing` |
| Clear, Cut, Copy, Save Text | `has_text and editable` |
| A+ / A− | `editable` |

Because playback is read-only, the editor stays usable while an MP3 plays;
only synthesis locks it.

---

## Configuration

Settings live in `config.ini` next to the source files.

```ini
[app]
output_dir = ~/Music/mimic
default_voice = en_US/hifi-tts_low

[window]
geometry = 1100x650

[font]
family = JetBrains Mono
size = 12
```

| Key | Used? | Effect |
|---|---|---|
| `app.output_dir` | yes | Initial directory for **Save MP3** |
| `app.default_voice` | yes | Voice name passed to `mimic3` |
| `window.geometry` | yes | Initial window size |
| `font.size` | yes | Initial editor font size |
| `font.family` | **no** | Currently ignored — the font family is chosen per platform |

Fonts are selected automatically by platform: Segoe UI / JetBrains Mono on
Windows, Helvetica / Menlo on macOS, Sans / DejaVu Sans Mono elsewhere.

> The app creates `output_dir` at startup. Nothing is written there until you
> click **Save MP3** — intermediates live in a private temp directory that is
> removed on exit.

---

## Project structure

```
.
├── main.py               # Entry point; chdir to the script directory
├── text2speech.py        # AsyncWorker, ProgressDialog, main application
├── config.ini            # Runtime settings (see above)
├── requirements.txt      # Python dependencies + system-tool notes
├── init.sh               # One-shot setup (Arch Linux)
├── download_voices.sh    # Voice downloader with SHA-256 verification
├── verify.sh             # Environment verification
├── .python-version       # pyenv pin (3.10.0)
└── README.md
```

---

## Architecture

### AsyncWorker — keeping Tk responsive

Tkinter must own the main thread, and `mimic3` can take many seconds on long
text. A background thread runs an asyncio loop that executes subprocesses;
results come back through a thread-safe queue that the UI polls.

```
Main thread (Tk)                AsyncWorker thread (asyncio)
────────────────                ───────────────────────────
submit_task(coro) ───────────▶  asyncio.Queue
                                create_subprocess_exec(...)
poll get_results() ◀──────────  queue.Queue (progress / done / error / cancelled)
update widgets via after()
```

The UI polls every 200 ms while tasks are pending. Progress messages are
pushed onto the result queue from the worker thread, so no Tkinter call ever
happens off the main thread.

### Conversion pipeline

```
text ──▶ mimic3 --stdout ──▶ WAV (temp dir)
                              └─▶ ffmpeg -y -codec:a libmp3lame -qscale:a 2 ──▶ MP3 (temp dir)
                                                                                   │
                                                          Save MP3 ────────────────┘ (copied to output_dir)
```

- Intermediates live in a `tempfile.mkdtemp()` directory, cleaned up on exit.
- Cleanup runs in a `finally` block, so a failed encode leaves nothing behind.
- Cancellation terminates the live `mimic3`/`ffmpeg` process and is checked
  between stages.
- Quit does not block the event loop: it cancels, terminates children, cleans
  up, and destroys the window immediately.

---

## Limitations

- **Three voices only** (English, Spanish, Italian). Adding another means
  adding an entry to `LANGUAGE_MAP` in `text2speech.py` and to `VOICES` in
  `download_voices.sh` (with its checksums). Upstream hosts 20+ languages.
- **The picker lists voices whether or not they are installed.** Selecting a
  missing voice fails at conversion time rather than being hidden or
  auto-downloaded.
- **Voice changes don't invalidate a rendered MP3.** The selection applies to
  the next conversion only.
- **`.txt` only** for loading. No Markdown or rich-text parsing: the text is
  passed to `mimic3` essentially as written.
- **Line breaks are spoken as segment breaks.** Hard-wrapped or Markdown
  source text tends to sound choppy, because each line is its own utterance.
  Reflowing the text into continuous prose with punctuation before converting
  gives noticeably better results.
- `init.sh` assumes Arch Linux.
- No automated tests.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Missing Dependencies` dialog | `ffmpeg` or `mpg123` not on `PATH` |
| `mimic3 failed: ... voice not found` | That voice isn't installed — run `./download_voices.sh`, then `./verify.sh` |
| Wrong accent / language | Change it with **Set language** before converting; the choice applies to the next conversion only |
| Choppy audio | Source text is hard-wrapped or Markdown — reflow into sentences |
| Garbled words | Hidden characters in the file (non-breaking spaces, zero-width joiners) |
