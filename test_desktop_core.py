"""Cost-free contract tests; all audio and inboxes are synthetic/isolated."""
import json
import io
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
import wave
from unittest.mock import patch, Mock

import desktop_core as core


class Stub:
    def __init__(self, fail_at=None):
        self.calls, self.fail_at = [], fail_at
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append({k:v for k,v in kw.items() if k != "file"})
        with wave.open(kw["file"], "rb") as f:
            assert f.getnframes() <= 600 * 16000
        if len(self.calls) == self.fail_at:
            raise ConnectionError("FAKE secret never persist me")
        return SimpleNamespace(text="Synthetischer Teil " + str(len(self.calls)))


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = core.Store(self.root / "drafts")
        self.s = self.store.new()

    def tearDown(self):
        self.tmp.cleanup()

    def audio(self, seconds=2):
        p = self.store.folder(self.s) / "capture.pcm"
        # Synthetic silence, no private microphone or user audio.
        with p.open("wb") as f:
            for _ in range(seconds):
                f.write(bytes(core.RATE * core.SAMPLE_BYTES))
        self.store.finalize(self.s)
        return self.store.folder(self.s) / "audio.wav"

    def test_partial_pcm_crash_recovery_and_odd_byte(self):
        raw = self.store.folder(self.s) / "capture.pcm"
        raw.write_bytes(bytes(64001))
        recovered = self.store.recover()
        self.assertEqual(recovered, [self.s["id"]])
        loaded = self.store.sessions()[0]
        self.assertEqual(loaded["seconds"], 2)
        self.assertEqual(raw.stat().st_size, 64001)
        with wave.open(str(raw.with_name("audio.wav"))) as f:
            self.assertEqual(f.getnframes(), 32000)
        self.assertEqual(self.store.recover(), [])

    def test_atomic_metadata_retries_only_transient_rename(self):
        original = core.os.replace
        attempts = []
        def temporarily_locked(source, target):
            attempts.append(str(target))
            if len(attempts) < 3:
                raise PermissionError("Own synthetic Windows sharing violation")
            return original(source,target)
        p = self.root / "metadata.json"
        with patch.object(core.os,"replace",side_effect=temporarily_locked), patch.object(core.time,"sleep"):
            core.atomic_json(p,{"synthetic":True})
        self.assertEqual(len(attempts),3)
        self.assertEqual(json.loads(p.read_text(encoding="utf-8")),{"synthetic":True})

    def synthetic_capture_stop(self, poll_result, exit_code, fixture):
        (self.store.folder(self.s)/"capture.pcm").write_bytes(bytes(64000))
        capture = object.__new__(core.Capture)
        capture.store, capture.session = self.store, self.s
        capture.error, capture.is_fixture = None, fixture
        capture.log = io.BytesIO()
        capture.process = SimpleNamespace(poll=Mock(return_value=poll_result), terminate=Mock(),
                                          wait=Mock(return_value=exit_code))
        capture.thread = SimpleNamespace(join=Mock(), is_alive=Mock(return_value=False))
        capture.stop()
        self.assertEqual(self.s["seconds"],2)
        self.assertTrue((self.store.folder(self.s)/"audio.wav").exists())
        return capture

    def test_nonempty_microphone_stream_abort_warns_and_preserves_audio(self):
        capture = self.synthetic_capture_stop(1,1,False)
        self.assertEqual(self.s["capture_end"],"unexpected_stream_end")
        self.assertRegex(self.s["capture_error"], r"(unterbrochen|unexpectedly)")
        capture.process.terminate.assert_not_called()

    def test_normal_manual_stop_ignores_expected_termination_exit_code(self):
        capture = self.synthetic_capture_stop(None,1,False)
        self.assertEqual(self.s["capture_end"],"manual_stop")
        self.assertIsNone(self.s["capture_error"])
        capture.process.terminate.assert_called_once()

    def test_regular_fixture_eof_is_not_microphone_abort(self):
        self.synthetic_capture_stop(0,0,True)
        self.assertEqual(self.s["capture_end"],"fixture_end")
        self.assertIsNone(self.s["capture_error"])

    def test_abnormal_fixture_eof_warns_as_stream_abort(self):
        self.synthetic_capture_stop(1,1,True)
        self.assertEqual(self.s["capture_end"],"unexpected_stream_end")
        self.assertIsNotNone(self.s["capture_error"])

    def test_chunking_more_than_twenty_minutes_bounded_and_lossless(self):
        p = self.audio(1237)
        parts = core.chunks(p)
        self.assertGreaterEqual(len(parts), 3)
        self.assertEqual(sum(n for _,n in parts), 1237 * core.RATE)
        for i,(start,n) in enumerate(parts):
            self.assertLessEqual(n, 600 * core.RATE)
            self.assertEqual(start, sum(x[1] for x in parts[:i]))
            out = self.root / "chunk.wav"
            core.write_chunk(p, out, start, n)
            self.assertLess(out.stat().st_size, 25_000_000)

    def test_api_contract_retry_resume_and_no_error_body_leak(self):
        self.audio(1237)
        stub = Stub(fail_at=2)
        with self.assertRaises(RuntimeError):
            core.transcribe(self.store, self.s, "gpt-transcribe", client=stub)
        persisted = json.loads((self.store.folder(self.s)/"session.json").read_text(encoding="utf-8"))
        self.assertEqual(len(persisted["transcriptions"]["gpt-transcribe"]["parts"]), 1)
        self.assertNotIn("FAKE secret", json.dumps(persisted))
        resume = Stub()
        core.transcribe(self.store, persisted, "gpt-transcribe", client=resume)
        self.assertEqual(len(resume.calls), 2)
        self.assertEqual(resume.calls[0], {"model":"gpt-transcribe", "response_format":"json"})
        again = Stub()
        core.transcribe(self.store, persisted, "gpt-transcribe", client=again)
        self.assertEqual(again.calls, [])
        cost = core.cost_info(persisted, "gpt-transcribe")
        self.assertGreater(cost["uncertain_seconds"], 0)
        self.assertAlmostEqual(cost["completed_seconds"], 1237)

    def test_cancellation_keeps_complete_parts(self):
        self.audio(1237)
        cancel = threading.Event()
        def progress(i,n):
            cancel.set()
        stub = Stub()
        core.transcribe(self.store, self.s, "gpt-transcribe", client=stub, progress=progress, cancel=cancel)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(len(self.s["transcriptions"]["gpt-transcribe"]["parts"]), 1)

    def test_handoff_explicit_isolated_idempotent(self):
        self.audio()
        inbox = self.root / "isolated-inbox"
        with self.assertRaises(PermissionError):
            core.handoff(self.store, self.s, inbox, test_mode=True)
        self.assertFalse(inbox.exists())
        target = core.handoff(self.store, self.s, inbox, confirmed=True, test_mode=True)
        self.assertEqual(list(inbox.glob("*.wav")), [target])
        self.assertEqual(core.handoff(self.store, self.s, inbox, confirmed=True, test_mode=True), target)
        # Even watcher moves must not cause an accidental second submission.
        done = inbox / "erledigt"
        done.mkdir()
        target.rename(done / target.name)
        self.assertEqual(core.handoff(self.store, self.s, inbox, confirmed=True, test_mode=True), target)
        self.assertEqual(list(inbox.glob("*.wav")), [])

    def test_production_and_storage_boundaries_fail_closed(self):
        self.audio()
        with self.assertRaises(ValueError):
            core.Store(core.DEFAULT_INBOX / "drafts")
        with self.assertRaises(ValueError):
            core.handoff(self.store, self.s, core.DEFAULT_INBOX, confirmed=True, test_mode=True)
        with self.assertRaises(ValueError):
            core.handoff(self.store, self.s, self.root / "other", confirmed=True)
        with self.assertRaises(ValueError):
            self.store.export(self.s, core.DEFAULT_INBOX / "DO-NOT-CREATE.wav")
        with self.assertRaises(ValueError):
            self.store.folder({"id":"../../outside"})
        with patch.object(core, "watched_dirs", return_value=[self.root / "other-active-inbox"]):
            with self.assertRaises(ValueError):
                core.handoff(self.store, self.s, core.DEFAULT_INBOX, confirmed=True)

    def test_export_never_replaces_user_file_discard_only_owned(self):
        self.audio()
        self.s["text"] = "Eigener synthetischer Testtext"
        dest = self.root / "saved.wav"
        self.store.export(self.s, dest)
        self.assertEqual(dest.with_suffix(".txt").read_text(encoding="utf-8"), self.s["text"])
        before = dest.read_bytes()
        with self.assertRaises(FileExistsError):
            self.store.export(self.s, dest)
        self.assertEqual(dest.read_bytes(), before)
        self.store.discard(self.s)
        self.assertEqual(self.store.sessions(), [])
        self.assertTrue(dest.exists())
        self.assertFalse((self.store.folder(self.s)/"audio.wav").exists())

    def test_local_without_network_uses_injected_implementation(self):
        self.audio()
        with patch.object(core, "local_text", return_value="Eigener lokaler Test") as local:
            self.assertEqual(core.transcribe(self.store, self.s), "Eigener lokaler Test")
        self.assertEqual(local.call_count, 1)

    def test_installed_openai_sdk_offline_multipart_contract(self):
        # Exercise the actual installed SDK, with an in-memory HTTP transport.
        # No environment key is read, and offline.invalid is never contacted.
        try:
            import httpx2 as httpx_mod
        except ImportError:
            import httpx as httpx_mod
        from openai import OpenAI
        self.audio()
        calls = []
        def handle(request):
            body = request.read()
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/v1/audio/transcriptions")
            self.assertIn(b"gpt-transcribe", body)
            self.assertIn(b'languages', body)
            self.assertIn(b'\r\n\r\nde\r\n', body)
            self.assertIn(b'RIFF', body)
            calls.append(request.url.path)
            return httpx_mod.Response(200, json={"text":"Offline SDK Testtext"})
        client = OpenAI(api_key="sk-synthetic-offline-not-a-real-key", base_url="https://offline.invalid/v1",
                        max_retries=0, http_client=httpx_mod.Client(transport=httpx_mod.MockTransport(handle)))
        text = core.transcribe(self.store, self.s, "gpt-transcribe", client=client, language="de")
        self.assertEqual(text,"Offline SDK Testtext")
        self.assertEqual(calls,["/v1/audio/transcriptions"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
