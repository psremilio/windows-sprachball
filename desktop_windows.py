"""Windows target validation, UI Automation delivery, clipboard and hotkey.

A window title or root HWND alone is never proof of a safe edit target.
"""
import ctypes as c
from ctypes import wintypes as w
from dataclasses import dataclass
import os
import base64
import json
import subprocess
import threading
import time

if os.name != "nt":
    raise RuntimeError("Windows erforderlich")

u = c.WinDLL("user32", use_last_error=True)
k = c.WinDLL("kernel32", use_last_error=True)
LRESULT = c.c_ssize_t
u.GetForegroundWindow.restype = w.HWND
u.GetAncestor.argtypes = [w.HWND, w.UINT]
u.GetAncestor.restype = w.HWND
u.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
u.GetWindowThreadProcessId.restype = w.DWORD
u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
u.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
u.GetWindowLongW.argtypes = [w.HWND, c.c_int]
u.GetWindowLongW.restype = c.c_long
u.IsWindow.argtypes = [w.HWND]
u.IsWindowVisible.argtypes = [w.HWND]
u.IsWindowEnabled.argtypes = [w.HWND]
u.SetForegroundWindow.argtypes = [w.HWND]
u.SetFocus.argtypes = [w.HWND]
u.SetFocus.restype = w.HWND
u.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
u.AttachThreadInput.restype = w.BOOL
k.GetCurrentThreadId.restype = w.DWORD
u.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, c.POINTER(c.c_size_t)]
u.SendMessageTimeoutW.restype = LRESULT
k.GlobalAlloc.argtypes = [w.UINT, c.c_size_t]
k.GlobalAlloc.restype = w.HGLOBAL
k.GlobalLock.argtypes = [w.HGLOBAL]
k.GlobalLock.restype = c.c_void_p
k.GlobalUnlock.argtypes = [w.HGLOBAL]
k.GlobalFree.argtypes = [w.HGLOBAL]
u.OpenClipboard.argtypes = [w.HWND]
u.SetClipboardData.argtypes = [w.UINT, w.HANDLE]
u.SetClipboardData.restype = w.HANDLE
u.RegisterHotKey.argtypes = [w.HWND, c.c_int, w.UINT, w.UINT]
u.UnregisterHotKey.argtypes = [w.HWND, c.c_int]
u.PostThreadMessageW.argtypes = [w.DWORD, w.UINT, w.WPARAM, w.LPARAM]


class MONITORINFO(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]


u.MonitorFromPoint.argtypes = [w.POINT, w.DWORD]
u.MonitorFromPoint.restype = c.c_void_p
u.GetMonitorInfoW.argtypes = [c.c_void_p, c.POINTER(MONITORINFO)]
u.GetMonitorInfoW.restype = w.BOOL


def work_area_for(x, y, fallback=(0, 0, 1920, 1080)):
    """Return (left, top, right, bottom) work area of the nearest monitor."""
    try:
        hmon = u.MonitorFromPoint(w.POINT(int(round(x)), int(round(y))), 2)  # MONITOR_DEFAULTTONEAREST
        if hmon:
            info = MONITORINFO(cbSize=c.sizeof(MONITORINFO))
            if u.GetMonitorInfoW(hmon, c.byref(info)):
                r = info.rcWork
                if r.right > r.left and r.bottom > r.top:
                    return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    return tuple(int(v) for v in fallback)


class GUITHREADINFO(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("flags", w.DWORD), ("hwndActive", w.HWND),
                ("hwndFocus", w.HWND), ("hwndCapture", w.HWND), ("hwndMenuOwner", w.HWND),
                ("hwndMoveSize", w.HWND), ("hwndCaret", w.HWND), ("rcCaret", w.RECT)]


u.GetGUIThreadInfo.argtypes = [w.DWORD, c.POINTER(GUITHREADINFO)]


