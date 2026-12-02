"""
Pure-Win32 ctypes system tray controller for ExamScan OCR Desktop.
Zero third-party GUI dependencies; compatible with PyInstaller console=False builds.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import threading
import webbrowser
from pathlib import Path
from typing import Callable, Optional

if sys_is_win := (os.name == "nt"):
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
else:
    user32 = None
    shell32 = None
    kernel32 = None

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_COMMAND = 0x0111
WM_QUIT = 0x0012
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MB_OK = 0x00000000
MB_ICONINFORMATION = 0x00000040

CMD_OPEN_PORTAL = 1001
CMD_SERVER_STATUS = 1002
CMD_VIEW_LOG = 1003
CMD_STOP_SERVER = 1004
CMD_CHECK_UPDATES = 1005
CMD_INSTALL_UPDATE = 1006
CMD_SHOW_PANEL = 1007


if sys_is_win:
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    user32.MessageBoxW.restype = ctypes.c_int
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL


class WindowsTrayApp:
    """Runs a lightweight Windows notification-area tray icon on a background thread."""

    def __init__(
        self,
        ui_url: str,
        port: int,
        icon_path: Optional[Path],
        log_path: Optional[Path],
        status_fn: Callable[[], str],
        on_stop: Callable[[], None],
        on_check_updates: Optional[Callable[[], None]] = None,
        on_install_update: Optional[Callable[[], None]] = None,
        update_label_fn: Optional[Callable[[], Optional[str]]] = None,
        on_show_panel: Optional[Callable[[], None]] = None,
    ):
        self.ui_url = ui_url
        self.port = port
        self.icon_path = icon_path
        self.log_path = log_path
        self.status_fn = status_fn
        self.on_stop = on_stop
        self.on_check_updates = on_check_updates
        self.on_install_update = on_install_update
        self.update_label_fn = update_label_fn
        self.on_show_panel = on_show_panel
        self._hwnd: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._nid = None
        self._wndproc_ref = None
        self._stopped = threading.Event()

    def show_balloon(self, title: str, message: str) -> None:
        if not sys_is_win or self._nid is None:
            return
        try:
            self._nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_INFO
            self._nid.szInfoTitle = title[:63]
            self._nid.szInfo = message[:255]
            self._nid.dwInfoFlags = NIIF_INFO
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def start(self) -> bool:
        if not sys_is_win:
            return False
        self._thread = threading.Thread(target=self._run_loop, name="ExamScanTray", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stopped.set()
        self._remove_tray_icon()
        if sys_is_win and self._hwnd:
            try:
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        if sys_is_win and self._thread_id:
            try:
                user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass

    def _load_hicon(self, hinst: int) -> int:
        if self.icon_path and self.icon_path.is_file():
            hicon = user32.LoadImageW(
                None, str(self.icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
            if hicon:
                return hicon
        return user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))

    def _show_context_menu(self, hwnd: int) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            if self.on_show_panel:
                user32.AppendMenuW(menu, MF_STRING, CMD_SHOW_PANEL, "Show Control Panel")
            user32.AppendMenuW(menu, MF_STRING, CMD_OPEN_PORTAL, f"Open ExamScan Portal (:{self.port})")
            user32.AppendMenuW(menu, MF_STRING, CMD_SERVER_STATUS, "Server Status...")
            if self.log_path:
                user32.AppendMenuW(menu, MF_STRING, CMD_VIEW_LOG, "View Server Log")
            update_label = self.update_label_fn() if self.update_label_fn else None
            if update_label and self.on_install_update:
                user32.AppendMenuW(menu, MF_STRING, CMD_INSTALL_UPDATE, update_label)
            if self.on_check_updates:
                user32.AppendMenuW(menu, MF_STRING, CMD_CHECK_UPDATES, "Check for Updates...")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_STOP_SERVER, "Exit ExamScan")

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(
                menu,
                TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RETURNCMD | TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                hwnd,
                None,
            )
            if cmd == CMD_SHOW_PANEL and self.on_show_panel:
                self.on_show_panel()
            elif cmd == CMD_OPEN_PORTAL:
                webbrowser.open(self.ui_url)
            elif cmd == CMD_SERVER_STATUS:
                status_text = self.status_fn()
                threading.Thread(
                    target=lambda: user32.MessageBoxW(None, status_text, "ExamScan OCR Server", MB_OK | MB_ICONINFORMATION),
                    daemon=True,
                ).start()
            elif cmd == CMD_VIEW_LOG and self.log_path:
                try:
                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    if not self.log_path.exists():
                        self.log_path.write_text("", encoding="utf-8")
                    os.startfile(str(self.log_path))
                except Exception:
                    pass
            elif cmd == CMD_INSTALL_UPDATE and self.on_install_update:
                threading.Thread(target=self.on_install_update, daemon=True).start()
            elif cmd == CMD_CHECK_UPDATES and self.on_check_updates:
                threading.Thread(target=self.on_check_updates, daemon=True).start()
            elif cmd == CMD_STOP_SERVER:
                self._remove_tray_icon()
                threading.Thread(target=self.on_stop, daemon=True).start()
        finally:
            user32.DestroyMenu(menu)

    def _remove_tray_icon(self) -> None:
        if sys_is_win and self._nid is not None:
            try:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            except Exception:
                pass
            self._nid = None

    def _run_loop(self) -> None:
        try:
            self._thread_id = kernel32.GetCurrentThreadId()
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = f"ExamScanTrayClass_{os.getpid()}_{self.port}"
            hicon = self._load_hicon(hinst)

            def wnd_proc(hwnd, msg, wparam, lparam):
                if msg == WM_TRAYICON:
                    if lparam in (WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                        if self.on_show_panel:
                            self.on_show_panel()
                        else:
                            webbrowser.open(self.ui_url)
                        return 0
                    if lparam == WM_RBUTTONUP:
                        self._show_context_menu(hwnd)
                        return 0
                elif msg == WM_CLOSE:
                    self._remove_tray_icon()
                    user32.DestroyWindow(hwnd)
                    return 0
                elif msg == WM_DESTROY:
                    self._remove_tray_icon()
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(wnd_proc)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.hIcon = hicon
            wc.lpszClassName = cls_name
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                return

            hwnd = user32.CreateWindowExW(
                0, cls_name, "ExamScanTrayWindow", 0,
                0, 0, 0, 0, None, None, hinst, None,
            )
            if not hwnd:
                return
            self._hwnd = hwnd

            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = hicon
            nid.szTip = f"ExamScan OCR — http://127.0.0.1:{self.port}/ui/"[:127]
            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                user32.DestroyWindow(hwnd)
                return
            self._nid = nid

            msg = wintypes.MSG()
            while not self._stopped.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass
        finally:
            self._remove_tray_icon()
