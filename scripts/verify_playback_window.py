# SPDX-License-Identifier: GPL-3.0-or-later
"""验证回放窗口的列表与跳段路由（离屏，不碰真机）。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_playback_window.py``

用一个假的服务对象替掉 ``camera_service()``：索引返回两天共 5 段，然后检查
天/小时/段三级懒加载、点段走 ``open(playback=)``、已在播时改走热跳、关窗换回直播。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = Path(tempfile.mkdtemp(prefix="mihome-pw-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP / "data")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core.camera import RecordSegment  # noqa: E402
from mihome.ui import playback_window as pw  # noqa: E402
from mihome.ui import theme  # noqa: E402

OK = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global OK, FAIL
    if cond:
        OK += 1
        print(f"OK   {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


class FakeClient:
    def raw(self):
        return type("Raw", (), {"auth_data": {"userId": "1", "passToken": "t"}})()


class FakeNode:
    did = "111"
    model = "chuangmi.camera.069a01"
    name = "测试摄像头"
    online = True
    localip = "192.0.2.9"


class FakeService:
    epoch = 1

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        base = 1796212649
        self._records = [
            RecordSegment(base, 60, True),
            RecordSegment(base + 60, 60, False),
            RecordSegment(base + 7200, 30, False),
            RecordSegment(base - 86400, 60, False),
            RecordSegment(base - 86400 - 3600, 60, True),
        ]

    def prepare(self, client, nodes):
        self.calls.append(("prepare",))
        return 1

    def records(self, did):
        self.calls.append(("records", did))
        return list(self._records)

    def open(self, client, node, *, remote=False, playback=None, guard=None):
        self.calls.append(("open", playback))
        return "rtsp://127.0.0.1:8554/cam_111"

    def jump_playback(self, did, start, duration):
        self.calls.append(("jump", start, duration))
        return True

    def set_live(self, did):
        self.calls.append(("set_live", did))


def pump(app: QApplication, seconds: float = 2.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    service = FakeService()
    original = pw.camera_service
    pw.camera_service = lambda: service  # type: ignore[assignment]
    try:
        win = pw.PlaybackWindow(
            FakeClient(), FakeNode(), theme.palette_for("light", "light"), accent="#3D7EFF"
        )
        played: list[str] = []

        def fake_play(url: str) -> None:
            played.append(url)
            # 假播放器不会真的换状态；手动置成"在播"，第二段才会走热跳分支
            win._view._state = pw.CameraView.PLAYING

        win._view.play = fake_play  # type: ignore[method-assign]

        pump(app, 1.5)
        tree = win._tree
        check("读到索引", ("records", "111") in service.calls, str(service.calls))
        check("天节点 2 个", tree.topLevelItemCount() == 2, str(tree.topLevelItemCount()))

        day0 = tree.topLevelItem(0)
        day0.setExpanded(True)
        pump(app, 0.2)
        check("展开出小时节点", day0.childCount() >= 1, str(day0.childCount()))

        # 收集已展开出来的所有段节点，点第一段起流、第二段走热跳
        seg_items = []
        for i in range(day0.childCount()):
            hour = day0.child(i)
            hour.setExpanded(True)
            pump(app, 0.1)
            for j in range(hour.childCount()):
                seg_items.append(hour.child(j))
        check("展开出分钟段", bool(seg_items), str(len(seg_items)))

        if seg_items:
            win._on_item_clicked(seg_items[0], 0)
            pump(app, 1.2)
            opened = [c for c in service.calls if c[0] == "open"]
            check("点段走 open(playback)", bool(opened), str(service.calls))
            check(
                "playback 参数是 (start,dur)",
                bool(opened) and opened[0][1] is not None,
                str(opened),
            )
            check("地址交给播放器", bool(played), str(played))

            if len(seg_items) > 1:
                win._on_item_clicked(seg_items[1], 0)
                pump(app, 0.3)
                check(
                    "已在播时走热跳",
                    any(c[0] == "jump" for c in service.calls),
                    str(service.calls),
                )

        win.close()
        pump(app, 0.2)
        check("关窗换回直播", any(c[0] == "set_live" for c in service.calls), str(service.calls))
    finally:
        pw.camera_service = original  # type: ignore[assignment]

    print(f"\n{OK} OK / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