def window_text(hwnd):
    buf = c.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def class_name(hwnd):
    buf = c.create_unicode_buffer(128)
    u.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def pid_for(hwnd):
    pid = w.DWORD()
    thread = u.GetWindowThreadProcessId(hwnd, c.byref(pid))
    return int(pid.value), thread


def focus_for(root):
    _, thread = pid_for(root)
    info = GUITHREADINFO(cbSize=c.sizeof(GUITHREADINFO))
    if not u.GetGUIThreadInfo(thread, c.byref(info)):
        return 0
    return info.hwndFocus or 0


def message(hwnd, msg):
    out = c.c_size_t()
    if not u.SendMessageTimeoutW(hwnd, msg, 0, 0, 0x0002, 500, c.byref(out)):
        raise RuntimeError("Zielfeld antwortet nicht; bitte selbst einfügen.")
    return out.value


@dataclass(frozen=True)
class Target:
    root: int
    control: int
    pid: int
    klass: str
    title: str
    runtime_id: tuple = ()
    backend: str = "native"
    element_pid: int = 0


def validate(target):
    if target and target.backend == "uia":
        try:
            return bool(u.IsWindow(target.root) and pid_for(target.root)[0] == target.pid
                        and target.runtime_id and _uia("validate", root=target.root,
                          pid=target.pid, element_pid=target.element_pid, runtime_id=list(target.runtime_id)).get("ok"))
        except Exception:
            return False
    if not target or not u.IsWindow(target.root) or not u.IsWindow(target.control):
        return False
    if pid_for(target.control)[0] != target.pid or pid_for(target.root)[0] != target.pid:
        return False
    if u.GetAncestor(target.control, 2) != target.root:
        return False
    klass = class_name(target.control)
    if klass != target.klass or not (klass.lower() == "edit" or klass.lower().startswith("richedit")):
        return False
    if not u.IsWindowEnabled(target.control) or not u.IsWindowVisible(target.control):
        return False
    style = u.GetWindowLongW(target.control, -16)
    if style & (0x20 | 0x800):  # ES_PASSWORD / ES_READONLY
        return False
    try:
        return message(target.control, 0xD2) == 0  # EM_GETPASSWORDCHAR
    except RuntimeError:
        return False


def capture_target():
    root = u.GetForegroundWindow()
    if not root:
        return None
    pid, _ = pid_for(root)
    if pid == os.getpid():
        return None
    # UIA identifies web edit controls independently of the shared browser HWND.
    try:
        result = _uia("capture", root=root, pid=pid)
        if result.get("ok"):
            return Target(root, focus_for(root), pid, "UIA", window_text(root),
                          tuple(result["runtime_id"]), "uia", int(result["element_pid"]))
    except Exception:
        pass
    control = focus_for(root)
    if not control:
        return None
    result = Target(root, control, pid, class_name(control), window_text(root))
    return result if validate(result) else None


def clipboard_copy(text, owner=0):
    data = (text + "\0").encode("utf-16-le")
    handle = k.GlobalAlloc(0x0042, len(data))  # GMEM_MOVEABLE | ZEROINIT
    if not handle:
        raise RuntimeError("Zwischenablage-Speicher fehlt")
    ptr = k.GlobalLock(handle)
    if not ptr:
        k.GlobalFree(handle)
        raise RuntimeError("Zwischenablage-Speicher nicht verfügbar")
    c.memmove(ptr, data, len(data))
    k.GlobalUnlock(handle)
    opened = False
    try:
        for _ in range(10):
            if u.OpenClipboard(owner):
                opened = True
                break
            time.sleep(0.02)
        if not opened:
            raise RuntimeError("Zwischenablage ist belegt; erneut versuchen")
        if not u.EmptyClipboard() or not u.SetClipboardData(13, handle):
            raise RuntimeError("Kopieren fehlgeschlagen")
        handle = None  # Clipboard owns the allocation now.
    finally:
        if opened:
            u.CloseClipboard()
        if handle:
            k.GlobalFree(handle)


