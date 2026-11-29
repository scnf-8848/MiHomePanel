# SPDX-License-Identifier: GPL-3.0-or-later
"""对比三种"承载方式"的首帧耗时：RTSP / MPEG-TS over HTTP / fMP4 over HTTP。

只测量，不改生产代码。同一个 go2rtc、同一台摄像头、同一台机器，
每档 3 轮、轮间等 2.5 s 让生产者自然停（保证每轮都是冷生产者）。

    .venv\\Scripts\\python.exe -X utf8 scripts\\probe_camera_carrier.py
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


class Probe:
    def __init__(self) -> None:
        from PySide6.QtWidgets import QApplication

        self.app = QApplication(sys.argv[:1])

    def run(self, url: str, timeout: float = 20.0, settle: float = 2.0):
        from PySide6.QtCore import QUrl
        from PySide6.QtMultimedia import QMediaPlayer, QVideoSink

        player = QMediaPlayer()
        sink = QVideoSink()
        player.setVideoSink(sink)
        started = time.time()
        first: list[float] = []
        total: list[int] = []
        size: list[str] = []
        marks: list[str] = []
        has_audio: list[bool] = []
        errors: list[str] = []

        def on_status(status) -> None:
            marks.append(f"{time.time() - started:.2f}s {status.name}")
            if status.name in ("InvalidMedia", "NoMedia"):
                errors.append(status.name)

        def on_error(_err, text: str) -> None:
            errors.append(text)

        def on_frame(frame) -> None:
            if not frame.isValid():
                return
            total.append(1)
            if not first:
                first.append(time.time() - started)
                size.append(f"{frame.width()}x{frame.height()}")
                has_audio.append(bool(player.hasAudio()))

        player.mediaStatusChanged.connect(on_status)
        player.errorOccurred.connect(on_error)
        sink.videoFrameChanged.connect(on_frame)
        player.setSource(QUrl(url))
        player.play()
        deadline = time.time() + timeout
        while time.time() < deadline and not first:
            self.app.processEvents()
            time.sleep(0.005)
        end = time.time() + settle
        while time.time() < end:
            self.app.processEvents()
            time.sleep(0.005)
        player.stop()
        player.setSource(QUrl())
        for _ in range(80):
            self.app.processEvents()
            time.sleep(0.002)
        player.deleteLater()
        sink.deleteLater()
        self.app.processEvents()
        return {
            "first": first[0] if first else None,
            "size": size[0] if size else "",
            "fps": len(total) / settle if total else 0,
            "marks": marks,
            "errors": errors,
            "audio": has_audio[0] if has_audio else None,
            "frames": len(total),
        }


def main() -> int:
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

    workdir = Path(tempfile.mkdtemp(prefix="mihome-carrier-"))
    rt = Go2rtcRuntime(binary, str(auth["userId"]), str(auth["passToken"]))
    rt._workdir = workdir
    rt._log_path = workdir / "go2rtc.log"
    rt.start([src])
    name = rt.stream_name(src.did)
    probe = Probe()

    carriers = [
        ("RTSP 全部（现状）", rt.url(src.did)),
        ("RTSP 只要视频", f"rtsp://127.0.0.1:{rt.rtsp_port}/{name}?video"),
        ("fMP4 / HTTP", f"http://127.0.0.1:{rt.api_port}/api/stream.mp4?src={name}&mp4"),
    ]

    results: dict[str, list[float]] = {}
    for cycle in range(2):
        order = carriers if cycle == 0 else list(reversed(carriers))
        print(f"\n=== 第 {cycle + 1} 循环（{'正序' if cycle == 0 else '倒序'}，排除后测占便宜）")
        for label, url in order:
            print(f"{label}")
            for i in range(ROUNDS):
                got = probe.run(url)
                t = got["first"]
                if t is None:
                    print(f"  #{i + 1} 没出画面  {got['errors'][:2]}  {got['marks'][:3]}")
                else:
                    results.setdefault(label, []).append(t)
                    print(
                        f"  #{i + 1} 首帧 {t:5.2f}s  {got['size']}  {got['fps']:.1f} fps"
                        f"  帧数 {got['frames']}  音轨 {got['audio']}"
                        f"  {' → '.join(got['marks'][:3])}"
                    )
                time.sleep(2.5)

    print("\n汇总")
    for label, times in results.items():
        if times:
            print(
                f"  {label:16s} 均值 {sum(times) / len(times):.2f}s  "
                f"区间 {min(times):.2f}–{max(times):.2f}s（{len(times)} 次）"
            )
        else:
            print(f"  {label:16s} 全部失败")

    rt.stop()
    shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
