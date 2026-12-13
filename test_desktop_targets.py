"""Safe delivery decisions using UIA/Win32 doubles, without desktop interaction."""
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import Mock, patch
import subprocess
import base64
import json
import desktop_windows as win


class DeliveryTests(TestCase):
    def setUp(self):
        self.target = win.Target(10, 20, 123, "UIA", "test", (1, 2), "uia", 456)
        self.api = SimpleNamespace(IsWindow=Mock(return_value=True), SetForegroundWindow=Mock(return_value=True))
        self.patches = [patch.object(win, "u", self.api), patch.object(win, "pid_for", return_value=(123, 42)),
                        patch.object(win, "_uia"), patch.object(win, "clipboard_copy")]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()

    def test_verified_result_only_on_readback(self):
        win._uia.return_value = {"ok": True, "verified": True}
        result = win.deliver_text(self.target, "hello")
        self.assertEqual(result["status"], "inserted")
        self.assertTrue(result["verified"])
        win.clipboard_copy.assert_not_called()
        self.assertEqual(win._uia.call_args.kwargs["runtime_id"], [1, 2])

    def test_rejected_control_copies(self):
        win._uia.return_value = {"ok": False}
        self.assertEqual(win.deliver_text(self.target, "hello")["status"], "copied")
        win.clipboard_copy.assert_called_once_with("hello", 0)

    def test_attempt_without_readback_never_reports_inserted_or_copies(self):
        win._uia.return_value = {"ok": False, "attempted": True}
        result = win.deliver_text(self.target, "hello")
        self.assertEqual(result["status"], "probable")
        self.assertFalse(result["verified"])
        win.clipboard_copy.assert_not_called()

    def test_timeout_is_uncertain_and_does_not_invite_duplicate(self):
        win._uia.side_effect = subprocess.TimeoutExpired("uia", 12)
        self.assertEqual(win.deliver_text(self.target, "hello")["status"], "probable")
        win.clipboard_copy.assert_not_called()

    def test_process_change_blocks_delivery(self):
        win.pid_for.return_value = (999, 42)
        self.assertEqual(win.deliver_text(self.target, "hello")["status"], "copied")
        win._uia.assert_not_called()

    def test_unsupported_target_only_copies(self):
        self.assertEqual(win.deliver_text(None, "hello")["status"], "copied")
        win._uia.assert_not_called()

    def test_clipboard_failure_not_reported_as_copied(self):
        win.clipboard_copy.side_effect = RuntimeError()
        result = win.deliver_text(None, "hello")
        self.assertEqual(result["status"], "error")
        self.assertFalse(result["verified"])

    def test_validate_uia_checks_identity(self):
        win._uia.return_value = {"ok": True}
        self.assertTrue(win.validate(self.target))
        self.assertEqual(win._uia.call_args.args[0], "validate")

class NativeDeliveryTests(TestCase):
    def setUp(self):
        self.target = win.Target(10, 20, 123, "Edit", "test")
        self.state = ("abcd", 1, 3, "a", "d")
        self.api = SimpleNamespace(GetForegroundWindow=Mock(return_value=10))
        self.patches = [patch.object(win, "u", self.api), patch.object(win, "_native_focus", return_value=True),
                        patch.object(win, "_native_state", return_value=self.state),
                        patch.object(win, "_native_value", return_value="aXd"),
                        patch.object(win, "focus_for", return_value=20), patch.object(win, "validate", return_value=True),
                        patch.object(win, "_native_send"), patch.object(win, "clipboard_copy"),
                        patch.object(win, "time", SimpleNamespace(sleep=Mock()))]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()

    def test_replacement_is_verified_and_clipboard_untouched(self):
        result = win.deliver_text(self.target, "X")
        self.assertEqual(result["status"], "inserted")
        self.assertTrue(result["verified"])
        self.assertEqual(win._native_send.call_args.args[:3], (20, 0xC2, 1))
        win.clipboard_copy.assert_not_called()

    def test_failure_before_writing_copies_for_manual_insertion(self):
        win._native_state.side_effect = RuntimeError("unsafe password or unavailable")
        self.assertEqual(win.deliver_text(self.target, "X")["status"], "copied")
        win._native_send.assert_not_called(); win.clipboard_copy.assert_called_once_with("X", 0)

    def test_write_timeout_is_uncertain_and_clipboard_untouched(self):
        win._native_send.side_effect = RuntimeError("timeout")
        self.assertEqual(win.deliver_text(self.target, "X")["status"], "probable")
        win.clipboard_copy.assert_not_called()

    def test_changed_selection_never_writes(self):
        win._native_state.side_effect = [self.state, ("abcd", 0, 0, "", "abcd")]
        self.assertEqual(win.deliver_text(self.target, "X")["status"], "copied")
        win._native_send.assert_not_called()

    def test_foreground_change_never_writes(self):
        self.api.GetForegroundWindow.return_value = 99
        self.assertEqual(win.deliver_text(self.target, "X")["status"], "copied")
        win._native_send.assert_not_called()

    def test_readback_mismatch_is_not_success(self):
        win._native_value.return_value = "other"
        self.assertEqual(win.deliver_text(self.target, "X")["status"], "probable")
        win.clipboard_copy.assert_not_called()

    def test_native_read_checks_password_first(self):
        # Exercise the actual reader, without asking an unsafe control for its text.
        for p in reversed(self.patches): p.stop()
        self.patches = []
        with patch.object(win, "validate", return_value=False), patch.object(win, "_native_send") as send:
            with self.assertRaises(RuntimeError): win._native_value(self.target)
            send.assert_not_called()