def paste_target(target, text, owner=0):
    if not target or target.backend != "native" or not validate(target):
        raise RuntimeError("Zielfeld nicht mehr sicher. Text kopieren und selbst einfügen.")
    clipboard_copy(text, owner)
    if not u.SetForegroundWindow(target.root):
        raise RuntimeError("Ziel kann nicht aktiviert werden. Text wurde kopiert.")
    time.sleep(0.12)
    if focus_for(target.root) != target.control:
        # Some native windows do not restore their child focus on activation.
        # Attach only this calling thread to the already validated control's
        # input thread, just long enough to focus that exact HWND. No simulated
        # keys, broad enumeration, arbitrary child focus or permanent attachment.
        caller_thread = k.GetCurrentThreadId()
        _, target_thread = pid_for(target.control)
        attached = False
        try:
            if not target_thread or not validate(target) or u.GetForegroundWindow() != target.root:
                raise RuntimeError("Ziel hat sich geändert. Text wurde kopiert.")
            if caller_thread != target_thread:
                attached = bool(u.AttachThreadInput(caller_thread, target_thread, True))
                if not attached:
                    raise RuntimeError("Zielfeld-Fokus kann nicht sicher verbunden werden. Text wurde kopiert.")
            if not validate(target) or u.GetForegroundWindow() != target.root:
                raise RuntimeError("Ziel hat sich geändert. Text wurde kopiert.")
            u.SetFocus(target.control)
        finally:
            if attached:
                # Always detach, including validation/timeout/error branches.
                if not u.AttachThreadInput(caller_thread, target_thread, False):
                    raise RuntimeError("Zielfeld-Fokusverbindung konnte nicht bestätigt getrennt werden. Text wurde kopiert; bitte selbst einfügen.")
        time.sleep(0.04)
    if (u.GetForegroundWindow() != target.root or focus_for(target.root) != target.control
            or not validate(target)):
        raise RuntimeError("Fokus hat sich geändert. Text wurde kopiert; bitte selbst einfügen.")
    # Directed WM_PASTE cannot type into a different foreground window on a race.
    message(target.control, 0x302)


