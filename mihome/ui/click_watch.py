# SPDX-License-Identifier: GPL-3.0-or-later
"""会话级鼠标左键监听（Raw Input，``RIDEV_INPUTSINK``）。

**为什么需要它**：弹窗开着的时候要判"用户点的是不是弹窗外面"，但普通窗口收不到
落在桌面上/别的程序上的鼠标消息。而两种常见做法都不行：

- ``GetAsyncKeyState`` 的"自上次调用以来按下过"位**会被 Qt 自己的嵌套事件循环
  读掉**——实测同一进程里单独开定时器轮询看得到合成点击，一进 ``exec()`` 就恒为
  False，用它判"点了外面"会静默失效；
- ``WH_MOUSE_LL`` 钩子的回调必须在几百毫秒内返回，Python 回调一旦被 GIL 或长任务
  拖住，系统会**静默摘掉钩子**，而且在摘掉之前会拖慢整个会话的鼠标。

Raw Input 只是把鼠标消息**再发一份**给我们的窗口：不拦截、不吞事件、窗口不在前台
也收得到。注册一次只影响本进程，注销后就干净了。

用它做的只有一件事：告诉调用方"左键在屏幕的哪个物理像素位置按下了一次"。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes as wt
from typing import Callable

from PySide6.QtCore import QAbstractNativeEventFilter, QObject

from ..core import applog

WINDOWS = sys.platform == "win32"

WM_INPUT = 0x00FF
RIDEV_INPUTSINK = 0x00000100
RIDEV_REMOVE = 0x00000001
RID_INPUT = 0x10000003
RIM_TYPEMOUSE = 0
RI_MOUSE_LEFT_BUTTON_DOWN = 0x0001
HID_USAGE_PAGE_GENERIC = 0x01
HID_USAGE_GENERIC_MOUSE = 0x02


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wt.USHORT),
        ("usUsage", wt.USHORT),
        ("dwFlags", wt.DWORD),
        ("hwndTarget", wt.HWND),
    ]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wt.DWORD),
        ("dwSize", wt.DWORD),
        ("hDevice", wt.HANDLE),
        ("wParam", wt.WPARAM),
    ]


class _RAWMOUSE(ctypes.Structure):
    """``RAWMOUSE``。

    第二个字段在 C 里是 ``union { ULONG ulButtons; struct { USHORT usButtonFlags;
    USHORT usButtonData; }; }``——**union 含 ``ULONG``，按 4 字节对齐**，所以按键位
    在偏移 4（``usFlags`` 后面还有 2 字节填充）。按 2 字节排会读到恒为 0 的填充，
    表现就是"WM_INPUT 来了、点击却永远判不出来"（踩过）。
    """

    _fields_ = [
        ("usFlags", wt.USHORT),
        ("_pad", wt.USHORT),
        ("ulButtons", wt.ULONG),
        ("ulRawButtons", wt.ULONG),
        ("lLastX", wt.LONG),
        ("lLastY", wt.LONG),
        ("ulExtraInformation", wt.ULONG),
    ]

    @property
    def button_flags(self) -> int:
        """按键位（低 16 位），``RI_MOUSE_*`` 常量就住在这里。"""
        return int(self.ulButtons) & 0xFFFF


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wt.HWND),
        ("message", wt.UINT),
        ("wParam", wt.WPARAM),
        ("lParam", wt.LPARAM),
        ("time", wt.DWORD),
        ("pt", wt.POINT),
    ]


class _NatFilter(QAbstractNativeEventFilter):
    """装给 QApplication 的原生事件过滤器：只挑 ``WM_INPUT``，别的原样放过。"""

    def __init__(self, sink: Callable[[int], None]) -> None:
        super().__init__()
        self._sink = sink

    def nativeEventFilter(self, event_type, message):  # noqa: N802
        # PySide6 传的是 ``VoidPtr``：它实现了 ``int()``，**没有** ``__int__()``
        # （写成 ``message.__int__()`` 会 AttributeError，然后被静默吞掉）。
        try:
            addr = int(message)
        except (TypeError, ValueError):
            return False, 0
        if not addr:
            return False, 0
        msg = _MSG.from_address(addr)
        if msg.message == WM_INPUT:
            self._sink(int(msg.lParam))
        return False, 0


class _Watcher(QObject):
    """单例：一层栈，弹窗嵌套时永远只把点击交给最上面那一层。"""

    def __init__(self) -> None:
        super().__init__(None)
        self._stack: list[tuple[int, Callable[[int, int], None]]] = []
        self._api = None
        self._filter: _NatFilter | None = None
        self._buf = ctypes.create_string_buffer(256)
        self._size = wt.UINT(256)

    # -- 注册 ------------------------------------------------------------
    def _user32(self):
        if self._api is None:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.RegisterRawInputDevices.restype = wt.BOOL
            u.RegisterRawInputDevices.argtypes = [
                ctypes.POINTER(_RAWINPUTDEVICE), wt.UINT, wt.UINT,
            ]
            u.GetRawInputData.restype = wt.UINT
            u.GetRawInputData.argtypes = [
                wt.HANDLE, wt.UINT, ctypes.c_void_p,
                ctypes.POINTER(wt.UINT), wt.UINT,
            ]
            u.GetCursorPos.restype = wt.BOOL
            u.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
            self._api = u
        return self._api

    def _register(self, hwnd: int) -> bool:
        u = self._user32()
        dev = _RAWINPUTDEVICE(HID_USAGE_PAGE_GENERIC, HID_USAGE_GENERIC_MOUSE,
                              RIDEV_INPUTSINK, hwnd)
        return bool(u.RegisterRawInputDevices(
            ctypes.byref(dev), 1, ctypes.sizeof(_RAWINPUTDEVICE)))

    def _unregister(self) -> None:
        u = self._user32()
        dev = _RAWINPUTDEVICE(HID_USAGE_PAGE_GENERIC, HID_USAGE_GENERIC_MOUSE,
                              RIDEV_REMOVE, None)
        u.RegisterRawInputDevices(ctypes.byref(dev), 1,
                                  ctypes.sizeof(_RAWINPUTDEVICE))

    # -- 对外 ------------------------------------------------------------
    def watch(self, hwnd: int, on_click: Callable[[int, int], None]) -> bool:
        if not WINDOWS or not hwnd:
            return False
        if not self._stack:
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is None:
                return False
            self._filter = _NatFilter(self._dispatch)
            app.installNativeEventFilter(self._filter)
        self._stack.append((hwnd, on_click))
        if not self._register(hwnd):
            self._stack.pop()
            if not self._stack:
                self._teardown_filter()
            return False
        return True

    def unwatch(self, on_click: Callable[[int, int], None]) -> None:
        # **必须是 ``==`` 不是 ``is``**：每次取 ``self._on_click`` 都会新建一个
        # bound method 对象，``is`` 永远不相等，于是 ``stop()`` 从来没真的摘掉过，
        # 栈里一直留着已销毁弹窗的回调（2026-12-02 关不掉窗口的根因）。
        # bound method 的 ``==`` 比的是 ``__self__`` 与 ``__func__``，正好对。
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][1] == on_click:
                del self._stack[index]
                break
        else:
            return
        if not self._stack:
            self._unregister()
            self._teardown_filter()
        else:
            self._register(self._stack[-1][0])

    def _teardown_filter(self) -> None:
        if self._filter is None:
            return
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self._filter)
        self._filter = None

    # -- 分发 ------------------------------------------------------------
    def _dispatch(self, lparam: int) -> None:
        if not self._stack:
            return
        u = self._user32()
        size = wt.UINT(self._size.value)
        got = u.GetRawInputData(wt.HANDLE(lparam), RID_INPUT, self._buf,
                                ctypes.byref(size),
                                ctypes.sizeof(_RAWINPUTHEADER))
        if got == 0xFFFFFFFF or got == 0:
            return
        header = _RAWINPUTHEADER.from_buffer(self._buf)
        if header.dwType != RIM_TYPEMOUSE:
            return
        mouse = _RAWMOUSE.from_buffer(self._buf, ctypes.sizeof(_RAWINPUTHEADER))
        if not mouse.button_flags & RI_MOUSE_LEFT_BUTTON_DOWN:
            return
        pt = wt.POINT()
        if not u.GetCursorPos(ctypes.byref(pt)):
            return
        try:
            self._stack[-1][1](int(pt.x), int(pt.y))
        except RuntimeError:
            # 回调绑的窗口已经被 Qt 销毁（PySide 的 bound method 不会自动失效，
            # 调用时才炸 "Internal C++ object already deleted"）。不摘掉的话，
            # 此后**每一次左键按下**都会在这里抛一次，还会把原生事件回调带崩：
            # 用户看到的就是"点关闭按钮没反应"（2026-12-02 真机）。
            self._stack.pop()
            applog.log("ui", "点击监听：绑定的窗口已销毁，已摘掉这一层")
            if not self._stack:
                self._unregister()
                self._teardown_filter()


_watcher: _Watcher | None = None


def _get() -> _Watcher:
    global _watcher
    if _watcher is None:
        _watcher = _Watcher()
    return _watcher


def watch(hwnd: int, on_click: Callable[[int, int], None]) -> bool:
    """监听左键按下。``on_click(x, y)`` 收的是**物理像素**屏幕坐标。

    同一个回调再调一次 ``unwatch`` 就撤销。嵌套时只有最后注册的那层收得到。
    """
    return _get().watch(hwnd, on_click)


def unwatch(on_click: Callable[[int, int], None]) -> None:
    if _watcher is not None:
        _watcher.unwatch(on_click)


__all__ = ["WINDOWS", "unwatch", "watch"]
