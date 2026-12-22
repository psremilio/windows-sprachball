"""Tests for EN/DE localization, spoken language settings, setup hints, and neutral export."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import string
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

import desktop
import desktop_core as core
import desktop_i18n as i18n
import desktop_windows as win


class I18nCatalogTests(unittest.TestCase):
    def test_en_and_de_have_identical_keys_nonempty_values_and_matching_placeholders(self):
        en = i18n.STRINGS["en"]
        de = i18n.STRINGS["de"]
        self.assertEqual(set(en.keys()), set(de.keys()))
        formatter = string.Formatter()
        for key in sorted(en):
            self.assertTrue(en[key].strip(), f"Empty EN string for {key}")
            self.assertTrue(de[key].strip(), f"Empty DE string for {key}")
            en_fields = {f for _, f, _, _ in formatter.parse(en[key]) if f is not None}
            de_fields = {f for _, f, _, _ in formatter.parse(de[key]) if f is not None}
            self.assertEqual(en_fields, de_fields, f"Placeholder mismatch for {key}")

    def test_english_catalog_has_no_german_ui_words_and_export_is_neutral(self):
        en_all = "\n".join(i18n.STRINGS["en"].values())
        german_words = [
            "Aufnahme", "Einstellungen", "Zwischenablage", "Verwerfen", "Speichern",
            "Strg", "Leertaste", "Fehler", "Kopie", "Prüfen", "Beenden",
            "Oberfläche", "Mikrofon", "Zielfeld", "Transkribieren", "Wächter",
            "übergeben", "Sprachnotizen", "Diktat", "Deutsch",
        ]
        for word in german_words:
            self.assertNotRegex(
                en_all,
                rf"\b{re.escape(word)}\b",
                f"German word '{word}' found in English strings",
            )
        for lang in ("en", "de"):
            combined = "\n".join(i18n.STRINGS[lang].values())
            for legacy in ("An Agent übergeben", "Sprachnotizen", "Wächter", "Agent-Auftrag"):
                self.assertNotIn(legacy, combined)

    def test_spoken_languages_list_order_and_labels(self):
        codes = [c for c, _, _ in i18n.SPOKEN_LANGUAGES]
        self.assertEqual(codes[0], "auto")
        self.assertIn("en", codes)
        self.assertIn("de", codes)
        self.assertGreaterEqual(len(codes), 10)
        for code, en_label, de_label in i18n.SPOKEN_LANGUAGES:
            self.assertTrue(en_label.strip())
            self.assertTrue(de_label.strip())
            self.assertEqual(i18n.spoken_language_label(code, "en"), en_label)
            self.assertEqual(i18n.spoken_language_label(code, "de"), de_label)


class LanguageDetectionAndHotkeyTests(unittest.TestCase):
    def tearDown(self):
        i18n.set_language(i18n.detect_windows_ui_language())

    def test_windows_ui_language_detection_german_vs_other(self):
        for lang_id in (0x0407, 0x0807, 0x0C07, 0x1007):  # de-DE, de-CH, de-AT, de-LU
            with patch.object(i18n, "_windows_ui_lang_id", return_value=lang_id):
                self.assertEqual(i18n.detect_windows_ui_language(), "de")
        for lang_id in (0x0409, 0x0809, 0x040C, 0x0411, 0x0415, 0x0C0A):  # en, fr, ja, pl, es
            with patch.object(i18n, "_windows_ui_lang_id", return_value=lang_id):
                self.assertEqual(i18n.detect_windows_ui_language(), "en")
        with patch.object(i18n, "_windows_ui_lang_id", return_value=None), \
             patch.object(i18n, "_system_locale_name", return_value="de_DE"):
            self.assertEqual(i18n.detect_windows_ui_language(), "de")
        with patch.object(i18n, "_windows_ui_lang_id", return_value=None), \
             patch.object(i18n, "_system_locale_name", return_value="fr_FR"):
            self.assertEqual(i18n.detect_windows_ui_language(), "en")

    def test_resolve_ui_language_priority(self):
        self.assertEqual(i18n.resolve_ui_language(saved="de", cli="en", detector=lambda: "de"), "en")
        self.assertEqual(i18n.resolve_ui_language(saved="en", cli=None, detector=lambda: "de"), "en")
        self.assertEqual(i18n.resolve_ui_language(saved=None, cli=None, detector=lambda: "de"), "de")
        self.assertEqual(i18n.resolve_ui_language(saved=None, cli=None, detector=lambda: "en"), "en")

    def test_hotkey_names_match_language(self):
        self.assertEqual(i18n.format_hotkey("Ctrl+Alt+F9", "en"), "Ctrl+Alt+F9")
        self.assertEqual(i18n.format_hotkey("Ctrl+Alt+Space", "en"), "Ctrl+Alt+Space")
        self.assertEqual(i18n.format_hotkey("Ctrl+V", "en"), "Ctrl+V")
        self.assertEqual(i18n.format_hotkey("Ctrl+Alt+F9", "de"), "Strg+Alt+F9")
        self.assertEqual(i18n.format_hotkey("Ctrl+Alt+Space", "de"), "Strg+Alt+Leertaste")
        self.assertEqual(i18n.format_hotkey("Ctrl+V", "de"), "Strg+V")

    def test_deliver_text_copied_message_uses_localized_shortcut(self):
        with patch.object(win, "clipboard_copy"):
            i18n.set_language("en")
            res_en = win.deliver_text(None, "hello")
            self.assertIn("Ctrl+V", res_en["message"])
            self.assertNotIn("Strg", res_en["message"])
            i18n.set_language("de")
            res_de = win.deliver_text(None, "hallo")
            self.assertIn("Strg+V", res_de["message"])


class SpokenLanguageAndSettingsTests(unittest.TestCase):
    def test_new_user_defaults_to_auto_and_env_or_saved_is_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = desktop.load_settings(root, SimpleNamespace())
            self.assertIsNone(settings["ui_language"])
            self.assertIsNone(settings["spoken_language"])
            self.assertEqual(desktop.effective_spoken_language(settings, env={}), "auto")
            self.assertEqual(
                desktop.effective_spoken_language(settings, env={"SPRACHBALL_LANGUAGE": "de"}),
                "de",
            )
            self.assertEqual(
                desktop.effective_spoken_language(settings, env={"SPRACHBALL_LANGUAGE": ""}),
                "auto",
            )

            # Saved UI choice persists and wins over env
            settings["spoken_language"] = "fr"
            settings["ui_language"] = "en"
            core.atomic_json(root / "settings.json", settings)
            reloaded = desktop.load_settings(root, SimpleNamespace())
            self.assertEqual(reloaded["spoken_language"], "fr")
            self.assertEqual(reloaded["ui_language"], "en")
            self.assertEqual(
                desktop.effective_spoken_language(reloaded, env={"SPRACHBALL_LANGUAGE": "de"}),
                "fr",
            )

            # CLI --ui-language overrides saved setting
            overridden = desktop.load_settings(root, SimpleNamespace(ui_language="de"))
            self.assertEqual(overridden["ui_language"], "de")

    def test_api_and_local_transcription_respect_auto_and_explicit_spoken_language(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = core.Store(root / "drafts")
            session = store.new()
            pcm = store.folder(session) / "capture.pcm"
            pcm.write_bytes(bytes(core.RATE * core.SAMPLE_BYTES * 2))
            store.finalize(session)

            calls = []

            class FakeClient:
                def __init__(self):
                    self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self.create))

                def create(self, **kwargs):
                    calls.append({k: v for k, v in kwargs.items() if k != "file"})
                    return SimpleNamespace(text="hello")

                def close(self):
                    pass

            # Auto-detect omits 'languages'
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SPRACHBALL_LANGUAGE", None)
                core.transcribe_automatic(store, session, mode="gpt-transcribe", client=FakeClient(), language="auto")
            self.assertEqual(calls[-1], {"model": "gpt-transcribe", "response_format": "json"})

            # Changing spoken language on a completed session re-transcribes with new language
            core.transcribe_automatic(store, session, mode="gpt-transcribe", client=FakeClient(), language="en")
            self.assertEqual(calls[-1], {"model": "gpt-transcribe", "languages": ["en"], "response_format": "json"})

            # SPRACHBALL_LANGUAGE env var still applies when language=None
            session2 = store.new()
            (store.folder(session2) / "capture.pcm").write_bytes(bytes(core.RATE * core.SAMPLE_BYTES * 2))
            store.finalize(session2)
            with patch.dict(os.environ, {"SPRACHBALL_LANGUAGE": "de"}):
                core.transcribe_automatic(store, session2, mode="gpt-transcribe", client=FakeClient())
            self.assertEqual(calls[-1], {"model": "gpt-transcribe", "languages": ["de"], "response_format": "json"})


class SetupHintTests(unittest.TestCase):
    def test_setup_hints_cover_missing_ffmpeg_key_and_whisper(self):
        ready = {"ffmpeg": True, "whisper": True, "whisper_model": True, "openai": True, "api_key": True}
        self.assertIsNone(core.setup_hint_key("auto", ready))
        self.assertIsNone(core.setup_hint_key("local", ready))
        self.assertIsNone(core.setup_hint_key("gpt-transcribe", ready))

        no_ffmpeg = dict(ready, ffmpeg=False)
        self.assertEqual(core.setup_hint_key("auto", no_ffmpeg), "hint_ffmpeg_missing")
        self.assertEqual(core.setup_hint_key("local", no_ffmpeg), "hint_ffmpeg_missing")

        no_key = dict(ready, api_key=False)
        self.assertEqual(core.setup_hint_key("gpt-transcribe", no_key), "hint_api_key_missing")
        self.assertEqual(core.setup_hint_key("auto", no_key), "hint_auto_key_missing")
        self.assertIsNone(core.setup_hint_key("local", no_key))

        no_whisper = dict(ready, whisper=False)
        self.assertEqual(core.setup_hint_key("local", no_whisper), "hint_whisper_missing")
        self.assertEqual(core.setup_hint_key("auto", no_whisper), "hint_auto_whisper_missing")
        self.assertIsNone(core.setup_hint_key("gpt-transcribe", no_whisper))

        no_both = dict(ready, whisper=False, api_key=False)
        self.assertEqual(core.setup_hint_key("auto", no_both), "hint_both_missing")

        no_model = dict(ready, whisper_model=False)
        self.assertEqual(core.setup_hint_key("local", no_model), "hint_whisper_model_missing")
        self.assertEqual(core.setup_hint_key("auto", no_model), "hint_whisper_model_missing")


class PanelUiIntegrationTests(unittest.TestCase):
    def _build_app(self, root: Path, ui_lang="en", export_dir=None, fixture=True):
        root.mkdir(parents=True, exist_ok=True)
        env_patch = {"OPENAI_API_KEY": ""}
        if export_dir is not None:
            env_patch["SPRACHBALL_EXPORT_DIR"] = str(export_dir)
        fixture_path = root / "fixture.wav" if fixture else None
        args = SimpleNamespace(
            data_dir=root / "data",
            agent_inbox=root / "export",
            test_mode=bool(fixture),
            fixture_audio=fixture_path,
            show_panel=False,
            hotkey="Ctrl+Alt+Space",
            ui_language=ui_lang,
            mode=None,
            auto_threshold_seconds=None,
            chunk_seconds=None,
            edge="right",
            collapsed=False,
        )
        if fixture_path is not None:
            with wave.open(str(fixture_path), "wb") as wf:
                wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wf.writeframes(bytes(16000 * 2))
        env = dict(os.environ)
        env.pop("SPRACHBALL_EXPORT_DIR", None)
        env.pop("SPRACHBALL_LANGUAGE", None)
        env.update(env_patch)
        with patch.dict(os.environ, env, clear=True), \
             patch.object(desktop.win, "Hotkey", return_value=Mock(close=Mock())), \
             patch.object(desktop, "audio_devices", return_value=[]):
            app = desktop.App(args)
        app.root.withdraw()
        app.panel.withdraw()
        app.root.update_idletasks()
        return app

    def _collect_widget_texts(self, widget) -> list[str]:
        texts = []
        for attr in ("text",):
            try:
                val = widget.cget(attr)
                if isinstance(val, str) and val.strip():
                    texts.append(val)
            except Exception:
                pass
        for child in widget.winfo_children():
            texts.extend(self._collect_widget_texts(child))
        return texts

    def test_export_button_hidden_without_env_and_neutral_with_env(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = self._build_app(root / "no_export", ui_lang="en", export_dir=None)
            try:
                self.assertFalse(app.export_enabled)
                self.assertIsNone(app.agent_btn)
                texts = "\n".join(self._collect_widget_texts(app.panel))
                self.assertNotIn("Export audio", texts)
                self.assertNotIn("Agent", texts)
            finally:
                app.quit()

            app2 = self._build_app(root / "with_export", ui_lang="en", export_dir=root / "out")
            try:
                self.assertTrue(app2.export_enabled)
                self.assertIsNotNone(app2.agent_btn)
                self.assertIn("Export audio", app2.agent_btn.cget("text"))
                self.assertNotIn("Agent", app2.agent_btn.cget("text"))
                app2.ui_lang_var.set("de")
                app2.on_ui_language_change()
                self.assertIn("Audio exportieren", app2.agent_btn.cget("text"))
                self.assertNotIn("Agent", app2.agent_btn.cget("text"))
            finally:
                app2.quit()

    def test_live_language_switch_persists_and_keeps_english_free_of_german(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = self._build_app(root, ui_lang="en", export_dir=None)
            try:
                self.assertEqual(app.ui_lang, "en")
                self.assertEqual(app.spoken_lang, "auto")
                self.assertEqual(app.spoken_combo.get(), "Auto-detect")
                self.assertIn("Ctrl+Alt+Space", app.status.get())

                # No API key input Entry widget (only the threshold Entry exists)
                entries = []

                def find_entries(w):
                    if w.winfo_class() in ("TEntry", "Entry"):
                        entries.append(w)
                    for ch in w.winfo_children():
                        find_entries(ch)

                find_entries(app.panel)
                self.assertEqual(len(entries), 1)

                # Switch spoken language to German, then switch UI to DE and back to EN
                de_idx = app._spoken_codes.index("de")
                app.spoken_combo.current(de_idx)
                app.on_spoken_language_change()
                self.assertEqual(app.spoken_lang, "de")

                app.ui_lang_var.set("de")
                app.on_ui_language_change()
                self.assertEqual(app.spoken_combo.get(), "Deutsch (de)")
                self.assertIn("Strg+Alt+Leertaste", app.status.get())
                saved = json.loads((root / "data" / "settings.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["ui_language"], "de")
                self.assertEqual(saved["spoken_language"], "de")

                app.ui_lang_var.set("en")
                app.on_ui_language_change()
                self.assertEqual(app.spoken_combo.get(), "German (de)")
                self.assertIn("Ctrl+Alt+Space", app.status.get())
                en_texts = "\n".join(self._collect_widget_texts(app.panel))
                for word in ("Aufnahme", "Strg", "Leertaste", "Oberfläche", "Verwerfen", "Deutsch", "Agent"):
                    self.assertNotIn(word, en_texts)
            finally:
                app.quit()

    def test_missing_ffmpeg_does_not_crash_startup_and_shows_actionable_hint(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            missing_status = {"ffmpeg": False, "whisper": True, "whisper_model": True, "openai": True, "api_key": False}
            with patch.object(desktop, "audio_devices", side_effect=core.SetupError(i18n.t("err_ffmpeg_missing", "en"), "err_ffmpeg_missing")), \
                 patch.object(desktop, "runtime_status", return_value=missing_status):
                app = self._build_app(root, ui_lang="en", fixture=False)
                try:
                    self.assertIn("ffmpeg", app.setup_hint.get().lower())
                    self.assertIn("winget install Gyan.FFmpeg", app.setup_hint.get())
                    app.ui_lang_var.set("de")
                    app.on_ui_language_change()
                    self.assertIn("ffmpeg fehlt", app.setup_hint.get())
                finally:
                    app.quit()

    def test_missing_key_and_missing_whisper_model_raise_clean_setup_error(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}, clear=False):
            i18n.set_language("en")
            with self.assertRaises(core.SetupError) as err:
                core.api_client()
            self.assertIn("OPENAI_API_KEY", str(err.exception))

        with tempfile.TemporaryDirectory() as folder:
            empty_cache = Path(folder) / "empty-cache"
            fake_whisper = SimpleNamespace(load_model=Mock())
            fake_torch = SimpleNamespace(set_num_threads=Mock())
            with patch.object(core, "_local_model", None), \
                 patch.dict(os.environ, {"XDG_CACHE_HOME": str(empty_cache), "SPRACHBALL_NO_MODEL_DOWNLOAD": "1"}, clear=False), \
                 patch.dict("sys.modules", {"whisper": fake_whisper, "torch": fake_torch}):
                i18n.set_language("en")
                with self.assertRaises(core.SetupError) as err:
                    core.local_text(Path(folder) / "audio.wav")
                self.assertIn("whisper.load_model('small')", str(err.exception))
                fake_whisper.load_model.assert_not_called()

    def test_local_text_omits_language_on_auto_and_passes_explicit_language(self):
        captured = []

        class FakeModel:
            def transcribe(self, audio_input, **kwargs):
                captured.append(kwargs)
                return {"text": "Synthetic output"}

        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "sample.wav"
            with wave.open(str(wav), "wb") as wf:
                wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                wf.writeframes(bytes(16000 * 2))
            with patch.object(core, "_local_model", FakeModel()), \
                 patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SPRACHBALL_LANGUAGE", None)
                self.assertEqual(core.local_text(wav, language="auto"), "Synthetic output")
                self.assertNotIn("language", captured[-1])
                self.assertEqual(core.local_text(wav, language="en"), "Synthetic output")
                self.assertEqual(captured[-1].get("language"), "en")
                os.environ["SPRACHBALL_LANGUAGE"] = "de"
                self.assertEqual(core.local_text(wav, language="auto"), "Synthetic output")
                self.assertNotIn("language", captured[-1])
                self.assertEqual(core.local_text(wav), "Synthetic output")
                self.assertEqual(captured[-1].get("language"), "de")


if __name__ == "__main__":
    unittest.main(verbosity=2)
