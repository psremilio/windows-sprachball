# Windows Sprachball — Edge-Docked Local Voice Dictation Bar

A lightweight, non-activating floating dictation bar for Windows that docks flush to the left or right screen edge (even across multi-monitor setups), transcribes locally with Whisper (with optional OpenAI API mode for long dictations), and inserts text directly into the focused input field via Windows UI Automation.

## Features

- **Edge-docked, non-activating Windows overlay (`desktop.py`)**: Sits unobtrusively at the screen edge and collapses to a 14 px tab without stealing focus from your active app. Drag vertically or across monitors; position and collapsed state persist in `%LOCALAPPDATA%\Sprachball\dock.json`.
- **Global hotkey & one-click toggle**: Press `Ctrl+Alt+F9` (or `Ctrl+Alt+Space` via `--hotkey`) or click the circle to start recording; press/click again to stop, transcribe, and insert. Right-click opens settings; `Shift+Right-Click` opens the quick menu.
- **Hybrid transcription (`Auto` / `Local` / `OpenAI API`)**:
  - **Auto (default)**: Dictations up to 60 seconds (`--auto-threshold-seconds`) transcribe locally with cached Whisper `small`; longer dictations split into 60-second chunks (`--chunk-seconds`) and optionally use `gpt-transcribe` via `OPENAI_API_KEY`, falling back to local Whisper if the API fails.
  - **Crash-resilient PCM capture**: Records continuous 16 kHz mono PCM via `ffmpeg` and automatically recovers interrupted recordings on the next launch. Completed chunks are cached so retries never redo finished work.
- **Verified insertion without clobbering the clipboard (`desktop_windows.py`)**:
  - Validates the focused control via Windows UI Automation (skipping password and read-only fields) and uses UIA `ValuePattern` or Win32 `EM_REPLACESEL` with readback verification.
  - Never presses Enter automatically and falls back cleanly to clipboard copy with an explicit status indicator when a target cannot be safely verified.
- **Zero-secret diagnostics**: Logs pipeline phase and delivery verification (`inserted`, `probable`, `copied`, `error`) without ever writing transcript text, window titles, or API keys.

## Requirements

- Windows 10 / 11
- Python 3.11+ (with standard `tkinter`)
- `ffmpeg` on `PATH` (or installed via WinGet `Gyan.FFmpeg`)
- For local transcription: `openai-whisper` + `torch` + cached `~/.cache/whisper/small.pt`
- For optional cloud transcription (`gpt-transcribe`): `openai` package + `OPENAI_API_KEY` environment variable

## Quick Start

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Launch docked voice bar
python desktop.py
```

Or double-click `start-desktop.cmd`. To create Desktop, Start Menu, and Startup shortcuts (no admin rights required):

```powershell
powershell -ExecutionPolicy Bypass -File .\install-shortcuts.ps1
```

### Useful CLI Options & Environment Variables

| Option / Env Var | Description |
|---|---|
| `--mode auto\|local\|gpt-transcribe` | Choose transcription mode (saved in `settings.json`). |
| `--auto-threshold-seconds 60` | Threshold between local Whisper and API in `auto` mode. |
| `--hotkey Ctrl+Alt+F9\|Ctrl+Alt+Space` | Global start/stop shortcut. |
| `--edge left\|right` / `--collapsed` / `--expanded` | Initial dock position and collapsed state. |
| `--show-panel` | Open the settings/history panel on launch. |
| `--data-dir PATH` | Custom local storage directory (default `%LOCALAPPDATA%\Sprachball`). |
| `OPENAI_API_KEY` | Required only when using `gpt-transcribe` API mode. |
| `SPRACHBALL_LANGUAGE` | Whisper language code (default `de`, set empty for auto-detect). |
| `SPRACHBALL_INITIAL_PROMPT` | Optional custom vocabulary prompt for local Whisper. |
| `SPRACHBALL_EXPORT_DIR` | Optional target folder for explicit audio handoff exports. |

## Running Tests

All 7 test suites run locally with mocked APIs and delivery targets:

```powershell
python -m unittest discover -p "test_desktop*.py" -v
```

## License

MIT License. See [LICENSE](LICENSE) for details.
