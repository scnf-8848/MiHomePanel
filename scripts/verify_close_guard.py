# SPDX-License-Identifier: GPL-3.0-or-later
"""验证「关窗 / 关弹窗」这条链路上的对象判活。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_close_guard.py``

2026-12-02 真机：点右上角 X 关不掉程序。终端里的报错是

    File "main_window.py", line 851, in hide_to_tray
      self._release_camera_sessions("收进托盘")
    File "main_window.py", line 773, in _release_camera_sessions
      close_all_playbacks()
    File "playback_window.py", line 54, in close_all_playbacks
      window.close()
    RuntimeError: libshiboken: Internal C++ object (PlaybackWindow) already deleted.

根因两条，本脚本各钉一组：

1. **回放 / 独立窗口的 parent 是详情页**，详情页 ``deleteLater`` 会把子窗口连坐销毁；
   Python 这边的 wrapper 和 ``_OPEN`` 里的 weakref 都还在（``ref()`` 不返回 ``None``），
   直接 ``close()`` 就抛。现在按 ``shiboken6.isValid`` 判活。
2. ``click_watch._Watcher.unwatch`` 原来用 ``is`` 比较 bound method——每次取
   ``self._on_click`` 都是新对象，``is`` 永远不相等，``stop()`` 从来没真摘掉过，
   栈里留着已销毁弹窗的回调，此后每次左键按下都抛一次 RuntimeError。
"""

from __future__ import annotations

import os
import sys
import weakref
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from shiboken6 import isValid  # noqa: E402

from mihome.ui import camera_popout, click_watch, playback_window  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not ok:
        FAILS.append(f"{name} {detail}".rstrip())


def flush(app: QApplication, rounds: int = 3) -> None:
    for _ in range(rounds):
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class _Owner:
    """冒充 ``OutsideClickDismiss``：每次取 ``on_click`` 都是一个新 bound method。"""

    def __init__(self) -> None:
        self.hits = 0

    def on_click(self, _x: int, _y: int) -> None:
        self.hits += 1


def test_unwatch_bound_method() -> None:
    w = click_watch._Watcher()  # noqa: SLF001 - 就是要测私有栈
    owner = _Owner()
    w._stack.append((0, owner.on_click))  # noqa: SLF001
    w.unwatch(owner.on_click)  # 重新取一次，和入栈时的那个不是同一个对象
    check("重新取的 bound method 也能摘掉监听", w._stack == [], f"栈={w._stack!r}")


def test_unwatch_keeps_others() -> None:
    w = click_watch._Watcher()  # noqa: SLF001
    a, b = _Owner(), _Owner()
    w._stack.append((0, a.on_click))  # noqa: SLF001
    w.unwatch(b.on_click)
    check("不相关的回调不会被误删", len(w._stack) == 1)
    w._stack.clear()  # noqa: SLF001 - 别把栈留给下一个用例


def test_playback_dead_window(app: QApplication) -> None:
    holder = QWidget()  # 冒充 PlaybackWindow：判活只看 C++ 对象，不看类型
    playback_window._OPEN.append(weakref.ref(holder))  # noqa: SLF001
    holder.deleteLater()
    flush(app)
    check("销毁后 isValid 为假（前提）", not isValid(holder))

    raised: BaseException | None = None
    try:
        playback_window.close_all_playbacks()
    except BaseException as exc:  # noqa: BLE001 - 就是要看它抛不抛
        raised = exc
    check("close_all_playbacks 不死于已销毁窗口", raised is None, repr(raised))
    check("死引用已从 _OPEN 清掉", len(playback_window._OPEN) == 0)  # noqa: SLF001


def test_popout_dead_window(app: QApplication) -> None:
    holder = QWidget()
    camera_popout._OPEN_POPOUTS.append(weakref.ref(holder))  # noqa: SLF001
    holder.deleteLater()
    flush(app)

    raised: BaseException | None = None
    try:
        camera_popout.close_all_popouts()
    except BaseException as exc:  # noqa: BLE001
        raised = exc
    check("close_all_popouts 不死于已销毁窗口", raised is None, repr(raised))
    check("死引用已从 _OPEN_POPOUTS 清掉", len(camera_popout._OPEN_POPOUTS) == 0)  # noqa: SLF001


def test_alive_still_closed(app: QApplication) -> None:
    w = QWidget()
    w.show()
    playback_window._OPEN.append(weakref.ref(w))  # noqa: SLF001
    playback_window.close_all_playbacks()
    check("活着的窗口仍会被关掉", not w.isVisible())
    w.deleteLater()
    flush(app)


def test_release_sequence(app: QApplication) -> None:
    """``MainWindow._release_camera_sessions`` 里那两步连着跑，一步都不能抛。"""
    popout = QWidget()
    playback = QWidget()
    camera_popout._OPEN_POPOUTS.append(weakref.ref(popout))  # noqa: SLF001
    playback_window._OPEN.append(weakref.ref(playback))  # noqa: SLF001
    popout.deleteLater()
    playback.deleteLater()
    flush(app)

    raised: BaseException | None = None
    try:
        camera_popout.close_all_popouts()
        playback_window.close_all_playbacks()
    except BaseException as exc:  # noqa: BLE001
        raised = exc
    check("关窗路径（popout → playback）连环调用不抛", raised is None, repr(raised))


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    test_unwatch_bound_method()
    test_unwatch_keeps_others()
    test_playback_dead_window(app)
    test_popout_dead_window(app)
    test_alive_still_closed(app)
    test_release_sequence(app)
    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：")
        for line in FAILS:
            print("  -", line)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
