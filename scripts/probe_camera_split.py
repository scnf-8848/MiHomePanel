# SPDX-License-Identifier: GPL-3.0-or-later
"""端到端量「程序内」的首帧与出声：CameraView + 真 go2rtc + 真摄像头。

不做假播放器：走 CameraView.play()（现在只订阅 ?video），首帧到达后再
set_muted(False) 让旁路把声音接上，量两件事：
  1. 点播放 → 画面上有帧；
  2. 点喇叭 → 第一块音频解码出来（画面不中断）。

    .venv\\Scripts\\python.exe -X utf8 scripts\\probe_camera_split.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from mijiaAPI import mijiaAPI  # noqa: E402

from mihome.core.camera import CameraSource, Go2rtcRuntime  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROUNDS = 2


def main() -> int:
    from PySide6.QtMultimedia import QAudioBufferOutput
    from PySide6.QtWidgets import QApplication

    from mihome.ui import theme
    from mihome.ui.camera_view import CameraView

    app = QApplication(sys.argv[:1])
    api = mijiaAPI()
    dev = next(
        d
        for d in api.get_devices_list()
        if "camera" in str(d.get("model") or "").lower() and d.get("isOnline")
    )
    src = CameraSource(
        did=str(dev["did"]),
        model=str(dev["model"]),
        localip=str(dev.get("localip") or ""),
        name=str(dev.get("name") or ""),
    )
    auth = api.auth_data
    binary = Path(os.environ["LOCALAPPDATA"]) / "MiHomePanel" / "go2rtc" / "go2rtc.exe"
    workdir = Path(tempfile.mkdtemp(prefix="mihome-split-"))
    rt = Go2rtcRuntime(binary, str(auth["userId"]), str(auth["passToken"]))
    rt._workdir = workdir
    rt._log_path = workdir / "go2rtc.log"
    rt.start([src])
    url = rt.url(src.did)

    view = CameraView(theme.palette_for("porcelain", "light"), "#3B82F6")
    view.resize(600, 300)
    view.show()

    for i in range(ROUNDS):
        t0 = time.time()
        view.play(url)  # play() 会把帧计数清零，不能拿它当"出画了"的判据
        while time.time() - t0 < 20 and view.state != CameraView.PLAYING:
            app.processEvents()
            time.sleep(0.005)
        first = time.time() - t0 if view.state == CameraView.PLAYING else None
        print(f"  #{i + 1} 首帧 {first and round(first, 2)}s  状态 {view.state}  "
              f"源 {view._player.source().toString().rsplit('/', 1)[-1]}")

        # 画面已经在动，现在"点喇叭"
        t1 = time.time()
        view.set_muted(False)
        side = view._side_player
        got: list[float] = []
        if side is not None:
            buf = QAudioBufferOutput()
            side.setAudioBufferOutput(buf)
            buf.audioBufferReceived.connect(
                lambda b: got.append(time.time() - t1)
            )
        while time.time() - t1 < 6 and not got:
            app.processEvents()
            time.sleep(0.005)
        print(f"      出声 {round(got[0], 3) if got else None}s  "
              f"旁路源 {side.source().toString().rsplit('/', 1)[-1] if side else '-'}  "
              f"帧数 {view.frames}（画面没重连）")
        app.processEvents()
        view.set_muted(True)
        view.stop()
        for _ in range(60):
            app.processEvents()
            time.sleep(0.005)
        time.sleep(2.5)

    view.deleteLater()
    app.processEvents()
    rt.stop()
    shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
