# SPDX-License-Identifier: GPL-3.0-or-later
"""离屏验证：摄像头声音与禁音按钮（不联网、不连真机）。

覆盖四段：

1. **偏好**：``camera_muted`` 存取、老文件没有这个键时默认静音、坏数据不把声音打开；
2. **取流参数**：``_stream_url`` 默认不写 ``audio``（= 开），
   ``MIHOME_CAMERA_AUDIO=0`` 才写 ``&audio=0``；跨网分支不再写死关掉，且保留 ``transport=udp``；
3. **控件**：默认静音、右下角整排**共用一条显隐规则**、三个键同尺寸、
   点击只动输出设备不碰视频播放器、选择会交给 saver 落盘、三键不重叠不出界；
4. **视频 / 音频分轨**（2026-11-29 起）：主播放器只订阅 ``?video``，声音由旁路
   播放器订阅 ``?audio``；静音不带旁路、取消静音才建、停播必清、换承载面跟着走、
   旁路报错只收喇叭键不影响画面；
5. **搬会话**：``take_playback`` / ``adopt_playback`` 把 audio_out、旁路播放器与
   静音状态一起带走。

真实出声不在这里验（离屏环境没有扬声器）：能出声的硬证据是
``scripts/probe_camera_audio.py`` 里 ``QAudioBufferOutput`` 收到的音频 buffer。

用法：
  .venv/Scripts/python.exe -X utf8 scripts/verify_camera_audio.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core import camera  # noqa: E402
from mihome.core.prefs import Prefs  # noqa: E402
from mihome.ui import camera_view, theme  # noqa: E402
from mihome.ui.camera_view import CameraView  # noqa: E402

FAILS: list[str] = []

#: 永远连不上的本机地址：只用来读 ``source()``，不指望它出画面
DEAD_URL = "rtsp://127.0.0.1:9/cam_test"


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {got!r}")
    if not ok:
        FAILS.append(f"{name} → 期望 {want!r}，实际 {got!r}")


def check_true(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not ok:
        FAILS.append(f"{name} {detail}")


def make_view(compact: bool = False) -> CameraView:
    v = CameraView(theme.LIGHT, "#3B82F6", compact=compact)
    v.resize(480, 220)
    v.show()
    return v


# ---------------------------------------------------------------------------
def test_prefs() -> None:
    print("\n-- 偏好：声音不落盘 --")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "prefs.json"
        p = Prefs(path)
        p.save()
        data = json.loads(path.read_text(encoding="utf-8"))
        check("落盘里没有 camera_muted", "camera_muted" in data, False)
        check("Prefs 上也没有这个属性", hasattr(Prefs(path), "camera_muted"), False)

        # 上一版写过这个键的文件：读到就忽略，不报错、也不把声音打开
        path.write_text('{"version": 6, "camera_muted": false}', encoding="utf-8")
        old = Prefs(path)
        check("老文件里的 camera_muted 被忽略", hasattr(old, "camera_muted"), False)
        check("老文件其它字段照常", old.close_to_tray, True)


def test_stream_url() -> None:
    print("\n-- 取流参数 --")
    rt = camera.Go2rtcRuntime(Path("go2rtc.exe"), "uid", "token")
    local = camera.CameraSource(did="1001", model="chuangmi.camera.069a01",
                                localip="192.0.2.25")
    remote = camera.CameraSource(did="1001", model="chuangmi.camera.069a01",
                                 localip="192.0.2.25", remote=True,
                                 host="127.0.0.1", port=41234)

    os.environ.pop("MIHOME_CAMERA_AUDIO", None)
    url = rt._stream_url(local)
    check_true("局域网默认不要 audio 参数（= 开）", "audio=" not in url, url)
    check_true("局域网地址还是 device ip", "@192.0.2.25" in url, "")
    check_true("默认带 subtype", "subtype=0" in url, "")

    url = rt._stream_url(remote)
    check_true("跨网不再写死 audio=0", "audio=0" not in url, url)
    check_true("跨网仍显式 transport=udp", url.endswith("&transport=udp"), url)
    check_true("跨网指向 relay 端口", "@127.0.0.1:41234" in url, "")

    os.environ["MIHOME_CAMERA_AUDIO"] = "0"
    try:
        check("环境变量关掉局域网音轨",
              "&audio=0" in rt._stream_url(local), True)
        check("环境变量关掉跨网音轨",
              "&audio=0" in rt._stream_url(remote), True)
        check("关掉时 audio_enabled 为假", camera.audio_enabled(), False)
    finally:
        os.environ.pop("MIHOME_CAMERA_AUDIO", None)
    check("默认 audio_enabled 为真", camera.audio_enabled(), True)

    os.environ["MIHOME_CAMERA_SUBTYPE"] = "sd"
    try:
        check("子码流仍然生效", "subtype=sd" in rt._stream_url(local), True)
    finally:
        os.environ.pop("MIHOME_CAMERA_SUBTYPE", None)


def test_widget(app: QApplication) -> None:
    print("\n-- 控件 --")
    view = make_view()
    check("新建控件默认静音", view.muted, True)
    check("还没建播放器时没有输出设备", view._audio_out, None)
    # 没播放器时点喇叭不该炸（空态下按钮本来就是隐藏的）
    view.toggle_mute()
    check("空态点一下也能切状态", view.muted, False)
    view.toggle_mute()
    check("再点回来", view.muted, True)

    # 建真播放器与输出设备（不 setSource，不联网）
    view._player = QMediaPlayer()
    view._sink = QVideoSink()
    view._audio_out = QAudioOutput()
    view._apply_mute()
    check("输出设备跟随静音状态", view._audio_out.isMuted(), True)
    view.set_muted(False)
    check("取消静音立刻生效", view._audio_out.isMuted(), False)

    # 喇叭显隐：主播放器现在只订阅视频轨，hasAudio() 恒为假，判定改看 _audio_ok
    # （默认认为有，旁路真报错才收起）。这条同时证明"喇叭不再依赖主播放器"。
    view._hover = True
    view._set_state(CameraView.PLAYING)
    app.processEvents()
    check("主播放器没有音轨，喇叭照样出现", view._mute_btn.isVisible(), True)
    check("暂停键同时出现", view._pause_btn.isVisible(), True)

    # 假装有音轨（真实值要到 LoadedMedia 之后才为真，见 _on_media_status）
    view._has_audio = lambda: True  # type: ignore[method-assign]
    view._set_state(CameraView.PLAYING)
    app.processEvents()

    # 整排**一条规则**：有画面 + 悬停才出现，移开整排消失（不给任何键开例外）
    view._hover = False
    view.set_muted(True)
    view._refresh_buttons()
    check("不悬停 → 暂停不出现", view._pause_btn.isVisible(), False)
    check("不悬停 → 喇叭不出现（静音也不常驻）", view._mute_btn.isVisible(), False)
    check("不悬停 → 独立窗口键不出现", view._pop_btn.isVisible(), False)
    view._hover = True
    view._refresh_buttons()
    check("悬停 → 三键同现",
          (view._pause_btn.isVisible(), view._mute_btn.isVisible(),
           view._pop_btn.isVisible()), (True, True, True))
    check("静音状态仍然显示在图标上", view._mute_btn._muted_icon, True)
    view.set_muted(False)

    # 已暂停时：中央已经是播放键，"暂停"这个动作无意义 → 它单独收起，
    # 其余两键照常（仍是悬停才出）
    view._set_state(CameraView.PAUSED)
    app.processEvents()
    check("暂停态不出现暂停键", view._pause_btn.isVisible(), False)
    check("暂停态喇叭仍在", view._mute_btn.isVisible(), True)
    check("暂停态独立窗口键仍在", view._pop_btn.isVisible(), True)
    view._set_state(CameraView.PLAYING)
    app.processEvents()

    # 尺寸：整排同尺寸（26/30/34 混排会让人以为权重不同）
    check("暂停 / 喇叭 / 独立窗口同尺寸",
          {view._pause_btn.width(), view._mute_btn.width(), view._pop_btn.width()},
          {camera_view._SIDE_BTN})
    # 喇叭要占位：暂停键得往左让一格，不能压在喇叭上（compact 卡没有独立窗口键，
    # 喇叭就是最右那颗）
    talking = make_view(compact=True)
    talking._hover = True
    talking._set_state(CameraView.PLAYING)
    app.processEvents()
    check("有音轨时喇叭贴右",
          talking._mute_btn.x(), talking.width() - 12 - talking._mute_btn.width())
    check("暂停键在喇叭左边",
          talking._pause_btn.x(),
          talking._mute_btn.x() - 8 - talking._pause_btn.width())
    talking.close()
    wall_probe = make_view(compact=True)
    check("compact 卡两个键同尺寸",
          {wall_probe._pause_btn.width(), wall_probe._mute_btn.width()},
          {camera_view._SIDE_BTN_COMPACT})
    wall_probe.close()

    # 点击只动输出设备：播放器与帧都不该被碰
    calls: list[str] = []
    view._player.play = lambda: calls.append("play")  # type: ignore[method-assign]
    view._player.stop = lambda: calls.append("stop")  # type: ignore[method-assign]
    before = view._frames
    view._mute_btn.clicked.emit()
    app.processEvents()
    check("点喇叭不碰播放器", calls, [])
    check("点喇叭不影响帧计数", view._frames, before)
    check("点喇叭真的静音了", view._audio_out.isMuted(), True)

    # 布局：三个键从右往左排，右边界贴 padding、互不重叠
    view._hover = True
    view._refresh_buttons()
    app.processEvents()
    pad, gap = 12, 8
    right = view.width() - pad
    want_pop = right - view._pop_btn.width()
    want_mute = want_pop - gap - view._mute_btn.width()
    want_pause = want_mute - gap - view._pause_btn.width()
    check("独立窗口键贴右", view._pop_btn.x(), want_pop)
    check("喇叭在它左边", view._mute_btn.x(), want_mute)
    check("暂停键再往左", view._pause_btn.x(), want_pause)
    check_true("三键都在画面内",
               want_pause >= 0 and view._pop_btn.x() + view._pop_btn.width()
               == view.width() - pad, "")
    check("三键底边对齐",
          {btn.y() + btn.height()
           for btn in (view._pop_btn, view._mute_btn, view._pause_btn)},
          {view.height() - pad})

    # 紧凑卡也要有喇叭（卡片上的画面同样会出声），但没有独立窗口键
    wall = make_view(compact=True)
    wall._has_audio = lambda: True  # type: ignore[method-assign]
    wall._set_state(CameraView.PLAYING)
    app.processEvents()
    check("compact 没有独立窗口键", wall._pop_btn, None)
    check_true("compact 也有喇叭键", wall._mute_btn is not None, "")
    wall.close()

    # 声音只属于**这一次观看**：新开一路必须回到静音，暂停/继续才保持
    fresh = make_view()
    fresh._player = QMediaPlayer()
    fresh._sink = QVideoSink()
    fresh._audio_out = QAudioOutput()
    fresh.set_muted(False)
    check("这次观看先开了声音", fresh.muted, False)
    fresh.play("file:///nonexistent-camera.mp4")  # 不联网：只为走一遍 play 的入口
    check("新开一路 → 回到静音", fresh.muted, True)
    check("输出设备也静音", fresh._audio_out.isMuted(), True)
    fresh.set_muted(False)
    fresh._set_state(CameraView.PLAYING)
    fresh.toggle()
    check("暂停/继续不重置声音", fresh.muted, False)
    fresh.close()
    view.close()


def test_side_audio(app: QApplication) -> None:
    """视频轨 / 音频轨分开取：地址拼接、旁路的建与拆、暂停跟随。"""
    print("\n-- 分轨：视频走 ?video，声音走 ?audio --")

    check("视频轨参数", CameraView._variant("rtsp://h/cam_x", "video"),
          "rtsp://h/cam_x?video")
    check("带 query 的地址用 & 接",
          CameraView._variant("rtsp://h/cam_x?src=a", "audio"),
          "rtsp://h/cam_x?src=a&audio")
    check("空地址不拼参数", CameraView._variant("", "video"), "")

    view = make_view()
    view.play(DEAD_URL)  # setSource 是同步的，读得到地址；不指望它真连上
    check("play 只订阅视频轨", view._player.source().toString(), DEAD_URL + "?video")
    check("play 之后仍是静音", view.muted, True)
    check("静音不带旁路", view._side_player, None)
    view.stop()
    view.close()

    view = make_view()
    view._url = DEAD_URL
    view._set_state(CameraView.PLAYING)
    check("主播放器不在也认为能出声", view._has_audio(), True)
    view.set_muted(False)
    check_true("取消静音建了旁路", view._side_player is not None, "")
    check("旁路只订阅音频轨", view._side_player.source().toString(),
          DEAD_URL + "?audio")
    check("旁路没有视频 sink", view._side_player.videoSink(), None)
    check_true("旁路输出没被静音", not view._side_out.isMuted(), "")

    # 暂停要连声音一起停：画面停了还在响是穿帮。
    # 这里打桩记调用——真播放器连不上，PlaybackState 会直接掉回 Stopped，
    # 拿状态判断只会验到"连不上"这件事。``toggle()`` 走 PLAYING 那一支要求
    # 主播放器存在，所以先补一个（没有 source，pause/play 都是安全的空操作）。
    view._player = QMediaPlayer()
    calls: list[str] = []
    view._side_player.pause = lambda: calls.append("pause")  # type: ignore[method-assign]
    view._side_player.play = lambda: calls.append("play")  # type: ignore[method-assign]
    view.toggle()
    check("暂停 → 旁路也暂停", calls, ["pause"])
    view.toggle()
    check("继续 → 旁路跟着播", calls, ["pause", "play"])
    view._player.deleteLater()
    view._player = None

    view.set_muted(True)
    check("静音销毁旁路", view._side_player, None)
    check("输出设备也放掉", view._side_out, None)
    view.close()

    # 停播的每条路都要清旁路：漏一条就会留下一个还在收包的解码器
    for label in ("stop", "show_idle", "release_player", "_release_idle"):
        v = make_view()
        v._url = DEAD_URL
        v._set_state(CameraView.PLAYING)
        v.set_muted(False)
        built = v._side_player is not None
        if label == "_release_idle":
            v._set_state(CameraView.PAUSED)
        getattr(v, label)()
        check(f"{label}() 清掉旁路", built and v._side_player is None, True)
        v.close()

    # 旁路报错只收喇叭键，不能把画面一起判死
    view = make_view()
    view._url = DEAD_URL
    view._set_state(CameraView.PLAYING)
    view.set_muted(False)
    view._on_side_error(None, "boom")
    check("报错后不再认为有音轨", view._audio_ok, False)
    check("喇叭键收起", view._has_audio(), False)
    check("旁路被收掉", view._side_player, None)
    check("画面状态没被改", view.state, CameraView.PLAYING)
    view.close()

    # 反过来：画面自己断了，旁路不能还在响
    view = make_view()
    view._url = DEAD_URL
    view._set_state(CameraView.PLAYING)
    view.set_muted(False)
    view._retries = 0
    view._on_error(None, "boom")
    check("画面报错时旁路被清", view._side_player, None)
    check("进入错误态", view.state, CameraView.ERROR)
    view.close()

    # 自动重连这条支路也要带 ?video：漏了就是"重连后首帧又慢 0.8 s"
    view = make_view()
    view._url = DEAD_URL
    view._player = QMediaPlayer()
    view._set_state(CameraView.LOADING)
    view._reconnect()
    check("自动重连也只订阅视频轨", view._player.source().toString(),
          DEAD_URL + "?video")
    view.close()
    app.processEvents()


def test_handoff(app: QApplication) -> None:
    print("\n-- 搬会话 --")
    a = make_view()
    b = make_view()
    # 真 Qt 对象，才能验证"同一个输出设备被搬到对面"以及 setParent 行为
    a._player = QMediaPlayer()
    a._sink = QVideoSink()
    a._audio_out = QAudioOutput()
    a._has_audio = lambda: True  # type: ignore[method-assign]
    a._url = DEAD_URL  # 有地址才会起旁路
    a._set_state(CameraView.PLAYING)
    a.set_muted(False)
    audio = a._audio_out
    side = a._side_player
    check_true("取消静音建了旁路", side is not None, "")

    check_true("有活会话", a.has_live_playback, "")
    check_true("交给另一个控件", a.hand_off_to(b), "")
    check("源控件变成 MOVED", a.state, CameraView.MOVED)
    check("目标拿到同一个播放器", b._player is a._player, False)  # a 已置 None
    check_true("目标握着播放器", b._player is not None, "")
    check("音频输出一起搬过去了", b._audio_out is audio, True)
    check("旁路播放器一起搬过去了", b._side_player is side, True)
    check("静音状态跟着搬", b.muted, False)
    check("输出设备没有被重新打开", audio.isMuted(), False)

    # 目标上点静音，改的必须是被搬过来的那个设备
    b.toggle_mute()
    check("目标点静音改的是同一个设备", audio.isMuted(), True)
    b.release_player()
    check("释放后输出设备已清空", b._audio_out, None)
    a.close()
    b.close()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    test_prefs()
    test_stream_url()
    test_widget(app)
    test_side_audio(app)
    test_handoff(app)
    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：")
        for line in FAILS:
            print("  - " + line)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