# A separate STA PowerShell process uses Windows' built-in UI Automation assemblies.
# Data travels over stdin, never through the command line. No simulated keystrokes.
_UIA_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class ForegroundCheck { [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow(); }'
$q = [Console]::In.ReadToEnd() | ConvertFrom-Json
$attempted = $false
function result($obj) { [Console]::Out.Write(($obj | ConvertTo-Json -Compress -Depth 5)) }
function identity($e) { return (($e.GetRuntimeId() | ForEach-Object { [string]$_ }) -join ',') }
function safe($e) {
    if ($null -eq $e -or $e.Current.ProcessId -le 0 -or
        ($q.action -ne 'capture' -and $e.Current.ProcessId -ne [int]$q.element_pid) -or
        $e.Current.ControlType -ne [System.Windows.Automation.ControlType]::Edit -or
        $e.Current.IsPassword -or !$e.Current.IsEnabled -or $e.Current.IsOffscreen) { return $false }
    $p = $null
    if (!$e.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { return $false }
    return !$p.Current.IsReadOnly
}
try {
    $a = [System.Windows.Automation.AutomationElement]
    if ($q.action -eq 'capture') {
        if ([ForegroundCheck]::GetForegroundWindow().ToInt64() -ne [long]$q.root) { result @{ok=$false}; exit }
        $e = $a::FocusedElement
        if (!(safe $e)) { result @{ok=$false}; exit }
        $win = $a::FromHandle([IntPtr][long]$q.root)
        if ($null -eq $win -or $win.Current.ProcessId -ne [int]$q.pid) { result @{ok=$false}; exit }
        # Focused element must actually belong to the foreground root.
        $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
        $parent = $e; $belongs = $false
        for ($i=0; $i -lt 100 -and $null -ne $parent; $i++) {
            if ([System.Windows.Automation.Automation]::Compare($parent, $win)) { $belongs=$true; break }
            $parent = $walker.GetParent($parent)
        }
        if (!$belongs -or [ForegroundCheck]::GetForegroundWindow().ToInt64() -ne [long]$q.root -or
            (identity $a::FocusedElement) -ne (identity $e)) { result @{ok=$false}; exit }
        result @{ok=$true; runtime_id=@($e.GetRuntimeId()); element_pid=$e.Current.ProcessId}; exit
    }
    $win = $a::FromHandle([IntPtr][long]$q.root)
    if ($null -eq $win -or $win.Current.ProcessId -ne [int]$q.pid) { result @{ok=$false}; exit }
    $condition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Edit)
    $all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
    $wanted = ($q.runtime_id | ForEach-Object { [string]$_ }) -join ','
    $e = $null; $matches = 0
    foreach ($candidate in $all) {
        if ((identity $candidate) -eq $wanted) { $e=$candidate; $matches++ }
    }
    if ($matches -ne 1 -or !(safe $e)) { result @{ok=$false}; exit }
    if ($q.action -eq 'validate') { result @{ok=$true}; exit }
    if ([ForegroundCheck]::GetForegroundWindow().ToInt64() -ne [long]$q.root) { result @{ok=$false}; exit }
    $e.SetFocus()
    Start-Sleep -Milliseconds 40
    if (!(safe $e) -or (identity $a::FocusedElement) -ne $wanted) { result @{ok=$false}; exit }
    $v = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
    $t = $null
    if (!$e.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$t)) { result @{ok=$false}; exit }
    $selections = $t.GetSelection()
    if ($selections.Count -ne 1) { result @{ok=$false}; exit }
    # Empty field: Chromium exposes the accessible name/placeholder as document
    # text of an empty textarea, and range splitting there can crash UIA. With an
    # empty value there is nothing to preserve, so the new value is the text.
    $emptyField = [string]::IsNullOrEmpty($v.Current.Value)
    if ($emptyField) {
        $old = ''
        $new = [string]$q.text
    } else {
        $doc = $t.DocumentRange
        $old = $doc.GetText(-1)
        if ($old -cne $v.Current.Value) { result @{ok=$false}; exit }
        $pre = $doc.Clone(); $pre.MoveEndpointByRange([System.Windows.Automation.Text.TextPatternRangeEndpoint]::End, $selections[0], [System.Windows.Automation.Text.TextPatternRangeEndpoint]::Start)
        $post = $doc.Clone(); $post.MoveEndpointByRange([System.Windows.Automation.Text.TextPatternRangeEndpoint]::Start, $selections[0], [System.Windows.Automation.Text.TextPatternRangeEndpoint]::End)
        $before = $pre.GetText(-1); $selected = $selections[0].GetText(-1); $after = $post.GetText(-1)
        if (($before + $selected + $after) -cne $old) { result @{ok=$false}; exit }
        $new = $before + [string]$q.text + $after
    }
    if ($new -ceq $old) { result @{ok=$false}; exit }
    $now = $t.GetSelection()
    if ($now.Count -ne 1 -or
        (!$emptyField -and (
        $now[0].CompareEndpoints([System.Windows.Automation.Text.TextPatternRangeEndpoint]::Start, $selections[0], [System.Windows.Automation.Text.TextPatternRangeEndpoint]::Start) -ne 0 -or
        $now[0].CompareEndpoints([System.Windows.Automation.Text.TextPatternRangeEndpoint]::End, $selections[0], [System.Windows.Automation.Text.TextPatternRangeEndpoint]::End) -ne 0)) -or
        [ForegroundCheck]::GetForegroundWindow().ToInt64() -ne [long]$q.root -or
        !(safe $e) -or (identity $a::FocusedElement) -ne $wanted -or $v.Current.Value -cne $old) { result @{ok=$false}; exit }
    $attempted = $true
    # Marker for the caller: a native crash (e.g. Chromium text ranges) before
    # this line provably left the field untouched.
    [Console]::Error.Write('UIA-WRITE-ATTEMPT'); [Console]::Error.Flush()
    $v.SetValue($new)
    Start-Sleep -Milliseconds 80
    if ((safe $e) -and $v.Current.Value -ceq $new) { result @{ok=$true; verified=$true}; exit }
    result @{ok=$false; attempted=$true}; exit
} catch { result @{ok=$false; attempted=$attempted} }
"""


def _uia(action, **data):
    data["action"] = action
    encoded = base64.b64encode(_UIA_SCRIPT.encode("utf-16-le")).decode("ascii")
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-STA",
                           "-EncodedCommand", encoded],
                          input=json.dumps(data, ensure_ascii=True), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=12,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode or not proc.stdout.strip():
        if action == "deliver" and "UIA-WRITE-ATTEMPT" not in (proc.stderr or ""):
            # The helper died before any write: field unchanged, copying is safe.
            return {"ok": False, "attempted": False}
        raise RuntimeError("Windows-Zielprüfung nicht verfügbar")
    return json.loads(proc.stdout)


def _native_send(hwnd, msg, wparam=0, lparam=0):
    result = c.c_size_t()
    if not u.SendMessageTimeoutW(hwnd, msg, wparam, lparam, 0x0002, 500, c.byref(result)):
        raise RuntimeError("Zielfeld antwortet nicht")
    return result.value


def _native_value(target):
    """Read a bounded, validated native edit value."""
    if not validate(target):
        raise RuntimeError("Zielfeld nicht mehr sicher")
    length = _native_send(target.control, 0x000E)  # WM_GETTEXTLENGTH
    if length > 65534:
        raise RuntimeError("Zielfeld zu lang")
    buf = c.create_unicode_buffer(length + 2)
    _native_send(target.control, 0x000D, len(buf), c.addressof(buf))  # WM_GETTEXT
    return buf.value


def _native_state(target):
    """Read text and selection; reject ambiguous RichEdit newline offsets."""
    value = _native_value(target)
    # RichEdit uses CR character offsets while WM_GETTEXT may expose CRLF.
    # Do not guess where an insertion belongs in an existing multiline value.
    if "\r" in value or "\n" in value:
        raise RuntimeError("Mehrzeilige Auswahl nicht eindeutig")
    start, end = w.DWORD(), w.DWORD()
    _native_send(target.control, 0x00B0, c.addressof(start), c.addressof(end))  # EM_GETSEL
    raw = value.encode("utf-16-le")
    if start.value > end.value or end.value * 2 > len(raw):
        raise RuntimeError("Ungültige Auswahl")
    # Reject a selection splitting a surrogate pair.
    before = raw[:start.value * 2].decode("utf-16-le")
    after = raw[end.value * 2:].decode("utf-16-le")
    return value, start.value, end.value, before, after


def _native_focus(target):
    if not validate(target) or not u.SetForegroundWindow(target.root):
        return False
    time.sleep(0.06)
    if focus_for(target.root) != target.control:
        caller = k.GetCurrentThreadId()
        _, thread = pid_for(target.control)
        attached = False
        try:
            if not thread or not validate(target) or u.GetForegroundWindow() != target.root:
                return False
            if caller != thread:
                attached = bool(u.AttachThreadInput(caller, thread, True))
                if not attached:
                    return False
            if not validate(target) or u.GetForegroundWindow() != target.root:
                return False
            u.SetFocus(target.control)
        finally:
            if attached and not u.AttachThreadInput(caller, thread, False):
                raise RuntimeError("Fokusverbindung nicht getrennt")
    return bool(u.GetForegroundWindow() == target.root and focus_for(target.root) == target.control
                and validate(target))


def _deliver_native(target, text):
    """Directed EM_REPLACESEL avoids modifying or saving the clipboard at all."""
    failed = {"status": "error", "message": "Zielfeld nicht sicher erreichbar. Text bleibt im Fenster erhalten.", "verified": False}
    uncertain = {"status": "probable", "message": "Einfügen konnte nicht überprüft werden. Bitte Zielfeld prüfen.", "verified": False}
    attempted = False
    try:
        if not _native_focus(target):
            return failed
        state = _native_state(target)
        expected = state[3] + text + state[4]
        if expected == state[0]:
            return failed
        if (u.GetForegroundWindow() != target.root or focus_for(target.root) != target.control
                or not validate(target) or _native_state(target) != state):
            return failed
        payload = c.create_unicode_buffer(text)
        attempted = True
        # This standard system message marshals text across processes and retains undo.
        _native_send(target.control, 0x00C2, 1, c.addressof(payload))  # EM_REPLACESEL
        time.sleep(0.05)
        if validate(target) and _native_value(target) == expected:
            return {"status": "inserted", "message": "Text eingefügt.", "verified": True}
        return uncertain
    except Exception:
        return uncertain if attempted else failed


def deliver_text(target, text, owner=0):
    """Return inserted only after UIA readback; otherwise retain text on clipboard."""
    def copied():
        try:
            clipboard_copy(text, owner)
            return {"status": "copied", "message": "Text kopiert – Strg+V.", "verified": False}
        except Exception:
            return {"status": "error", "message": "Einfügen und Kopieren fehlgeschlagen. Text bleibt im Fenster erhalten.", "verified": False}
    if not text:
        return {"status": "error", "message": "Kein Text zum Einfügen.", "verified": False}
    if target and target.backend == "native":
        outcome = _deliver_native(target, text)
        # A rejected target has not been modified. Retain the dictated text for
        # manual insertion; only uncertain post-write outcomes avoid this hint.
        return copied() if outcome["status"] == "error" else outcome
    if not target or target.backend != "uia" or not target.runtime_id or not target.element_pid:
        return copied()
    try:
        if (not u.IsWindow(target.root) or pid_for(target.root)[0] != target.pid
                or not u.SetForegroundWindow(target.root)):
            return copied()
        outcome = _uia("deliver", root=target.root, pid=target.pid,
                       element_pid=target.element_pid, runtime_id=list(target.runtime_id), text=text)
        if outcome.get("ok") and outcome.get("verified"):
            return {"status": "inserted", "message": "Text eingefügt.", "verified": True}
        if outcome.get("attempted"):
            return {"status": "probable", "message": "Einfügen konnte nicht überprüft werden. Bitte Zielfeld prüfen.", "verified": False}
        return copied()
    except Exception:
        # A timeout or process error can happen after SetValue: do not invite a
        # duplicate paste when the effect is unknown.
        return {"status": "probable", "message": "Einfügen konnte nicht überprüft werden. Bitte Zielfeld prüfen.", "verified": False}


class Hotkey:
    """Explicit supported shortcut, MOD_NOREPEAT; owns its message thread."""
    def __init__(self, callback, shortcut="Ctrl+Alt+F9"):
        self.shortcut = shortcut
        self.vk = {"Ctrl+Alt+F9":0x78, "Ctrl+Alt+Space":0x20}[shortcut]
        self.callback = callback
        self.thread_id = None
        self.error = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(3):
            raise RuntimeError("Shortcut-Registrierung antwortet nicht")
        if self.error:
            raise RuntimeError(self.error)

    def _run(self):
        self.thread_id = k.GetCurrentThreadId()
        if not u.RegisterHotKey(None, 1, 0x4000 | 0x0001 | 0x0002, self.vk):
            code = c.get_last_error()
            label = self.shortcut.replace("Ctrl", "Strg").replace("Space", "Leertaste")
            self.error = f"{label}: Shortcut nicht registriert (Windows-Fehler {code}). Aufnahme über den Ball starten."
            self.ready.set()
            return
        self.ready.set()
        msg = w.MSG()
        try:
            while u.GetMessageW(c.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x312:
                    self.callback(capture_target())
        finally:
            u.UnregisterHotKey(None, 1)

    def close(self):
        if self.thread.is_alive() and self.thread_id:
            u.PostThreadMessageW(self.thread_id, 0x12, 0, 0)
            self.thread.join(3)