class CaptureAndPolicyTests(TestCase):
    def test_empty_text_never_mutates_or_copies(self):
        with patch.object(win, "_uia") as uia, patch.object(win, "clipboard_copy") as copy:
            result = win.deliver_text(None, "")
            self.assertEqual(result["status"], "error")
            uia.assert_not_called(); copy.assert_not_called()

    def test_capture_retains_distinct_element_process(self):
        api = SimpleNamespace(GetForegroundWindow=Mock(return_value=10))
        with patch.object(win, "u", api), patch.object(win, "pid_for", return_value=(123, 42)), \
             patch.object(win, "_uia", return_value={"ok": True, "runtime_id": [7, 8], "element_pid": 456}), \
             patch.object(win, "focus_for", return_value=20), patch.object(win, "window_text", return_value="test"):
            target = win.capture_target()
        self.assertEqual((target.pid, target.element_pid, target.runtime_id), (123, 456, (7, 8)))

    def test_own_window_never_captured(self):
        api = SimpleNamespace(GetForegroundWindow=Mock(return_value=10))
        with patch.object(win, "u", api), patch.object(win, "pid_for", return_value=(win.os.getpid(), 42)), \
             patch.object(win, "_uia") as uia:
            self.assertIsNone(win.capture_target())
            uia.assert_not_called()

    def test_native_password_and_readonly_rejected(self):
        target = win.Target(10, 20, 123, "Edit", "test")
        api = SimpleNamespace(IsWindow=Mock(return_value=True), GetAncestor=Mock(return_value=10),
                              IsWindowEnabled=Mock(return_value=True), IsWindowVisible=Mock(return_value=True),
                              GetWindowLongW=Mock(return_value=0x20))
        with patch.object(win, "u", api), patch.object(win, "pid_for", return_value=(123,42)), \
             patch.object(win, "class_name", return_value="Edit"), patch.object(win, "message") as message:
            self.assertFalse(win.validate(target))
            api.GetWindowLongW.return_value = 0x800
            self.assertFalse(win.validate(target))
            message.assert_not_called()

    def test_uia_policy_function_rejects_password_readonly_wrong_pid(self):
        # Execute the actual PowerShell policy function against in-memory doubles.
        function = win._UIA_SCRIPT.split("function safe($e) {", 1)[1].split("\ntry {", 1)[0]
        script = """$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$q = @{action='deliver'; element_pid=456}
function safe($e) {""" + function + """
$e = [pscustomobject]@{Current=[pscustomobject]@{ProcessId=456; ControlType=[System.Windows.Automation.ControlType]::Edit; IsPassword=$false; IsEnabled=$true; IsOffscreen=$false}}
$e | Add-Member ScriptMethod TryGetCurrentPattern { param($pattern, $out) $out.Value = [pscustomobject]@{Current=[pscustomobject]@{IsReadOnly=$script:ro}}; return $true }
$script:ro=$false; $normal=safe $e
$e.Current.IsPassword=$true; $password=safe $e
$e.Current.IsPassword=$false; $script:ro=$true; $readonly=safe $e
$script:ro=$false; $e.Current.ProcessId=999; $wrongpid=safe $e
@{normal=$normal; password=$password; readonly=$readonly; wrongpid=$wrongpid} | ConvertTo-Json -Compress
"""
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(proc.stderr, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), {"normal": True, "password": False, "readonly": False, "wrongpid": False})

    def test_script_contains_foreground_and_selection_rechecks(self):
        # These checks are in the same script that performs SetValue.
        before_write = win._UIA_SCRIPT.split("$v.SetValue($new)", 1)[0]
        self.assertIn("[ForegroundCheck]::GetForegroundWindow().ToInt64() -ne [long]$q.root", before_write)
        self.assertIn("CompareEndpoints", before_write)
        self.assertIn("$v.Current.Value -cne $old", before_write)
        self.assertIn("if ($new -ceq $old)", before_write)

if __name__ == '__main__': main()
