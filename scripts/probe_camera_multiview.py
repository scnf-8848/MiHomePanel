# SPDX-License-Identifier: GPL-3.0-or-later
"""摄像头：多路同屏时"新开一路"不该踢掉已经在播的其它路（真机探针）。

2026-11-29 之前：每新开一路都要重启 go2rtc（改配置只能重启），重启会掐断所有
消费者 —— 监控页上正在播的格子直接 ``Demuxing failed``、不会自愈。现在改成
单流级 ``PUT/DELETE /api/streams``，这个探针就是钉"老流一个包都不掉"。

它用**假源**当"第二路"（不需要第二台摄像头）：假源拨号会失败，但
add/remove 这条路径与真实新增一路完全相同。

    .venv\\Scripts\\python.exe -X utf8 scripts/probe_camera_multiview.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mijiaAPI import mijiaAPI  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core.api import Client  # noqa: E402
from mihome.core.camera import CameraSource, shared  # noqa: E402
from mihome.ui import theme  # noqa: E402
from mihome.ui.camera_view import CameraView  # noqa: E402

FAKE = CameraSource(
    did="0000000000",
    model="chuangmi.camera.069a01",
    localip="192.0.2.77",
    name="假第二路",
    online=True,
)


def main() -> int:
    app = QApplication(sys.argv[:1])
    api = mijiaAPI()
    client = Client(api=api)
    cams = [
        d
        for d in api.get_devices_list()
        if str(d.get("model")) == "chuangmi.camera.069a01" and d.get("isOnline")
    ]
    if not cams:
        print("没有在线摄像头，跳过")
        return 0
    dev = cams[0]
    node = SimpleNamespace(
        did=str(dev["did"]),
        model=str(dev["model"]),
        localip=str(dev.get("localip") or ""),
        name=str(dev.get("name") or ""),
        online=True,
    )

    svc = shared()
    view = CameraView(theme.palette_for("porcelain", "light"), "#3B82F6")
    view.resize(480, 270)
    view.show()

    url = svc.open(client, node, remote=False)
    view.play(url)
    t = time.perf_counter()
    while time.perf_counter() - t < 45 and view.state != CameraView.PLAYING:
        app.processEvents()
        time.sleep(0.005)
    if view.state != CameraView.PLAYING:
        print(f"第一路没出画（{view.state} / {view.toolTip()[:60]}），后续无意义")
        return 1
    print(f"第一路出画 {time.perf_counter() - t:.2f}s  frames={view._frames}")

    def watch(seconds: float) -> tuple[bool, int]:
        start = view._frames
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            app.processEvents()
            if view.state != CameraView.PLAYING:
                return False, view._frames
            time.sleep(0.01)
        return True, view._frames - start

    rt = svc._runtime
    assert rt is not None
    t0 = time.perf_counter()
    rt.set_source(FAKE)
    add_ms = (time.perf_counter() - t0) * 1000
    alive, gained = watch(6.0)
    print(f"新增一路 {add_ms:.0f} ms → 老路仍在播={alive}  这段时间新增帧 {gained}")
    ok_add = alive and gained > 30

    t0 = time.perf_counter()
    rt.drop_source(FAKE.did)
    drop_ms = (time.perf_counter() - t0) * 1000
    alive2, gained2 = watch(4.0)
    print(f"删掉那路 {drop_ms:.0f} ms → 老路仍在播={alive2}  这段时间新增帧 {gained2}")
    ok_drop = alive2 and gained2 > 20

    print(f"结论：{'通过' if (ok_add and ok_drop) else '不通过'}")
    return 0 if (ok_add and ok_drop) else 1


if __name__ == "__main__":
    raise SystemExit(main())
