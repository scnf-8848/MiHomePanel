# SPDX-License-Identifier: GPL-3.0-or-later
"""验证详情页的「自动起流」策略：**已经取消**（2026-12-02 用户要求）。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_camera_autoplay.py``

只验路由与代码形状，不碰真实摄像头 / go2rtc：

* 详情页构造里不许再挂"打开就起流"的定时器（`_auto_start_camera` 已删）；
* 从卡片墙接续过来的在播画面仍归 `adopt_playing_camera` 管（那是用户点过播放的）；
* 关掉回放窗口时只有"打开回放前正在看实时画面"才自动接回来；
* 打开回放不 `release()`（不拆 relay），否则读索引要等一次重新握手；
* prefs 里已无 `camera_preheat` / `camera_network`，版本 v23；
* 主窗口的进程级预热只起 go2rtc 子进程，不取流。
"""

from __future__ import annotations

import inspect
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = Path(tempfile.mkdtemp(prefix="mihome-autoplay-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP / "data")

from mihome.core.prefs import PREFS_VERSION, Prefs  # noqa: E402

from mihome.ui.detail import DetailDialog  # noqa: E402
from mihome.ui.main_window import MainWindow  # noqa: E402
from mihome.ui.settings import SettingsDialog  # noqa: E402

OK = 0
FAIL = 0


def check(name: str, got: object, want: object) -> None:
    global OK, FAIL
    if got == want:
        OK += 1
        print(f"PASS  {name}: {got!r}")
    else:
        FAIL += 1
        print(f"FAIL  {name}: 得到 {got!r}，期望 {want!r}")


def main() -> None:
    # 1. 自动起流整个方法已经删掉（不是关掉开关，而是没有这条路）
    check("无 _auto_start_camera", hasattr(DetailDialog, "_auto_start_camera"), False)
    check("无 _cam_auto_started 字段", hasattr(DetailDialog, "_cam_auto_started"), False)

    # 2. 构造里不许挂起流定时器：只留一句注释说明为什么不自动播
    init_src = inspect.getsource(DetailDialog.__init__)
    check("构造里不挂 _auto_start_camera", "_auto_start_camera" not in init_src, True)
    check("构造里不直接 _start_camera", "_start_camera" not in init_src, True)

    # 3. 从卡片墙接续的在播画面照旧：adopt_playing_camera 还在（用户点过播放）
    check("接续入口还在", callable(getattr(DetailDialog, "adopt_playing_camera", None)), True)

    # 4. 关回放窗口：一律不自动播直播（2026-12-03 用户要求）
    close_src = inspect.getsource(DetailDialog._on_playback_closed)
    check("回放关闭不自动播直播",
          "_start_camera" not in close_src and "_cam_resume" not in close_src, True)
    check("回放关闭收回空态", "show_idle()" in close_src, True)
    open_src = inspect.getsource(DetailDialog._open_playback)
    check("打开回放时记下在播状态",
          "was_live = bool(self._cam_live or self._cam_job is not None)" in open_src, True)
    check("打开回放不 release（不拆 relay）",
          "playbacks().release(" not in open_src, True)
    check("打开回放先取消旧播放意图",
          "self._cam_job_token = 0" in open_src
          and "self._cam_wants_play = False" in open_src
          and 'self._cam_url = ""' in open_src, True)
    collect_src = inspect.getsource(DetailDialog._collect_camera)
    check("取消的取流结果不留地址",
          "if not play:" in collect_src and 'self._cam_url = ""' in collect_src, True)
    check("打开回放把手交给窗口收设备",
          "takeover=was_live" in open_src, True)

    # 5. 偏好层：预热字段与取流方式都已删（2026-12-02 起只走远程中继）
    prefs = Prefs(_TMP / "prefs.json")
    check("camera_preheat 字段已移除", hasattr(prefs, "camera_preheat"), False)
    check("取流方式字段已移除", hasattr(prefs, "camera_network"), False)
    check("偏好版本 v23", PREFS_VERSION, 23)

    # 6. 设置页已无两个开关的信号 / 控件方法
    check("设置页无预热信号", hasattr(SettingsDialog, "camera_preheat_changed"), False)
    check("设置页无取流回调", hasattr(SettingsDialog, "_on_camera_network"), False)

    # 7. 进程级预热：启动时把 go2rtc 子进程拉起来（不起流）。2026-11-28 加，
    # 配合自建 go2rtc 的换票缓存补丁，把"进程启动 + 云端换票"挪出点击后的关键路径；
    # 2026-12-02 起只走远程中继，预热只剩"起进程"这一件事（CameraService.warm）。
    warm = getattr(MainWindow, "_warm_camera_service", None)
    check("主窗口有进程级预热", callable(warm), True)
    src = inspect.getsource(MainWindow)
    check("加载完就预热", "_warm_camera_service()" in src, True)
    if callable(warm):
        body = inspect.getsource(warm)
        check("只跑一次（先查标志）", body.index("_camera_warmed:") < body.index("Thread("), True)
        check("设备表空时不置位",
              body.index("if not self.store.devices:") < body.index("_camera_warmed = True"), True)
        check("用 warm()，不取流", ".warm(" in body and ".open(" not in body, True)

    print(f"\n通过 {OK} 项，失败 {FAIL} 项")
    raise SystemExit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
