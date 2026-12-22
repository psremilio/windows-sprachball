"""Centralized English/German UI strings, Windows language detection, and spoken languages."""
from __future__ import annotations

import ctypes
import locale
import os
import re

SUPPORTED_UI_LANGUAGES = ("en", "de")

SPOKEN_LANGUAGES = (
    ("auto", "Auto-detect", "Automatisch erkennen"),
    ("en", "English (en)", "Englisch (en)"),
    ("de", "German (de)", "Deutsch (de)"),
    ("es", "Spanish (es)", "Spanisch (es)"),
    ("fr", "French (fr)", "Französisch (fr)"),
    ("it", "Italian (it)", "Italienisch (it)"),
    ("pt", "Portuguese (pt)", "Portugiesisch (pt)"),
    ("nl", "Dutch (nl)", "Niederländisch (nl)"),
    ("pl", "Polish (pl)", "Polnisch (pl)"),
    ("tr", "Turkish (tr)", "Türkisch (tr)"),
    ("uk", "Ukrainian (uk)", "Ukrainisch (uk)"),
    ("ru", "Russian (ru)", "Russisch (ru)"),
    ("ja", "Japanese (ja)", "Japanisch (ja)"),
    ("zh", "Chinese (zh)", "Chinesisch (zh)"),
    ("ko", "Korean (ko)", "Koreanisch (ko)"),
    ("ar", "Arabic (ar)", "Arabisch (ar)"),
    ("sv", "Swedish (sv)", "Schwedisch (sv)"),
)

_SPOKEN_CODE_RE = re.compile(r"^[a-z]{2,3}$")


def _windows_ui_lang_id() -> int | None:
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetUserDefaultUILanguage.restype = ctypes.c_uint16
        return int(kernel32.GetUserDefaultUILanguage())
    except Exception:
        return None


def _system_locale_name() -> str:
    try:
        loc = locale.getlocale()[0]
        return loc or ""
    except Exception:
        return ""


def detect_windows_ui_language() -> str:
    """Return 'de' for German Windows UI language, 'en' for everything else."""
    lang_id = _windows_ui_lang_id()
    if lang_id is not None and lang_id != 0:
        # Primary language ID 0x07 is LANG_GERMAN (de-DE, de-AT, de-CH, ...).
        return "de" if (lang_id & 0x3FF) == 0x07 else "en"
    loc = _system_locale_name().lower()
    if loc.startswith("de") or loc.startswith("german"):
        return "de"
    return "en"


def resolve_ui_language(saved=None, cli=None, detector=None) -> str:
    """Resolve active UI language: CLI > saved setting > Windows UI language."""
    if cli in SUPPORTED_UI_LANGUAGES:
        return cli
    if saved in SUPPORTED_UI_LANGUAGES:
        return saved
    detect = detector or detect_windows_ui_language
    detected = detect()
    return detected if detected in SUPPORTED_UI_LANGUAGES else "en"


def normalize_spoken_language(value) -> str | None:
    """Return 'auto' or lowercase ISO language code, or None if invalid."""
    if value is None:
        return "auto"
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned in ("", "auto"):
        return "auto"
    if _SPOKEN_CODE_RE.fullmatch(cleaned):
        return cleaned
    return None


def spoken_language_label(code: str, ui_lang: str) -> str:
    lang = ui_lang if ui_lang in SUPPORTED_UI_LANGUAGES else "en"
    idx = 1 if lang == "en" else 2
    for item in SPOKEN_LANGUAGES:
        if item[0] == code:
            return item[idx]
    return code


def spoken_language_choices(ui_lang: str, extra_code: str | None = None) -> list[tuple[str, str]]:
    lang = ui_lang if ui_lang in SUPPORTED_UI_LANGUAGES else "en"
    idx = 1 if lang == "en" else 2
    choices = [(item[0], item[idx]) for item in SPOKEN_LANGUAGES]
    if extra_code and all(code != extra_code for code, _ in choices):
        choices.append((extra_code, extra_code))
    return choices


