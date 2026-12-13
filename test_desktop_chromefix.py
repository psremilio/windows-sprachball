"""A73b Praxisfix 11.11.2026: Chromium-Felder (leer/abgestürzter UIA-Helfer)."""
import subprocess, unittest
from unittest import mock
import desktop_windows as dw


class UiaHelperCrash(unittest.TestCase):
    def run_with(self, action, returncode, stdout, stderr):
        done = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)
        with mock.patch.object(dw.subprocess, "run", return_value=done):
            return dw._uia(action, root=1, pid=2)

    def test_crash_before_write_is_untouched(self):
        self.assertEqual(self.run_with("deliver", 5, "", "AccessViolation"), {"ok": False, "attempted": False})

    def test_crash_after_write_stays_uncertain(self):
        with self.assertRaises(RuntimeError):
            self.run_with("deliver", 5, "", "UIA-WRITE-ATTEMPT")

    def test_capture_crash_still_raises(self):
        with self.assertRaises(RuntimeError):
            self.run_with("capture", 5, "", "")

    def test_untouched_crash_falls_back_to_copy(self):
        target = dw.Target(10, 11, 12, "UIA", "t", (1, 2), "uia", 12)
        with mock.patch.object(dw, "_uia", return_value={"ok": False, "attempted": False}), \
             mock.patch.object(dw.u, "IsWindow", return_value=True), \
             mock.patch.object(dw, "pid_for", return_value=(12, 1)), \
             mock.patch.object(dw.u, "SetForegroundWindow", return_value=True), \
             mock.patch.object(dw, "clipboard_copy") as copy:
            self.assertEqual(dw.deliver_text(target, "Hallo")["status"], "copied")
            copy.assert_called_once()

    def test_script_handles_empty_chromium_field(self):
        self.assertIn("$emptyField = [string]::IsNullOrEmpty($v.Current.Value)", dw._UIA_SCRIPT)
        self.assertLess(dw._UIA_SCRIPT.index("UIA-WRITE-ATTEMPT"), dw._UIA_SCRIPT.index("$v.SetValue($new)"))


if __name__ == "__main__":
    unittest.main()
