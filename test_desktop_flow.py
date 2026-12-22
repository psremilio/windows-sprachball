"""Headless contracts for the automatic desktop stop/transcribe/deliver chain."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import desktop
import desktop_i18n as i18n


class FlowTests(unittest.TestCase):
    def app(self):
        app = desktop.App.__new__(desktop.App)
        app.busy, app.capture = False, None
        app.session = {"id":"own-synthetic", "seconds":3, "text":""}
        app.pipeline_target = object()
        app.pipeline_session = app.session
        app.settings = dict(desktop.DEFAULT_SETTINGS)
        app.mode = Mock(get=Mock(return_value="auto"))
        app.cancel = threading.Event()
        app.diagnostics = {"automatic_runs":0,"deliveries":0}
        app.status = Mock()
        app.store = Mock()
        for name in ("load_text", "notify", "set_pipeline", "set_busy", "refresh_sessions", "flush_text", "save_diagnostics"):
            setattr(app,name,Mock())
        app.jobs = []
        app.work = lambda job,done:app.jobs.append((job,done))
        return app

    def test_stop_immediately_schedules_transcription_without_panel_or_confirmation(self):
        app = self.app()
        original_target = app.pipeline_target
        app.capture = SimpleNamespace(session=app.session,stop=Mock())
        app.show = Mock()
        with patch.object(desktop.messagebox,"askyesno") as ask:
            app.toggle(object())  # Stop target differs: original must survive.
            stop, stopped = app.jobs.pop()
            stop()
            stopped(None)
        app.show.assert_not_called()
        ask.assert_not_called()
        self.assertIsNone(app.capture)
        self.assertIs(app.pipeline_target,original_target)
        self.assertEqual(app.diagnostics["automatic_runs"],1)
        self.assertEqual(len(app.jobs),1)

    def test_transcription_then_delivery_keep_original_session_and_target(self):
        app = self.app()
        session,target = app.session,app.pipeline_target
        with patch.object(desktop,"transcribe_automatic") as transcribe:
            app.begin_transcription(session,target)
            job,done = app.jobs.pop()
            job()
            transcribe.assert_called_once()
            self.assertEqual(transcribe.call_args.kwargs["mode"],"auto")
            self.assertEqual(transcribe.call_args.kwargs["threshold_seconds"],60)
            session["text"] = "Eigener synthetischer Text."
            app.session = {"id":"different","seconds":1,"text":"wrong"}
            done(session["text"])
        self.assertIs(app.session,session)
        job,done = app.jobs.pop()
        with patch.object(desktop.win,"deliver_text",return_value={"status":"inserted","verified":True}) as deliver:
            result = job()
            done(result)
        deliver.assert_called_once_with(target,session["text"],owner=0)
        self.assertEqual(app.diagnostics["delivery"],{"status":"inserted","verified":True})
        self.assertNotIn("text",app.diagnostics["delivery"])
        app.notify.assert_called_once_with(i18n.t("status_inserted"), "success")

    def test_cancel_preserves_partial_and_does_not_deliver(self):
        app = self.app()
        app.begin_transcription(app.session,app.pipeline_target)
        _,done = app.jobs.pop()
        app.session["text"] = "Partial"
        app.cancel.set()
        done(None)
        self.assertEqual(app.jobs,[])
        app.set_pipeline.assert_called_with("paused",app.session)

    def test_unsafe_ball_capture_invalidates_previous_target(self):
        app = self.app()
        app.last_external = object()
        app.root = Mock(winfo_x=Mock(return_value=10),winfo_y=Mock(return_value=20))
        with patch.object(desktop.win,"capture_target",return_value=None):
            app.drag_start(SimpleNamespace(x_root=1,y_root=2))
        self.assertIsNone(app.last_external)

    def test_session_selection_blocked_while_processing(self):
        app = self.app()
        app.busy = True
        app.combo = Mock()
        app.select_session()
        app.combo.current.assert_not_called()
        app.flush_text.assert_not_called()

    def test_copied_result_is_amber_and_never_claims_inserted(self):
        app = self.app()
        app.session["text"] = "Own text"
        app.begin_delivery(app.session,None)
        _,done = app.jobs.pop()
        done({"status":"copied","verified":False,"message":"Text kopiert."})
        app.notify.assert_called_once_with("Text kopiert.","copied")
        self.assertFalse(app.diagnostics["delivery"]["verified"])


class SettingsTests(unittest.TestCase):
    def test_defaults_persist_and_cli_overrides_are_retained(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            args = SimpleNamespace()
            self.assertEqual(desktop.load_settings(root,args),desktop.DEFAULT_SETTINGS)
            args = SimpleNamespace(mode="local",auto_threshold_seconds=75,chunk_seconds=45)
            chosen = desktop.load_settings(root,args)
            self.assertEqual(chosen,{"mode":"local","threshold_seconds":75,"chunk_seconds":45,"ui_language":None,"spoken_language":None})
            self.assertEqual(desktop.load_settings(root,SimpleNamespace()),chosen)

    def test_invalid_settings_fail_back_to_finite_positive_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root/"settings.json").write_text(json.dumps({"mode":"alien","threshold_seconds":-1,"chunk_seconds":"NaN"}),encoding="utf-8")
            self.assertEqual(desktop.load_settings(root,SimpleNamespace()),desktop.DEFAULT_SETTINGS)
        for value in ("nan","inf","0","-1"):
            with self.assertRaises(ValueError):
                desktop.positive_seconds(value)


if __name__ == "__main__":
    unittest.main(verbosity=2)
