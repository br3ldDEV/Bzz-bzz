import sys

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

HK_MUTE = 1
HK_DENOISE = 2


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self._callback = callback

    def nativeEventFilter(self, event_type, message):
        if sys.platform != "win32" or event_type != b"windows_generic_MSG":
            return False, 0
        try:
            import ctypes.wintypes as wt
            msg = wt.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                self._callback(int(msg.wParam))
                return True, 0
        except Exception:
            pass
        return False, 0


class GlobalHotkeys(QObject):
    """Native Win32 global hotkeys with zero external dependencies."""

    mute_triggered = Signal()
    denoise_triggered = Signal()

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self._app = app
        self._hwnd = None
        self._registered = set()
        self._filter = _WinHotkeyFilter(self._on_hotkey)
        if sys.platform == "win32":
            self._app.installNativeEventFilter(self._filter)

    def _on_hotkey(self, hk_id):
        if hk_id == HK_MUTE:
            self.mute_triggered.emit()
        elif hk_id == HK_DENOISE:
            self.denoise_triggered.emit()

    def set_enabled(self, enabled, hwnd=None):
        self.unregister_all()
        if not enabled or sys.platform != "win32":
            return True
        try:
            import ctypes
            user32 = ctypes.windll.user32
            self._hwnd = int(hwnd) if hwnd else None
            mods = MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT
            ok1 = bool(user32.RegisterHotKey(self._hwnd, HK_MUTE, mods, ord("M")))
            if ok1:
                self._registered.add(HK_MUTE)
            ok2 = bool(user32.RegisterHotKey(self._hwnd, HK_DENOISE, mods, ord("N")))
            if ok2:
                self._registered.add(HK_DENOISE)
            return ok1 and ok2
        except Exception:
            return False

    def unregister_all(self):
        if sys.platform != "win32" or not self._registered:
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            for hk_id in list(self._registered):
                user32.UnregisterHotKey(self._hwnd, hk_id)
        except Exception:
            pass
        self._registered.clear()
