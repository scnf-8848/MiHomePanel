# SPDX-License-Identifier: GPL-3.0-or-later
"""量「监控页加载」到底慢在哪：进页面 / 点播放 → 出画面。

不复刻调用顺序，直接建**真的 MonitorPage**（临时 prefs + 真设备 + 真 go2rtc +
真摄像头），测出来的就是用户看到的那一刻：

    page.show()        → showEvent 里的 prepare_streams（同步、在 UI 线程）
    点播放 → 出画面     → 取址线程 + 80 ms 轮询 + claim + CameraView.play 首帧
    hide() 再 show()   → 退出页面再进来（relay 会话已被 release）

    .venv\\Scripts\\python.exe -X utf8 scripts\\probe_monitor_load.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mijiaAPI import mijiaAPI  # noqa: E402

from mihome.core.api import Client  # noqa: E402
from mihome.core.camera import find_binary  # noqa: E402
from mihome.core.prefs import Prefs  # noqa: E402
from mihome.core.store import DeviceState, Store, build_card_empty  # noqa: E402
from mihome.core.tree import DeviceNode  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROUNDS = 2


def _store(client: Client, state: DeviceState, tmp: Path) -> Store:
    store = Store(client, None)  # type: ignore[arg-type]
    store.prefs = Prefs(tmp / "prefs.json")
    store.active_home = "h1"
    store.devices[state.did] = state
    store.prefs.set_monitor_cells([state.did])
    store.prefs.set_monitor_layout("1x1")
    return store


def main() -> int:
    from PySide6.QtWidgets import QApplication

    from mihome.ui import theme
    from mihome.ui.monitor_page import MonitorPage

    app = QApplication(sys.argv[:1])
    api = mijiaAPI()
    client = Client(api=api)
    dev = next(
        d
        for d in api.get_devices_list()
        if "camera" in str(d.get("model") or "").lower() and d.get("isOnline")
    )
    node = DeviceNode(
        str(dev["did"]), str(dev.get("name") or ""), str(dev["model"]), "camera.x",
        home="我的家", room="客厅", home_id="h1", room_id="r1",
        localip=str(dev.get("localip") or ""),
    )
    state = DeviceState(
        node=node, spec=SimpleNamespace(properties=[]),
        card=build_card_empty(node), values={}, keys={},
    )
    tmp = Path(tempfile.mkdtemp(prefix="mihome-mon-"))
    store = _store(client, state, tmp)
    net = os.environ.get("MIHOME_PROBE_NET", "").strip()
    if net:
        store.prefs.set_camera_network(net)
    print(f"设备 {node.name}  localip={node.localip!r}  网络偏好 {store.camera_network!r}")
    print(f"go2rtc {find_binary()}")

    # 只这一台，选源栏也只列这一台（省掉拓扑）
    MonitorPage._home_cameras = lambda self: [state]  # type: ignore[method-assign]

    pal = theme.palette_for("porcelain", "light")
    page = MonitorPage(store, pal)
    page.resize(1200, 800)

    for i in range(ROUNDS):
        t0 = time.perf_counter()
        page.show()
        app.processEvents()
        t_show = time.perf_counter() - t0
        cell = page._cells[0]
        t1 = time.perf_counter()
        page._on_cell_play(cell)
        deadline = t1 + 30
        while time.perf_counter() < deadline:
            app.processEvents()
            if cell.view is not None and cell.view.state == cell.view.PLAYING:
                break
            time.sleep(0.005)
        t_play = time.perf_counter() - t1
        state_name = cell.view.state if cell.view is not None else "-"
        print(
            f"  #{i + 1} 进页面(show+prepare) {t_show * 1000:6.0f} ms"
            f"  点播放→出画面 {t_play * 1000:6.0f} ms  状态 {state_name}"
        )
        page.hide()  # 离开页面：stop_all + release
        app.processEvents()
        time.sleep(1.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
