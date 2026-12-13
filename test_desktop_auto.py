"""Offline automatic-routing contracts. Never contacts a provider or microphone."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
import wave
from unittest.mock import patch

import desktop_core as core


class Client:
    def __init__(self, fail_at=None, after_call=None):
        self.calls, self.closed = [], False
        self.fail_at, self.after_call = fail_at, after_call
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        with wave.open(kwargs["file"], "rb") as audio:
            self.calls.append({"frames": audio.getnframes(),
                               **{k: v for k, v in kwargs.items() if k != "file"}})
        if self.after_call:
            self.after_call()
        if len(self.calls) == self.fail_at:
            raise ConnectionError("FAKE_SECRET_MUST_NOT_LEAK")
        return SimpleNamespace(text="API " + str(len(self.calls)))

    def close(self):
        self.closed = True


class AutomaticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = core.Store(self.root / "drafts")
        self.session = self.store.new()

    def tearDown(self):
        self.temp.cleanup()

    def audio(self, seconds):
        folder = self.store.folder(self.session)
        (folder / "capture.pcm").write_bytes(bytes(round(seconds * core.RATE) * core.SAMPLE_BYTES))
        self.store.finalize(self.session)
        return folder / "audio.wav"

    def run_state(self, selected="gpt-transcribe"):
        return self.session["transcriptions"]["automatic"]["runs"][selected]

    def test_inclusive_sixty_second_boundary_and_real_wav_duration(self):
        self.audio(60)
        self.session["seconds"] = 9999  # Routing trusts actual finalized audio.
        with patch.object(core, "local_text", return_value="lokal") as local, patch.object(core, "api_client") as api:
            self.assertEqual(core.transcribe_automatic(self.store, self.session), "lokal")
        local.assert_called_once()
        api.assert_not_called()
        self.assertEqual(self.session["automatic_strategy"]["selected_model"], "local")
        self.audio(60 + 1 / core.RATE)
        self.session["transcriptions"] = {}
        client = Client()
        with patch.object(core, "local_text") as local:
            core.transcribe_automatic(self.store, self.session, client=client)
        self.assertGreater(len(client.calls), 0)
        local.assert_not_called()
        self.assertTrue(client.closed)

    def test_configurable_threshold_and_explicit_overrides(self):
        self.audio(2)
        with patch.object(core, "local_text", return_value="lokal"), patch.object(core, "api_client") as api:
            core.transcribe_automatic(self.store, self.session, mode="local", threshold_seconds=0)
        api.assert_not_called()
        client = Client()
        core.transcribe_automatic(self.store, self.session, mode="gpt-transcribe", client=client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(set(self.session["transcriptions"]["automatic"]["runs"]), {"local", "gpt-transcribe"})
        self.assertEqual(self.session["text"], "API 1")

    def test_181_seconds_chunked_bounded_lossless_and_costed(self):
        source = self.audio(181)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        client = Client()
        progress = []
        core.transcribe_automatic(self.store, self.session, client=client,
                                  progress=lambda i, n: progress.append((i, n)), chunk_seconds=60)
        state = self.run_state()
        self.assertGreaterEqual(len(client.calls), 4)
        self.assertEqual(sum(c["frames"] for c in client.calls), 181 * core.RATE)
        self.assertTrue(all(c["frames"] <= 60 * core.RATE for c in client.calls))
        self.assertEqual(progress, [(i, len(client.calls)) for i in range(len(client.calls))])
        for call in client.calls:
            self.assertEqual({k: v for k, v in call.items() if k != "frames"},
                             {"model": "gpt-transcribe", "languages": ["de"], "response_format": "json"})
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)
        self.assertTrue(source.with_name("capture.pcm").exists())
        self.assertFalse(source.with_name("chunk.wav").exists())
        self.assertAlmostEqual(sum(a["estimated_usd"] for a in state["attempts"]), 181 / 60 * 0.0045)
        self.assertAlmostEqual(core.cost_info(self.session, "gpt-transcribe")["attempt_estimate_usd"], 181 / 60 * 0.0045)
        self.assertEqual(self.session["automatic_strategy"]["status"], "complete")

    def test_failure_falls_back_once_keeps_api_parts_and_sanitizes_errors(self):
        self.audio(181)
        client = Client(fail_at=2)
        with patch.object(core, "local_text", return_value="lokaler Rest") as local:
            text = core.transcribe_automatic(self.store, self.session, client=client)
        state = self.run_state()
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(local.call_count, len(state["plan"]) - 1)
        self.assertEqual(state["part_models"]["0"], "gpt-transcribe")
        self.assertTrue(all(model == "local" for key, model in state["part_models"].items() if key != "0"))
        self.assertTrue(text.startswith("API 1\n\n"))
        self.assertTrue(state["fallback_used"])
        persisted = (self.store.folder(self.session) / "session.json").read_text(encoding="utf-8")
        self.assertNotIn("FAKE_SECRET", persisted)
        self.assertEqual([a["status"] for a in state["attempts"][:3]], ["complete", "failed_or_unknown", "complete"])
        self.assertGreater(core.cost_info(self.session, "gpt-transcribe")["uncertain_seconds"], 0)

    def test_missing_key_local_fallback_has_zero_charge(self):
        self.audio(61)
        with patch.object(core, "api_client", side_effect=RuntimeError("FAKE_SECRET_MUST_NOT_LEAK")) as api, patch.object(core, "local_text", return_value="lokal"):
            core.transcribe_automatic(self.store, self.session)
        api.assert_called_once()
        self.assertEqual(self.run_state()["attempts"][0]["status"], "failed_before_request")
        self.assertEqual(core.cost_info(self.session, "gpt-transcribe")["attempt_estimate_usd"], 0)
        self.assertEqual(core.cost_info(self.session, "gpt-transcribe")["uncertain_seconds"], 0)

    def test_cancel_resume_uses_saved_plan_and_skips_successful_parts(self):
        self.audio(181)
        cancel = threading.Event()
        first = Client(after_call=cancel.set)
        core.transcribe_automatic(self.store, self.session, client=first, cancel=cancel)
        self.assertEqual(len(first.calls), 1)
        self.assertEqual(self.session["automatic_strategy"]["status"], "cancelled")
        self.session = self.store.sessions()[0]  # Simulate a process restart.
        second = Client()
        core.transcribe_automatic(self.store, self.session, client=second, chunk_seconds=10)
        self.assertEqual(len(first.calls) + len(second.calls), len(self.run_state()["plan"]))
        self.assertEqual(self.session["automatic_strategy"]["chunk_seconds"], 60)
        third = Client()
        core.transcribe_automatic(self.store, self.session, client=third)
        self.assertEqual(third.calls, [])

    def test_cancel_before_first_request_including_progress_callback(self):
        self.audio(61)
        cancel = threading.Event()
        client = Client()
        core.transcribe_automatic(self.store, self.session, client=client, cancel=cancel,
                                  progress=lambda *_: cancel.set())
        self.assertEqual(client.calls, [])
        self.assertEqual(self.run_state()["attempts"], [])
        self.assertEqual(self.session["automatic_strategy"]["status"], "cancelled")

    def test_crash_in_flight_resumes_locally_without_reupload(self):
        self.audio(61)
        cancel = threading.Event()
        cancel.set()
        core.transcribe_automatic(self.store, self.session, cancel=cancel)
        state = self.run_state()
        frames = state["plan"][0][1]
        state["attempts"].append({"part": 0, "model": "gpt-transcribe", "status": "in_flight",
                                  "seconds": frames / core.RATE, "estimated_usd": frames / core.RATE / 60 * .0045})
        self.store.save(self.session)
        self.session = self.store.sessions()[0]
        with patch.object(core, "api_client") as api, patch.object(core, "local_text", return_value="lokal"):
            core.transcribe_automatic(self.store, self.session)
        api.assert_not_called()
        self.assertTrue(self.run_state()["fallback_used"])

    def test_local_failure_preserves_partial_and_can_resume(self):
        source = self.audio(181)
        client = Client(fail_at=2)
        with patch.object(core, "local_text", side_effect=RuntimeError("FAKE_SECRET_MUST_NOT_LEAK")):
            with self.assertRaisesRegex(RuntimeError, "Teilergebnisse") as error:
                core.transcribe_automatic(self.store, self.session, client=client)
        self.assertNotIn("FAKE_SECRET", str(error.exception))
        self.assertEqual(self.session["text"], "API 1")
        self.assertTrue(source.exists())
        self.assertEqual(self.session["automatic_strategy"]["status"], "failed")
        with patch.object(core, "local_text", return_value="fortgesetzt"), patch.object(core, "api_client") as api:
            core.transcribe_automatic(self.store, self.session)
        api.assert_not_called()
        self.assertEqual(len(self.run_state()["parts"]), len(self.run_state()["plan"]))

    def test_changed_audio_and_invalid_settings_preserve_state(self):
        self.audio(2)
        with patch.object(core, "local_text", return_value="alt"):
            core.transcribe_automatic(self.store, self.session)
        saved = json.dumps(self.session["transcriptions"], sort_keys=True)
        self.audio(3)
        with self.assertRaises(ValueError):
            core.transcribe_automatic(self.store, self.session)
        self.assertEqual(saved, json.dumps(self.session["transcriptions"], sort_keys=True))
        for settings in ({"mode": "unknown"}, {"threshold_seconds": -1}, {"threshold_seconds": float("nan")},
                         {"chunk_seconds": 0}, {"chunk_seconds": 601}, {"chunk_seconds": float("inf")}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                core.transcribe_automatic(self.store, self.session, **settings)


if __name__ == "__main__":
    unittest.main(verbosity=2)
