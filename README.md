# Windows Sprachball — Edge-Docked Voice Dictation Bar for Windows

Many Windows apps do not accept voice input. Windows Sprachball sits quietly at the left or right screen edge: press one shortcut, say what you think, and the transcribed text lands right in the active text field — locally with Whisper on your PC, or optionally with your own OpenAI API key.

![Docked dictation bar](screenshots/ball-en.png) ![Settings panel](screenshots/panel-en.png)

## Features

- **Edge-docked, non-activating overlay (`desktop.py`)**: Docks flush to the left or right screen edge (including multi-monitor setups) and collapses to a 14 px edge tab without stealing focus. Position and collapsed state persist in `%LOCALAPPDATA%\Sprachball\dock.json`.
- **English & German interface (`desktop_i18n.py`)**: Follows your Windows display language automatically (German on German Windows, English everywhere else). Switch live between `EN` and `DE` in the window (saved in `settings.json`), or launch with `--ui-language en|de`. Shortcut labels adapt automatically (`Ctrl`/`Space` vs `Strg`/`Leertaste`).
- **Spoken language picker**: Defaults to **Auto-detect** for new users, with English, German, and 15+ common languages selectable directly in the window. Existing saved preferences and `SPRACHBALL_LANGUAGE` continue to work.
- **Three clear transcription modes**:
  - **Auto (default)**: Transcribes short recordings (up to 60 seconds) locally with Whisper on this PC and longer ones via your OpenAI API (automatically falling back to local Whisper if `OPENAI_API_KEY` is missing or the API fails).
  - **On this PC (Whisper)**: Stays 100% local on your machine with zero API costs.
  - **Own API**: Transcribes with OpenAI `gpt-transcribe` using your `OPENAI_API_KEY` environment variable (no API keys are stored in app settings).
  - If `ffmpeg`, Whisper, or `OPENAI_API_KEY` is missing, the panel explains in one sentence what to do.
- **Verified insertion without clobbering the clipboard (`desktop_windows.py`)**: Validates the focused control via Windows UI Automation (skipping password and read-only fields), inserts via UIA `ValuePattern` or Win32 `EM_REPLACESEL` with readback verification, never presses Enter automatically, and falls back to clipboard copy with an amber indicator if the target cannot be verified.
- **Crash-resilient recording & zero-secret diagnostics**: Records continuous 16 kHz mono PCM via `ffmpeg`, recovers interrupted recordings on the next start, caches completed chunks across retries, and never logs transcripts, window titles, or API keys.

## Requirements

- Windows 10 or 11
- Python 3.11+ (with standard `tkinter`)
- `ffmpeg` (e.g. via WinGet: `winget install Gyan.FFmpeg`)
- Local transcription: `openai-whisper` + `torch` (installed via `requirements.txt`; Whisper `small` model ~461 MB downloads once on first local use)
- Optional OpenAI API mode: `openai` package (in `requirements.txt`) + `OPENAI_API_KEY` environment variable

## Quick Start

1. **Install `ffmpeg`** (if not already installed):

   ```powershell
   winget install Gyan.FFmpeg
   ```

   Sprachball automatically detects WinGet's `Gyan.FFmpeg` installation even before reopening your terminal, and loads recorded 16 kHz WAVs directly into Whisper without requiring `ffmpeg` on `PATH`.

2. **Create a virtual environment and install dependencies**:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

   *(Installing `torch` downloads ~130 MB and may take a couple of minutes to unpack on Windows.)*

3. **(Optional) Pre-download the local Whisper `small` model (~461 MB)**:

   ```powershell
   python -c "import whisper; whisper.load_model('small')"
   ```

   If you skip this step, the model downloads automatically once on your first local transcription.

4. **Launch Sprachball**:

   ```powershell
   python desktop.py
   ```

   Press `Ctrl+Alt+F9` (or click the bar) to start recording, and press/click again to stop, transcribe, and insert. Right-click the bar to open settings; `Shift+Right-Click` opens the quick menu.

   You can also double-click `start-desktop.cmd` (it automatically uses `.venv` if present). To create Desktop, Start Menu, and Startup shortcuts (no admin rights required):

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-shortcuts.ps1
   ```

### Using Your Own OpenAI API Key (Optional)

No API key is entered or stored in the UI. To enable `Own API` or the long-recording API path in `Auto` mode, set `OPENAI_API_KEY` in Windows and restart Sprachball:

```powershell
setx OPENAI_API_KEY "sk-..."
```

### Safe Test Mode (No Microphone, Isolated Data)

To try Sprachball safely with a local WAV file and an isolated data folder:

```powershell
python desktop.py --test-mode --fixture-audio path\to\sample.wav --data-dir .\test-data --show-panel --ui-language en
```

## CLI Options & Environment Variables

| Option / Env Var | Description |
|---|---|
| `--ui-language en\|de` | Set interface language (overrides Windows display language and saves choice). |
| `--mode auto\|local\|gpt-transcribe` | Choose transcription mode (saved in `settings.json`). |
| `--auto-threshold-seconds 60` | Threshold in seconds between local Whisper and API in `auto` mode. |
| `--chunk-seconds 60` | Chunk duration in seconds for long recordings. |
| `--hotkey Ctrl+Alt+F9\|Ctrl+Alt+Space` | Global start/stop shortcut. |
| `--edge left\|right` / `--collapsed` / `--expanded` | Initial dock edge and collapsed state. |
| `--show-panel` | Open the settings and history window on launch. |
| `--data-dir PATH` | Custom local storage folder (default `%LOCALAPPDATA%\Sprachball`). |
| `--test-mode` / `--fixture-audio WAV` | Run isolated test mode using a local WAV file instead of a microphone. |
| `OPENAI_API_KEY` | Optional API key used only for `gpt-transcribe` API mode. |
| `SPRACHBALL_LANGUAGE` | Default spoken language ISO code (e.g. `en`, `de`, or empty for auto-detect) when no language was saved in the window. |
| `SPRACHBALL_INITIAL_PROMPT` | Optional custom vocabulary prompt for local Whisper. |
| `SPRACHBALL_EXPORT_DIR` | Optional folder that enables the explicit `Export audio…` button in the window. |
| `SPRACHBALL_NO_MODEL_DOWNLOAD` | Set to `1` to disable automatic first-use download of the Whisper `small` model. |

## Running Tests

All test suites run completely offline with mocked APIs and synthetic audio:

```powershell
python -m unittest discover -p "test_desktop*.py" -v
```

## License

MIT License. See [LICENSE](LICENSE) for details.