def format_hotkey(shortcut: str, lang: str | None = None) -> str:
    active = lang if lang in SUPPORTED_UI_LANGUAGES else get_language()
    if active == "de":
        return shortcut.replace("Ctrl", "Strg").replace("Space", "Leertaste")
    return shortcut.replace("Strg", "Ctrl").replace("Leertaste", "Space")


STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "app_name": "Sprachball",
        "panel_title": "Windows Sprachball",
        "panel_title_test": "Windows Sprachball · TEST",
        "heading": "Windows Sprachball",
        "banner_local": "Dictations stay local on your PC. Stop recording to transcribe and insert into the active field.",
        "banner_export": "Dictations stay local on your PC. Audio is exported only when you click 'Export audio…'.",
        "banner_test": "TEST MODE: synthetic test audio (no microphone); isolated data folder.",
        "ui_lang_label": "UI language:",
        "btn_record_start": "Start recording",
        "btn_record_stop": "Stop recording",
        "btn_quit": "Quit",
        "elapsed_saved": "{time} · saved locally",
        "elapsed_recording": "{time} · saving audio locally",
        "source_fixture": "Audio source: synthetic test file (no microphone recording)",
        "source_mic_label": "Microphone:",
        "source_no_mic": "No microphone found",
        "sessions_label": "Recordings:",
        "spoken_lang_label": "Spoken language:",
        "mode_label": "Transcription:",
        "mode_auto": "Auto",
        "mode_local": "On this PC (Whisper)",
        "mode_api": "Own API",
        "mode_overview": "Auto uses Whisper on this PC for short clips and your API for longer ones; On this PC (Whisper) stays offline; Own API uses your OPENAI_API_KEY.",
        "btn_transcribe": "Transcribe",
        "threshold_label": "Auto: API above (sec):",
        "threshold_hint": "Settings are saved automatically.",
        "edge_label": "Screen edge:",
        "edge_right": "Right",
        "edge_left": "Left",
        "chk_collapsed": "Collapsed at edge",
        "cost_auto": "Up to {threshold:g}s on this PC (Whisper), longer via OpenAI API (falls back to this PC if API is unavailable).",
        "cost_local": "{minutes:.2f} min · on this PC (Whisper) · no API cost.",
        "cost_api": "{minutes:.2f} min · est. ~${estimate:.5f} at $0.0045/min (billed by OpenAI).",
        "hint_ffmpeg_missing": "ffmpeg is missing: install it with 'winget install Gyan.FFmpeg' and restart the app.",
        "hint_api_key_missing": "OPENAI_API_KEY is not set: set it as a Windows environment variable (e.g. setx OPENAI_API_KEY \"sk-...\") and restart the app.",
        "hint_openai_pkg_missing": "The OpenAI package is missing: run 'pip install openai' in your Python environment.",
        "hint_whisper_missing": "Whisper is missing: run 'pip install openai-whisper torch' for local transcription on this PC.",
        "hint_whisper_model_missing": "Whisper model 'small' (~461 MB) downloads once on first local use, or pre-download it with: python -c \"import whisper; whisper.load_model('small')\".",
        "hint_both_missing": "Whisper and OPENAI_API_KEY are missing: install Whisper ('pip install openai-whisper torch') or set OPENAI_API_KEY and restart.",
        "hint_auto_whisper_missing": "Whisper is missing for short recordings: run 'pip install openai-whisper torch' or switch to Own API.",
        "hint_auto_key_missing": "OPENAI_API_KEY is not set: longer recordings will also use Whisper on this PC until you set OPENAI_API_KEY and restart.",
        "target_valid": "Saved target field: {title} · re-checked before insert",
        "target_none": "No safe target field. Copy the text and paste it manually.",
        "btn_copy": "Copy text",
        "btn_paste": "Insert into field",
        "btn_save": "Save audio + text…",
        "btn_discard": "Discard…",
        "btn_export": "Export audio…",
        "btn_export_test": "Export audio (test)…",
        "btn_pause": "Pause after current part",
        "footer_hint": "Stopping transcribes automatically and inserts into the focused field. Amber: text was copied to clipboard.\nClick the arrow to collapse to a thin edge tab. Never presses Enter automatically.",
        "status_ready": "{shortcut}: start/stop recording. Right-click: settings.",
        "status_recovered": "{count} interrupted recording(s) recovered. Right-click the bar to open and review.",
        "status_stopping": "Finishing recording safely…",
        "status_recording": "Recording… Press {shortcut} or click the bar to stop.",
        "status_record_failed": "Could not start recording ({error}). Check microphone or ffmpeg.",
        "status_threshold_invalid": "Auto threshold must be a positive number of seconds.",
        "status_no_audio": "No audio recorded. Check microphone in settings.",
        "status_transcribing": "Transcribing… Audio stays saved locally.",
        "status_transcribing_part": "Transcribing part {current}/{total}…",
        "status_paused": "Paused. Audio and completed parts remain saved.",
        "status_empty_transcript": "No speech detected. Audio remains saved.",
        "status_transcribed": "Transcription saved.",
        "status_delivering": "Inserting text into the saved target field…",
        "status_inserted": "Text inserted.",
        "status_probable": "Insert sent; please check the target field. Text was also copied.",
        "status_copied_paste": "Text copied. Press {paste_shortcut} in your target field.",
        "status_processed": "Text processed.",
        "status_copied": "Text copied.",
        "status_saved": "Audio and text exported. Local original remains saved.",
        "status_save_failed": "Save incomplete ({error}). Existing files are not overwritten; local original remains saved.",
        "status_discarded": "Local recording discarded.",
        "status_already_exported": "This recording was already exported.",
        "status_exported": "Audio exported to the configured export folder.",
        "status_exported_test": "Audio exported to the isolated test folder.",
        "status_operation_failed": "Operation failed ({error}). Recording and partial results remain saved locally; right-click to open settings.",
        "status_wait_to_quit": "Please wait for the current part to finish; resume state is kept.",
        "status_already_running": "This Sprachball data folder is already open.",
        "dlg_replace_title": "Replace transcript",
        "dlg_replace_body": "Transcribe the visible text again? Save it first if needed.",
        "dlg_save_filetype": "WAV audio",
        "dlg_discard_title": "Discard local dictation",
        "dlg_discard_body": "This local recording and its text will be discarded. Already exported files remain untouched. Discard anyway?",
        "dlg_export_title": "Confirm audio export",
        "dlg_export_body": "Export this WAV audio recording to the configured export folder?\n\nOnly the audio file is copied; edited text is not included.",
        "dlg_export_body_test": "Export this audio file to the isolated test folder?",
        "menu_open": "Open window",
        "menu_expand": "Expand",
        "menu_collapse": "Collapse to edge",
        "menu_dock_left": "Dock to left edge",
        "menu_dock_right": "Dock to right edge",
        "dock_rec": "REC",
        "dock_busy": "BUSY",
        "dock_ok": "OK",
        "dock_error": "ERROR",
        "dock_copied": "COPIED",
        "dock_check": "CHECK",
        "dock_paused": "PAUSED",
        "dock_audio": "AUDIO",
        "dock_text": "TEXT",
        "dock_test": "TEST",
        "state_ready": "ready",
        "state_empty": "empty",
        "state_recording": "recording",
        "err_bool_coord": "Boolean is not a coordinate.",
        "err_finite_coord": "Coordinate must be finite.",
        "err_positive_seconds": "Seconds must be a positive finite number.",
        "err_ffmpeg_missing": "ffmpeg is missing. Install it with 'winget install Gyan.FFmpeg' or add it to PATH.",
        "err_store_inside_watched": "Dictation storage must be outside all watched export folders.",
        "err_invalid_session_id": "Invalid recording ID.",
        "err_recovered_capture": "Interrupted recording recovered locally; please check the last sentence.",
        "err_changed_during_recovery": "Recording changed during recovery.",
        "err_export_watched": "Use 'Export audio' to write into the configured export folder.",
        "err_export_inside_store": "Choose an export path outside the internal dictation storage.",
        "err_select_mic": "Please select a microphone.",
        "err_capture_still_stopping": "Audio stream is still stopping; PCM remains saved for recovery.",
        "err_capture_failed": "Recording failed; check microphone and permissions. PCM remains saved locally.",
        "err_capture_aborted": "Audio stream stopped unexpectedly. Recorded audio was saved locally; check the last sentence.",
        "err_chunk_length": "Chunk length must be between 0 and 600 seconds.",
        "err_wav_format": "Expected 16 kHz mono 16-bit PCM WAV.",
        "err_whisper_missing": "Whisper is not installed. Run 'pip install openai-whisper torch' for local transcription.",
        "err_whisper_model_missing": "Local Whisper 'small' model is missing and could not be downloaded. Run: python -c \"import whisper; whisper.load_model('small')\".",
        "err_api_key_missing": "OPENAI_API_KEY is missing in this process environment. Set OPENAI_API_KEY and restart the app.",
        "err_openai_pkg_missing": "The OpenAI package is not installed. Run 'pip install openai'.",
        "err_unsupported_model": "Unsupported transcription model.",
        "err_unsupported_mode": "Unsupported transcription mode.",
        "err_audio_changed": "Audio changed; keeping existing transcription state.",
        "err_transcribe_interrupted": "Transcription interrupted. Recording and partial results remain saved locally. For API runs, the last part may already have been billed; retry deliberately.",
        "err_threshold_nonnegative": "Local threshold must be a non-negative finite number.",
        "err_no_ready_audio": "No finalized recording available to transcribe.",
        "err_invalid_response": "Transcription response contains no text.",
        "err_local_interrupted": "Local transcription interrupted. Recording and partial results remain saved.",
        "err_export_confirm": "Audio export requires explicit confirmation.",
        "err_export_test_watched": "Test export must not target a configured export folder.",
        "err_export_default_only": "Export only targets the configured export folder.",
        "err_export_inactive": "The configured export folder is not active. Export aborted.",
        "err_export_same_store": "Export folder and dictation storage must be separate.",
        "err_export_no_audio": "No finalized recording available to export.",
        "err_export_conflict": "A different export file with the same name already exists.",
        "err_cli_fixture_requires_test": "--fixture-audio requires --test-mode.",
        "err_cli_test_requires_isolated": "--test-mode requires an isolated --agent-inbox folder.",
        "win_required": "Windows is required.",
        "win_target_no_reply": "Target field did not respond; please paste manually.",
        "win_clip_no_mem": "Clipboard memory unavailable.",
        "win_clip_lock_failed": "Clipboard memory could not be locked.",
        "win_clip_busy": "Clipboard is busy; please try again.",
        "win_clip_failed": "Copy to clipboard failed.",
        "win_target_unsafe": "Target field is no longer safe. Copy the text and paste it manually.",
        "win_target_activate": "Could not activate target window. Text was copied.",
        "win_target_changed": "Target changed. Text was copied.",
        "win_focus_attach": "Could not safely attach to target focus. Text was copied.",
        "win_focus_detach": "Could not confirm focus detach. Text was copied; please paste manually.",
        "win_focus_changed": "Focus changed. Text was copied; please paste manually.",
        "win_uia_unavailable": "Windows target check unavailable.",
        "win_native_no_reply": "Target field did not respond.",
        "win_native_unsafe": "Target field is no longer safe.",
        "win_native_too_long": "Target field text is too long.",
        "win_native_multiline": "Multiline selection is ambiguous.",
        "win_native_bad_sel": "Invalid text selection.",
        "win_native_detach": "Could not detach focus input.",
        "win_deliver_unreachable": "Target field could not be reached safely. Text stays in the window.",
        "win_deliver_uncertain": "Insert could not be verified. Please check the target field.",
        "win_deliver_inserted": "Text inserted.",
        "win_deliver_copied": "Text copied — press {paste_shortcut}.",
        "win_deliver_copy_failed": "Insert and copy failed. Text stays in the window.",
        "win_deliver_empty": "No text to insert.",
        "win_hotkey_timeout": "Shortcut registration did not respond.",
        "win_hotkey_failed": "{shortcut}: shortcut not registered (Windows error {code}). Use the bar to record.",
    },
    "de": {
        "app_name": "Sprachball",
        "panel_title": "Windows-Sprachball",
        "panel_title_test": "Windows-Sprachball · TEST",
        "heading": "Windows-Sprachball",
        "banner_local": "Diktate bleiben lokal auf diesem PC. Beim Stoppen wird transkribiert und ins aktive Feld eingefügt.",
        "banner_export": "Diktate bleiben lokal auf diesem PC. Audio wird erst nach Klick auf ‚Audio exportieren…‘ exportiert.",
        "banner_test": "TESTMODUS: synthetische Testdatei (kein Mikrofon); isolierter Datenordner.",
        "ui_lang_label": "Oberfläche:",
        "btn_record_start": "Aufnahme starten",
        "btn_record_stop": "Aufnahme stoppen",
        "btn_quit": "Beenden",
        "elapsed_saved": "{time} · lokal gespeichert",
        "elapsed_recording": "{time} · Audio laufend lokal gesichert",
        "source_fixture": "Audioquelle: synthetische Testdatei (keine Mikrofonaufnahme)",
        "source_mic_label": "Mikrofon:",
        "source_no_mic": "Kein Mikrofon gefunden",
        "sessions_label": "Aufnahmen:",
        "spoken_lang_label": "Gesprochene Sprache:",
        "mode_label": "Transkription:",
        "mode_auto": "Auto",
        "mode_local": "Auf diesem PC (Whisper)",
        "mode_api": "Eigene API",
        "mode_overview": "Auto nutzt bei kurzen Diktaten Whisper auf diesem PC und bei längeren deine API; Auf diesem PC (Whisper) bleibt offline; Eigene API nutzt deinen OPENAI_API_KEY.",
        "btn_transcribe": "Transkribieren",
        "threshold_label": "Auto: ab Sekunden API:",
        "threshold_hint": "Einstellungen werden gespeichert.",
        "edge_label": "Bildschirmrand:",
        "edge_right": "Rechts",
        "edge_left": "Links",
        "chk_collapsed": "Am Rand eingeklappt",
        "cost_auto": "Bis {threshold:g} s auf diesem PC (Whisper), darüber per OpenAI API (Rückfall auf diesen PC bei Ausfall).",
        "cost_local": "{minutes:.2f} min · auf diesem PC (Whisper) · keine API-Kosten.",
        "cost_api": "{minutes:.2f} min · ca. ${estimate:.5f} bei $0,0045/min (Abrechnung bei OpenAI).",
        "hint_ffmpeg_missing": "ffmpeg fehlt: mit ‚winget install Gyan.FFmpeg‘ installieren und die App neu starten.",
        "hint_api_key_missing": "OPENAI_API_KEY fehlt: als Windows-Umgebungsvariable setzen (z. B. setx OPENAI_API_KEY \"sk-...\") und die App neu starten.",
        "hint_openai_pkg_missing": "Das OpenAI-Paket fehlt: ‚pip install openai‘ in deiner Python-Umgebung ausführen.",
        "hint_whisper_missing": "Whisper fehlt: ‚pip install openai-whisper torch‘ für lokale Transkription auf diesem PC ausführen.",
        "hint_whisper_model_missing": "Das Whisper-Modell ‚small‘ (~461 MB) wird beim ersten lokalen Start geladen (oder vorab per: python -c \"import whisper; whisper.load_model('small')\").",
        "hint_both_missing": "Whisper und OPENAI_API_KEY fehlen: Whisper installieren (‚pip install openai-whisper torch‘) oder OPENAI_API_KEY setzen und neu starten.",
        "hint_auto_whisper_missing": "Whisper fehlt für kurze Diktate: ‚pip install openai-whisper torch‘ ausführen oder auf ‚Eigene API‘ wechseln.",
        "hint_auto_key_missing": "OPENAI_API_KEY fehlt: bis du OPENAI_API_KEY setzt und neu startest, laufen auch längere Diktate über Whisper auf diesem PC.",
        "target_valid": "Gemerkte Zielstelle: {title} · vor Einfügen erneut geprüft",
        "target_none": "Kein sicheres Zielfeld. Text kopieren und selbst einfügen.",
        "btn_copy": "Text kopieren",
        "btn_paste": "In Zielfeld einfügen",
        "btn_save": "Audio + Text speichern…",
        "btn_discard": "Verwerfen…",
        "btn_export": "Audio exportieren…",
        "btn_export_test": "Audio exportieren (Test)…",
        "btn_pause": "Nach aktuellem Teil pausieren",
        "footer_hint": "Stoppen transkribiert automatisch und fügt ins gemerkte Feld ein. Gelb: Text liegt in der Zwischenablage.\nKlick auf den Pfeil klappt die Leiste schmal am Bildschirmrand ein. Kein Absenden per Enter.",
        "status_ready": "{shortcut}: Aufnahme starten/stoppen. Rechtsklick: Einstellungen.",
        "status_recovered": "{count} unterbrochene Aufnahme(n) wiederhergestellt. Rechtsklick auf den Ball öffnet das Fenster zum Prüfen.",
        "status_stopping": "Aufnahme wird sicher abgeschlossen…",
        "status_recording": "Aufnahme läuft. {shortcut} oder Ball beendet sie.",
        "status_record_failed": "Aufnahme konnte nicht starten ({error}). Mikrofon oder ffmpeg prüfen.",
        "status_threshold_invalid": "Auto-Grenze muss eine positive Sekundenzahl sein.",
        "status_no_audio": "Keine Audiodaten aufgenommen. Mikrofon im Fenster prüfen.",
        "status_transcribing": "Transkription läuft… Audio bleibt lokal gesichert.",
        "status_transcribing_part": "Teil {current}/{total} wird transkribiert…",
        "status_paused": "Pausiert. Audio und vorhandene Teilergebnisse bleiben gespeichert.",
        "status_empty_transcript": "Kein Text erkannt. Audio bleibt gespeichert.",
        "status_transcribed": "Transkription gespeichert.",
        "status_delivering": "Text wird in das gemerkte Zielfeld eingefügt…",
        "status_inserted": "Text eingefügt.",
        "status_probable": "Einfügen gesendet; Ziel bitte prüfen. Text auch kopiert.",
        "status_copied_paste": "Text kopiert. Im gewünschten Feld {paste_shortcut} drücken.",
        "status_processed": "Text verarbeitet.",
        "status_copied": "Text kopiert.",
        "status_saved": "Audio und vorhandener Text exportiert. Lokales Original bleibt erhalten.",
        "status_save_failed": "Speichern nicht vollständig ({error}). Existierende Dateien werden nicht ersetzt; Original bleibt lokal.",
        "status_discarded": "Lokale Aufnahme verworfen.",
        "status_already_exported": "Diese Aufnahme wurde bereits exportiert.",
        "status_exported": "Audio in den konfigurierten Export-Ordner exportiert.",
        "status_exported_test": "Audio in den isolierten Testordner exportiert.",
        "status_operation_failed": "Vorgang fehlgeschlagen ({error}). Aufnahme und Teilergebnisse bleiben lokal gespeichert; Fenster per Rechtsklick öffnen.",
        "status_wait_to_quit": "Bitte laufenden Teil abwarten; Wiederanlauf bleibt erhalten.",
        "status_already_running": "Dieser Sprachball-Speicher ist bereits geöffnet.",
        "dlg_replace_title": "Transkript ersetzen",
        "dlg_replace_body": "Den sichtbaren Text neu transkribieren? Vorher bei Bedarf speichern.",
        "dlg_save_filetype": "WAV-Audio",
        "dlg_discard_title": "Lokales Diktat verwerfen",
        "dlg_discard_body": "Diese lokale Aufnahme und ihr Text werden verworfen. Bereits exportierte Dateien bleiben bestehen. Wirklich verwerfen?",
        "dlg_export_title": "Audio-Export bestätigen",
        "dlg_export_body": "Diese WAV-Audioaufnahme in den konfigurierten Export-Ordner exportieren?\n\nEs wird nur die Audiodatei kopiert; der bearbeitete Text wird nicht mitgesendet.",
        "dlg_export_body_test": "Diese Audiodatei nur in den isolierten Testordner exportieren?",
        "menu_open": "Fenster öffnen",
        "menu_expand": "Ausklappen",
        "menu_collapse": "Am Rand einklappen",
        "menu_dock_left": "An linken Rand",
        "menu_dock_right": "An rechten Rand",
        "dock_rec": "REC",
        "dock_busy": "BUSY",
        "dock_ok": "OK",
        "dock_error": "FEHLER",
        "dock_copied": "KOPIE",
        "dock_check": "PRÜFEN",
        "dock_paused": "PAUSE",
        "dock_audio": "AUDIO",
        "dock_text": "TEXT",
        "dock_test": "TEST",
        "state_ready": "bereit",
        "state_empty": "leer",
        "state_recording": "Aufnahme",
        "err_bool_coord": "Bool ist keine Koordinate.",
        "err_finite_coord": "Koordinate muss endlich sein.",
        "err_positive_seconds": "Sekunden müssen eine positive endliche Zahl sein.",
        "err_ffmpeg_missing": "ffmpeg fehlt. Mit ‚winget install Gyan.FFmpeg‘ installieren oder in PATH aufnehmen.",
        "err_store_inside_watched": "Diktatspeicher muss außerhalb aller überwachten Export-Ordner liegen.",
        "err_invalid_session_id": "Ungültige Aufnahme-ID.",
        "err_recovered_capture": "Unterbrochene Aufnahme lokal wiederhergestellt; letzten Satz prüfen.",
        "err_changed_during_recovery": "Aufnahme wurde während der Wiederherstellung verändert.",
        "err_export_watched": "Zum Schreiben in den Export-Ordner bitte ‚Audio exportieren‘ nutzen.",
        "err_export_inside_store": "Exportziel außerhalb des internen Diktatspeichers wählen.",
        "err_select_mic": "Mikrofon auswählen.",
        "err_capture_still_stopping": "Audiostream stoppt noch; PCM bleibt für Wiederanlauf erhalten.",
        "err_capture_failed": "Aufnahme fehlgeschlagen; Mikrofon/Zugriff prüfen. PCM bleibt lokal.",
        "err_capture_aborted": "Audiostream unerwartet unterbrochen. Vorhandenes Audio ist lokal gerettet; Aufnahme abhören und letzten Satz prüfen.",
        "err_chunk_length": "Abschnittslänge muss zwischen 0 und 600 Sekunden liegen.",
        "err_wav_format": "Erwartet wird PCM mono 16 kHz 16 Bit.",
        "err_whisper_missing": "Whisper fehlt. ‚pip install openai-whisper torch‘ für lokale Transkription ausführen.",
        "err_whisper_model_missing": "Lokales Whisper-small-Modell fehlt und konnte nicht geladen werden. Ausführen: python -c \"import whisper; whisper.load_model('small')\".",
        "err_api_key_missing": "OPENAI_API_KEY fehlt in der Umgebung dieses Prozesses. OPENAI_API_KEY setzen und App neu starten.",
        "err_openai_pkg_missing": "Das OpenAI-Paket fehlt. ‚pip install openai‘ ausführen.",
        "err_unsupported_model": "Nicht unterstütztes Transkriptionsmodell.",
        "err_unsupported_mode": "Nicht unterstützter Transkriptionsmodus.",
        "err_audio_changed": "Audio hat sich geändert; bisherigen Transkriptionsstand nicht überschreiben.",
        "err_transcribe_interrupted": "Transkription unterbrochen. Aufnahme und Teilergebnisse bleiben lokal. Bei API kann der letzte Teil bereits berechnet sein; erneuter Versuch nur bewusst.",
        "err_threshold_nonnegative": "Lokale Zeitschwelle muss eine nichtnegative endliche Zahl sein.",
        "err_no_ready_audio": "Keine fertige Aufnahme zur Transkription.",
        "err_invalid_response": "Transkriptionsantwort enthält keinen Text.",
        "err_local_interrupted": "Lokale Transkription unterbrochen. Aufnahme und Teilergebnisse bleiben erhalten.",
        "err_export_confirm": "Audio-Export benötigt ausdrückliche Bestätigung.",
        "err_export_test_watched": "Testexport darf keinen konfigurierten Export-Ordner verwenden.",
        "err_export_default_only": "Export ist nur in den konfigurierten Export-Ordner zulässig.",
        "err_export_inactive": "Der konfigurierte Export-Ordner ist nicht aktiv. Kein Export ausgeführt.",
        "err_export_same_store": "Export-Ordner und Diktatspeicher müssen getrennt sein.",
        "err_export_no_audio": "Keine fertige Aufnahme zum Export.",
        "err_export_conflict": "Abweichende Exportdatei bereits vorhanden.",
        "err_cli_fixture_requires_test": "--fixture-audio erfordert --test-mode.",
        "err_cli_test_requires_isolated": "--test-mode erfordert einen isolierten --agent-inbox-Ordner.",
        "win_required": "Windows erforderlich.",
        "win_target_no_reply": "Zielfeld antwortet nicht; bitte selbst einfügen.",
        "win_clip_no_mem": "Zwischenablage-Speicher fehlt.",
        "win_clip_lock_failed": "Zwischenablage-Speicher nicht verfügbar.",
        "win_clip_busy": "Zwischenablage ist belegt; erneut versuchen.",
        "win_clip_failed": "Kopieren fehlgeschlagen.",
        "win_target_unsafe": "Zielfeld nicht mehr sicher. Text kopieren und selbst einfügen.",
        "win_target_activate": "Ziel kann nicht aktiviert werden. Text wurde kopiert.",
        "win_target_changed": "Ziel hat sich geändert. Text wurde kopiert.",
        "win_focus_attach": "Zielfeld-Fokus kann nicht sicher verbunden werden. Text wurde kopiert.",
        "win_focus_detach": "Zielfeld-Fokusverbindung konnte nicht bestätigt getrennt werden. Text wurde kopiert; bitte selbst einfügen.",
        "win_focus_changed": "Fokus hat sich geändert. Text wurde kopiert; bitte selbst einfügen.",
        "win_uia_unavailable": "Windows-Zielprüfung nicht verfügbar.",
        "win_native_no_reply": "Zielfeld antwortet nicht.",
        "win_native_unsafe": "Zielfeld nicht mehr sicher.",
        "win_native_too_long": "Zielfeld zu lang.",
        "win_native_multiline": "Mehrzeilige Auswahl nicht eindeutig.",
        "win_native_bad_sel": "Ungültige Auswahl.",
        "win_native_detach": "Fokusverbindung nicht getrennt.",
        "win_deliver_unreachable": "Zielfeld nicht sicher erreichbar. Text bleibt im Fenster erhalten.",
        "win_deliver_uncertain": "Einfügen konnte nicht überprüft werden. Bitte Zielfeld prüfen.",
        "win_deliver_inserted": "Text eingefügt.",
        "win_deliver_copied": "Text kopiert – {paste_shortcut}.",
        "win_deliver_copy_failed": "Einfügen und Kopieren fehlgeschlagen. Text bleibt im Fenster erhalten.",
        "win_deliver_empty": "Kein Text zum Einfügen.",
        "win_hotkey_timeout": "Shortcut-Registrierung antwortet nicht.",
        "win_hotkey_failed": "{shortcut}: Shortcut nicht registriert (Windows-Fehler {code}). Aufnahme über den Ball starten.",
    },
}

_active_language: str | None = None


def get_language() -> str:
    global _active_language
    if _active_language not in SUPPORTED_UI_LANGUAGES:
        _active_language = detect_windows_ui_language()
    return _active_language


def set_language(lang: str) -> str:
    global _active_language
    _active_language = lang if lang in SUPPORTED_UI_LANGUAGES else "en"
    return _active_language


def t(key: str, lang: str | None = None, **kwargs) -> str:
    active = lang if lang in SUPPORTED_UI_LANGUAGES else get_language()
    template = STRINGS[active][key]
    return template.format(**kwargs) if kwargs else template
