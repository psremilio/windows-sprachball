"""No GUI: exercise native paste control flow using isolated Win32 doubles."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import desktop_windows as win


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.target = win.Target(10,20,123,"Edit","Own synthetic target")
        self.api = SimpleNamespace(SetForegroundWindow=Mock(return_value=True),
                                   GetForegroundWindow=Mock(return_value=10),
                                   AttachThreadInput=Mock(return_value=True), SetFocus=Mock())
        self.kernel = SimpleNamespace(GetCurrentThreadId=Mock(return_value=99))
        self.patches = [patch.object(win,"u",self.api), patch.object(win,"k",self.kernel),
                        patch.object(win,"time",SimpleNamespace(sleep=Mock())),
                        patch.object(win,"pid_for",return_value=(123,42)),
                        patch.object(win,"validate",return_value=True),
                        patch.object(win,"focus_for",side_effect=[0,20]),
                        patch.object(win,"clipboard_copy"), patch.object(win,"message")]
        self.mocks = [p.start() for p in self.patches]

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_exact_control_restored_detached_then_directed_paste(self):
        win.paste_target(self.target,"Own synthetic text")
        self.api.SetFocus.assert_called_once_with(20)
        self.assertEqual(self.api.AttachThreadInput.call_args_list[0].args,(99,42,True))
        self.assertEqual(self.api.AttachThreadInput.call_args_list[1].args,(99,42,False))
        win.message.assert_called_once_with(20,0x302)

    def test_setfocus_failure_always_detaches_and_never_pastes(self):
        self.api.SetFocus.side_effect=RuntimeError("Synthetic restore failure")
        with self.assertRaises(RuntimeError):
            win.paste_target(self.target,"Own synthetic text")
        self.assertEqual(self.api.AttachThreadInput.call_args_list[-1].args,(99,42,False))
        win.message.assert_not_called()

    def test_changed_focus_after_restore_blocks_paste(self):
        win.focus_for.side_effect=[0,0]
        with self.assertRaises(RuntimeError):
            win.paste_target(self.target,"Own synthetic text")
        win.message.assert_not_called()

    def test_revalidation_after_restore_blocks_password_or_changed_control(self):
        win.validate.side_effect=[True,True,True,False]
        with self.assertRaises(RuntimeError):
            win.paste_target(self.target,"Own synthetic text")
        win.message.assert_not_called()
        self.assertEqual(self.api.AttachThreadInput.call_args_list[-1].args,(99,42,False))

    def test_failed_detach_blocks_paste(self):
        self.api.AttachThreadInput.side_effect=[True,False]
        with self.assertRaises(RuntimeError):
            win.paste_target(self.target,"Own synthetic text")
        win.message.assert_not_called()

    def test_existing_correct_focus_needs_no_thread_attachment(self):
        win.focus_for.side_effect=[20,20]
        win.paste_target(self.target,"Own synthetic text")
        self.api.AttachThreadInput.assert_not_called()
        win.message.assert_called_once_with(20,0x302)


if __name__ == "__main__":
    unittest.main(verbosity=2)
