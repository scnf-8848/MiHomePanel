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

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core.camera import CameraError, RecordSegment  # noqa: E402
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

    def __init__(self, fail_first: int = 0) -> None:
        self.calls: list[tuple] = []
        #: 前 N 次 records() 抛"设备没响应"（模拟远程握手的偶发超时）
        self.fail_first = fail_first
        self._records_failed = 0
        #: 这一路当前是不是回放源（`is_playback` 的假实现）
        self.playback_source = False
        #: 当前组件支不支持段内 offset（`seek_supported` 的假实现）
        self.seek_cap = True
        #: `last_stream_error` 要回的话（空串 = 没读到原因）
        self.stream_error = ""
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

    def prepare_index(self, client, node):
        self.calls.append(("prepare_index",))

    def is_playback(self, did):
        #: 由测试按需设置：这一路现在是不是回放源
        return self.playback_source

    def lane(self, did):
        self.calls.append(("lane", did))
        return False

    def records(self, did):
        self.calls.append(("records", did))
        if self._records_failed < self.fail_first:
            self._records_failed += 1
            raise CameraError("设备没有响应（可能刚断开上一路画面）", "device_timeout")
        return list(self._records)

    def release(self, did=""):
        self.calls.append(("release", did))

    def reset_relay(self, did=""):
        self.calls.append(("reset_relay", did))

    def last_stream_error(self, did):
        #: go2rtc 侧最近一次失败原因（空串 = 没读到）
        self.calls.append(("last_stream_error", did))
        return self.stream_error

    def tail_go2rtc(self, lines=8):
        return ""

    def open(self, client, node, *, playback=None, guard=None):
        self.calls.append(("open", playback))
        return "rtsp://127.0.0.1:8554/cam_111"

    def jump_playback(self, did, start, duration, offset=0, *, timeout=3.0):
        #: 热跳在后台线程发，`timeout` 由窗口传（3 秒判死，见 _JUMP_TIMEOUT）
        self.calls.append(("jump", start, duration, offset))
        return True

    def seek_supported(self, did):
        self.calls.append(("seek_supported", did))
        return self.seek_cap

    def set_live(self, did):
        self.calls.append(("set_live", did))

    def leave_playback(self, did):
        #: 回放窗口关闭：拆掉回放遗留的 relay（详情页随后 open 用新隧道起直播）
        self.calls.append(("leave_playback", did))
        return True

    def yield_device(self, did):
        #: 打开回放时详情页在播：先把那边的流和 relay 收掉再读索引
        self.calls.append(("yield_device", did))
        return True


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
            # 真 ``play()`` 会把声音开关**重置成默认静音**（``camera_view._MUTED_DEFAULT``）：
            # 这里必须照抄，否则"换段之后开关还在不在"根本测不出来。
            win._view._muted = True
            # 假播放器不会真的换状态；手动置成"在播"，第二段才会走热跳分支
            win._view._state = pw.CameraView.PLAYING

        win._view.play = fake_play  # type: ignore[method-assign]
        # 真机上换新会话要给设备 1.5 秒释放会话（见 _RELEASE_WAIT 的探针数据），
        # 测试里不占真实时间；帧活动时间戳同理，真机由 _tick_frames 每 400 ms 刷。
        win._RELEASE_WAIT = 0.05

        def feed() -> None:
            """模拟"设备还在推"：真机由 ``_tick_frames`` 做这件事。"""
            win._last_frame_at = time.monotonic()
            win._last_frames = win._view.frames

        # 声音默认静音，而且**不跨窗口继承**：上一场开着声音，新开一场也不该自己响。
        check("新开窗口默认静音", win._view.muted is True, str(win._view.muted))

        # 列表提示必须在**左侧列表区**，不能跑到右侧状态行（2026-12-03 用户要求）。
        # 此刻事件循环还没转过，后台线程即使读完了，`_loaded` 也还是排队状态。
        check("加载提示在列表区",
              win._list_stack.currentWidget() is win._list_tip_page,
              str(win._list_stack.currentWidget()))
        check("列表区显示读取文案", "正在读取录像列表" in win._list_tip.text(),
              win._list_tip.text())
        check("右侧状态行不再承担列表提示", win._status.text() == "", win._status.text())

        pump(app, 1.5)
        tree = win._tree
        check("读到索引", ("records", "111") in service.calls, str(service.calls))
        # 流可能已经被 release 摘掉了（远程还会连 relay 一起关），读索引前必须重铺一遍
        at = next(i for i, c in enumerate(service.calls) if c[0] == "records")
        check(
            "先铺源再读索引",
            any(c[0] == "prepare_index" for c in service.calls[:at]),
            str(service.calls),
        )
        # 读完索引必须立刻换隧道（2026-12-02 真机）：读索引用的是 relay 上的一条
        # UDP 会话，补丁里的 Records 结束只关 socket、不发 MSG_CLOSE，而 relay 只有
        # 一个"回给谁"的槽位——复用这条隧道起回放时 go2rtc 的 Dial 永远等不到回包，
        # DESCRIBE 15 秒都不返回。实测换隧道后 0.78 秒就 200 OK。
        after = service.calls[at + 1:]
        check(
            "读完索引就换隧道",
            bool(after) and after[0][0] == "reset_relay",
            str(after[:3]),
        )
        check("天节点 2 个", tree.topLevelItemCount() == 2, str(tree.topLevelItemCount()))
        check("不画 Qt 自带分支箭头", not tree.rootIsDecorated())
        check("双击不自动展开（整行点击才是开关）", not tree.expandsOnDoubleClick())

        day0 = tree.topLevelItem(0)
        check("天节点带收起箭头", day0.text(0).startswith(pw._ARROW_SHUT), day0.text(0))
        # 点整行展开：真机上就是这样用的（没有分支箭头可点）
        win._on_item_clicked(day0, 0)
        pump(app, 0.2)
        check("点一行就展开", day0.isExpanded() and day0.childCount() >= 1, str(day0.isExpanded()))
        check("展开后箭头朝下", day0.text(0).startswith(pw._ARROW_OPEN), day0.text(0))
        win._on_item_clicked(day0, 0)
        pump(app, 0.1)
        check("再点一行就收起", not day0.isExpanded())
        check("收起后箭头复位", day0.text(0).startswith(pw._ARROW_SHUT), day0.text(0))
        day0.setExpanded(True)
        pump(app, 0.2)
        check("展开出小时节点", day0.childCount() >= 1, str(day0.childCount()))
        check("小时节点也带箭头", day0.child(0).text(0).startswith(pw._ARROW_SHUT),
              day0.child(0).text(0))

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
            # open(playback) 之后 go2rtc 里这一路就是回放源；热跳的前提之一
            service.playback_source = True

            if len(seg_items) > 1:
                feed()  # 设备还在推（帧在涨）→ 可以热跳
                win._on_item_clicked(seg_items[1], 0)
                pump(app, 0.3)
                check(
                    "已在播时走热跳",
                    any(c[0] == "jump" for c in service.calls),
                    str(service.calls),
                )

            # **热跳不能占主线程**：它是 HTTP 请求，producer 卡在 read udp 时
            # 要排在后面等。以前在主线程同步调、超时 45 秒，真机上界面冻了 71 秒
            # （2026-12-07）。现在 _play 只起线程，必须立刻返回。
            original_jump = service.jump_playback

            def _slow_jump(*args, **kwargs):
                time.sleep(1.0)
                return True

            service.jump_playback = _slow_jump
            win._last_play_at = 0.0
            feed()
            started = time.monotonic()
            win._play(service._records[2])
            spent = time.monotonic() - started
            check("热跳不占主线程", spent < 0.2, f"{spent:.2f}s")
            pump(app, 1.3)
            service.jump_playback = original_jump
            win._switch_pending = False
            win._frame_watch.stop()

            # 播放器还没到 PLAYING（卡在 LOADING / 报过错）但 producer 已经是回放源：
            # 仍然要先热跳。走 open() 就是 DELETE+PUT 重起一条 MISS 会话，而设备
            # 只认一条，新那条会一直卡在初连——真机上就是"回放一直在加载"。
            service.playback_source = True
            win._view._state = pw.CameraView.LOADING
            feed()
            jumps = len([c for c in service.calls if c[0] == "jump"])
            opens = len([c for c in service.calls if c[0] == "open"])
            third = (seg_items[2].data(0, pw.SEG_ROLE) or {}).get("value") or win._current
            win._play(third)
            pump(app, 0.2)
            check("加载中也优先热跳",
                  len([c for c in service.calls if c[0] == "jump"]) == jumps + 1,
                  str(service.calls))
            check("加载中不走 open", len([c for c in service.calls if c[0] == "open"]) == opens,
                  str(service.calls))

            # 用户暂停后点另一段：热跳只换 producer，必须主动 play() 并收回
            # LOADING；否则播放键和"正在切换"叠在一起，新帧也不会被消费。
            win._view._state = pw.CameraView.PAUSED
            jumps = len([c for c in service.calls if c[0] == "jump"])
            feed()
            # 隔了一段时间再点（同段 0.35 秒内连点会被去抖吞掉，见下一条）
            win._last_play_at = 0.0
            win._play(third)
            pump(app, 0.4)
            check(
                "暂停后换段仍热跳",
                len([c for c in service.calls if c[0] == "jump"]) == jumps + 1,
                str(service.calls),
            )
            check("暂停后换段自动恢复",
                win._view.state == pw.CameraView.LOADING,
                win._view.state,
            )
            # 声音开关在段中换段本来就保住（热跳不经过 ``play()``）——立一条基线，
            # 免得以后改写法把它一起弄丢（2026-12-08 用户反馈前后两半不一致）。
            win._view._muted = False
            jumps = len([c for c in service.calls if c[0] == "jump"])
            win._last_play_at = 0.0
            win._play(third)
            pump(app, 0.3)
            check(
                "段中热跳保住声音开关",
                len([c for c in service.calls if c[0] == "jump"]) == jumps + 1
                and win._view.muted is False,
                f"jumps={len([c for c in service.calls if c[0] == 'jump'])} muted={win._view.muted}",
            )
            win._view._muted = True
            # 同段连点（点了没反应又点一下）0.35 秒内只认一次：反复热跳会把设备
            # 那条会话打崩，真机上打出过 auth: failed code=3。
            jumps = len([c for c in service.calls if c[0] == "jump"])
            win._last_play_at = time.monotonic()
            win._play(third)
            pump(app, 0.3)
            check("同段连点不会重复热跳",
                len([c for c in service.calls if c[0] == "jump"]) == jumps,
                str(service.calls))

            # **段尾之后必须换新会话**：设备按 duration 停推之后，热跳接口照样回
            # ok、但一帧都不来（2026-12-08 探针：段尾后热跳 6 秒 0 帧，段中 93 帧）。
            # 判据是"帧数不再涨"，这里把时间戳退到 3 秒前模拟段尾。
            win._last_frame_at = time.monotonic() - 3.0
            jumps = len([c for c in service.calls if c[0] == "jump"])
            resets = len([c for c in service.calls if c[0] == "reset_relay"])
            opens = len([c for c in service.calls if c[0] == "open"])
            win._last_play_at = 0.0
            win._play(service._records[1])
            pump(app, 0.8)
            check("段尾后不再热跳",
                  len([c for c in service.calls if c[0] == "jump"]) == jumps,
                  str(service.calls))
            check("段尾后换新会话（reset + open）",
                  len([c for c in service.calls if c[0] == "reset_relay"]) > resets
                  and len([c for c in service.calls if c[0] == "open"]) > opens,
                  str(service.calls))
            feed()
            win._frame_watch.stop()
            service.playback_source = False

            # **段尾止损**：真实路径是心跳先发现停推（不是等用户点了下一段才发现）。
            # 止损把"换隧道 + 等设备放会话"挪到点击之前，点下一段时直接铺源。
            segs_now = service._records
            win._current = segs_now[0]
            win._seg_base = 0
            win._played_ok = True
            win._tail_prep = False
            win._tunnel_ready = False
            win._stall_ticks = 3
            win._last_frame_at = time.monotonic() - 3.0
            win._view._state = pw.CameraView.PLAYING
            service.playback_source = True
            win._view.position = lambda: 60_000  # type: ignore[method-assign]
            resets = len([c for c in service.calls if c[0] == "reset_relay"])
            # 用户在段尾之前已经把声音打开了：开关不能因为"这一段播完"被拨回去
            win._view._muted = False
            win._on_segment_ended()
            check("段尾止损自己开一轮", win._tail_prep, str(win._tail_prep))
            check(
                "止损拆播放器不动声音开关",
                win._view.muted is False,
                str(win._view.muted),
            )
            # 止损拆流会让播放器报错（旧会话断开）：那是预期的，不该弹重试、
            # 也不该自动重开。**要在预拉起来之前注入**——之后的 ERROR 属于预拉
            # 那条会话，处理方式不一样（见下面"预拉会话断开"）。
            opens = len([c for c in service.calls if c[0] == "open"])
            win._retry.hide()
            win._on_view_state(pw.CameraView.ERROR)
            pump(app, 0.2)
            check(
                "止损中报错不重开",
                len([c for c in service.calls if c[0] == "open"]) == opens
                and win._retry.isHidden(),
                str(service.calls),
            )
            pump(app, 0.6)
            check(
                "止损真的换了隧道",
                len([c for c in service.calls if c[0] == "reset_relay"]) == resets + 1,
                str(service.calls),
            )
            # **预拉下一段**：段尾之后换段只能换新会话，那 3 秒挪到这里先付掉
            opens = [c for c in service.calls if c[0] == "open"]
            check(
                "段尾止损顺手预拉下一段",
                any(c[1] == (segs_now[1].start, segs_now[1].duration) for c in opens),
                str(opens[-3:]),
            )
            check("预拉的会话已经拉起", win._prefetching, str(win._prefetching))
            check(
                "刚落下源还不许热跳（等首帧）",
                not win._prefetch_ok,
                str(win._prefetch_ok),
            )
            # 模拟预拉那一路出首帧：心跳看到帧数变了才允许热跳。
            win._view._frames += 3
            win._tick_frames()
            check("预拉出首帧后才允许热跳", win._prefetch_ok, str(win._prefetch_ok))
            check(
                "预拉时界面被占位页盖住",
                win._stack.currentWidget() is win._placeholder,
                str(win._stack.currentWidget()),
            )
            check(
                "预拉不被当成用户在看的那一段",
                win._current is segs_now[0],
                str(win._current.start if win._current else None),
            )
            # 预拉那路会不停发 PLAYING / progress：这些事件不能去改"用户在看的那段"
            # 的状态行与进度条，否则界面会显示下一段正在播、进度条自己跑。
            status_before = win._status.text()
            win._seg_base = 0
            win._view.position = lambda: 5_000  # type: ignore[method-assign]
            win._on_view_state(pw.CameraView.PLAYING)
            win._on_progress(5_000, 60_000)
            check(
                "预拉的状态与进度不碰当前段",
                win._status.text() == status_before and win._prog.value() == 0,
                f"{win._status.text()!r} value={win._prog.value()}",
            )
            # 点下一段：预拉那条会话直接热跳，既不换隧道也不开新会话。
            resets = len([c for c in service.calls if c[0] == "reset_relay"])
            jumps = len([c for c in service.calls if c[0] == "jump"])
            opened = len([c for c in service.calls if c[0] == "open"])
            win._last_play_at = 0.0
            win._play(segs_now[1])
            pump(app, 0.6)
            check(
                "止损后点下一段走热跳",
                len([c for c in service.calls if c[0] == "jump"]) == jumps + 1,
                str(service.calls[-3:]),
            )
            check(
                "止损后点下一段不再换隧道",
                len([c for c in service.calls if c[0] == "reset_relay"]) == resets,
                str(service.calls[-4:]),
            )
            check(
                "止损后点下一段不再开新会话",
                len([c for c in service.calls if c[0] == "open"]) == opened,
                str(service.calls[-4:]),
            )
            check(
                "热跳受理后画面切回播放器",
                win._stack.currentWidget() is win._view,
                str(win._stack.currentWidget()),
            )
            check(
                "预拉用掉之后标记清掉",
                not win._prefetch_ok and not win._prefetch_ttl.isActive(),
                str(win._prefetch_ok),
            )
            # ``play()`` 会把开关重置成默认静音（预拉那次就是这么静下来的），
            # 热跳接住之后必须按用户意愿接回来——这正是用户报的"又变禁音"。
            check(
                "段尾后点下一段保住声音开关",
                win._view.muted is False,
                str(win._view.muted),
            )
            win._view._muted = True
            # 预拉的三条边界：没人用要拆、铺源失败只当没预拉、预拉那段自己播完
            # 不能当成"用户这一段播完了"（否则会反复触发止损、反复打设备）。
            win._current = segs_now[0]
            win._played_ok = True
            win._prefetch_seg = segs_now[1]
            win._on_prefetched(win._token, "rtsp://127.0.0.1:8554/cam_111", "")
            check("预拉能直接铺源", win._prefetching, str(win._prefetching))
            resets = len([c for c in service.calls if c[0] == "reset_relay"])
            win._on_prefetch_expired()
            pump(app, 0.5)
            check(
                "预拉没人用就拆掉",
                not win._prefetching
                and not win._prefetch_ok
                and len([c for c in service.calls if c[0] == "reset_relay"]) == resets + 1,
                str(service.calls[-3:]),
            )
            win._prefetch_seg = None
            win._on_prefetched(win._token, "", "")
            check("预拉失败不置就绪", not win._prefetching, str(win._prefetching))
            # 预拉刚落源、还没出首帧就点：这时候发热跳会被吞（真机实测 5 秒 0 帧），
            # 所以要等首帧再跳，而不是立刻发。
            win._current = segs_now[0]
            win._played_ok = True
            win._prefetching = True
            win._prefetch_ok = False
            win._prefetch_seg = segs_now[2]
            win._view._state = pw.CameraView.PLAYING
            service.playback_source = True
            win._seg_base = 0
            win._view.position = lambda: 0  # type: ignore[method-assign]
            jumps = len([c for c in service.calls if c[0] == "jump"])
            win._last_play_at = 0.0
            win._play(segs_now[2])
            pump(app, 0.4)
            check(
                "预拉还没出帧就先不发热跳",
                len([c for c in service.calls if c[0] == "jump"]) == jumps,
                str(service.calls[-3:]),
            )
            win._view._frames += 3
            win._tick_frames()
            pump(app, 0.4)
            check(
                "预拉出帧之后才热跳",
                len([c for c in service.calls if c[0] == "jump"]) == jumps + 1,
                str(service.calls[-3:]),
            )
            win._prefetching = False
            win._prefetch_ok = False
            win._prefetch_seg = None
            win._tail_prep = False

            # —— 2026-12-08 真机 02:41:53 那次的三个坑，都是"点了转 7–18 秒"的来源。
            # ① 帧计数器归零不是"出了新帧"：``release_player()` / ``play()`` 都会清零，
            #    用 ``!=`` 判就会把"最后出帧时刻"刷成现在，``_stalled()`` 立刻变 False。
            win._last_frames = 40
            win._last_frame_at = time.monotonic() - 5.0
            at_before = win._last_frame_at
            win._view._frames = 0
            win._prefetching = True
            win._switch_pending = False
            win._tick_frames()
            check(
                "帧计数归零不刷新最后出帧时刻",
                win._last_frame_at == at_before and not win._prefetch_ok,
                f"moved={win._last_frame_at != at_before} ok={win._prefetch_ok}",
            )
            check(
                "帧计数归零仍算停推",
                win._stalled(),
                f"last_frames={win._last_frames}",
            )
            win._prefetching = False

            # ② 止损窗口里点击：绝不热跳。那一刻会话已被 ``release_player`` 销毁，
            #    热跳只会排到不存在的 producer 上，等 3 秒超时再落回重开。
            win._tail_prep = True
            win._tunnel_ready = False
            win._view._frames = 40
            win._last_frames = 40
            # 真机那次就是这里出的问题：``release_player()`` 把帧计数清零，旧代码
            # 当成"出了新帧"，把最后出帧时刻刷成**现在**，于是 ``_stalled()`` 变
            # False，点击被判成"还在播"→ 去热跳一条已经拆掉的会话。
            win._last_frame_at = time.monotonic()
            win._switch_pending = False
            jumps = len([c for c in service.calls if c[0] == "jump"])
            opens = len([c for c in service.calls if c[0] == "open"])
            win._current = segs_now[0]
            win._last_play_at = 0.0
            win._play(segs_now[1])
            pump(app, 0.4)
            check(
                "止损窗口里点击不热跳",
                len([c for c in service.calls if c[0] == "jump"]) == jumps,
                str(service.calls[-3:]),
            )
            check(
                "止损窗口里点击先等后台收尾",
                len([c for c in service.calls if c[0] == "open"]) == opens,
                str(service.calls[-3:]),
            )
            win._tail_prep = False

            # ③ 预拉一直不出首帧：丢弃它，别让用户点击时先白等 3 秒再撞一次失败。
            win._prefetching = True
            win._prefetch_ok = False
            win._on_prefetch_stalled()
            check(
                "预拉一直没首帧就丢弃",
                not win._prefetching and not win._tail_prep and not win._prefetch_ok,
                f"prefetching={win._prefetching} tail={win._tail_prep}",
            )
            win._prefetch_seg = segs_now[1]
            win._on_prefetched(win._token, "rtsp://127.0.0.1:8554/cam_111", "")
            tail_before = win._tail_prep
            win._on_finished()
            check(
                "预拉那段播完不触发止损",
                not win._prefetch_ok and win._tail_prep == tail_before,
                f"prefetch={win._prefetch_ok} tail={win._tail_prep}",
            )
            feed()
            win._frame_watch.stop()
            service.playback_source = False

            # 刚读完索引就点段：先等一下再拨。这段等待已经从 1.5 秒压到 0.4 秒
            # ——读索引结束时 `_load_worker` 已经换过隧道（读完索引就 reset），
            # 设备侧那条会话被 MSG_CLOSE 放掉了，不需要再靠超时硬等。
            win._loaded_at = time.monotonic()
            opens = len([c for c in service.calls if c[0] == "open"])
            win._view._state = pw.CameraView.IDLE
            win._play(service._records[2])
            pump(app, 0.15)
            check("刚读完索引先等一下",
                  len([c for c in service.calls if c[0] == "open"]) == opens,
                  str(service.calls))
            pump(app, 0.5)
            check("等够了才拨号",
                  len([c for c in service.calls if c[0] == "open"]) == opens + 1,
                  str(service.calls))
            win._loaded_at = 0.0

            # 看门狗：到点还没画面。**额度用完**就明说 + 露出重试（否则加载圈
            # 转一辈子）；还有额度时先换隧道自动重试（下面单独一条）。
            win._current = RecordSegment(1796212649, 60)
            win._view._state = pw.CameraView.LOADING
            win._retry.hide()
            win._open_tries = win._OPEN_ATTEMPTS
            win._played_ok = False
            win._on_frame_timeout()
            check("没画面要说清楚", "没出来" in win._status.text(), win._status.text())
            check("没画面露出重试", not win._retry.isHidden())
            win._view._state = pw.CameraView.PLAYING
            win._on_view_state(pw.CameraView.PLAYING)
            check("出画面后收起重试", win._retry.isHidden())
            check("状态行回到片段时间", "–" in win._status.text(), win._status.text())
            win._view._state = pw.CameraView.ERROR
            win._on_view_state(pw.CameraView.ERROR)
            check(
                "播过再断先自动救一次",
                win._recover_tries == win._RECOVER_ATTEMPTS,
                f"recover={win._recover_tries}",
            )
            win._frame_watch.stop()
            win._recover_tries = win._RECOVER_ATTEMPTS  # 自动救的额度用完
            win._open_tries = win._OPEN_ATTEMPTS        # 重铺源的额度也用完
            win._on_view_state(pw.CameraView.ERROR)
            check("报错也露重试", not win._retry.isHidden())

            # 重试按钮：有当前段就重播这一段，不重读整张索引
            before = len([c for c in service.calls if c[0] == "records"])
            win._on_retry()
            pump(app, 0.5)
            check("重试重播这一段",
                  len([c for c in service.calls if c[0] == "records"]) == before,
                  str(service.calls))

            # 还有额度时看门狗不能只写一行字：go2rtc 在 AddConsumer 里同步拨号
            # 且不设超时，脏隧道上谁都等不到回应——必须换隧道重铺源。
            win._current = RecordSegment(1796212649, 60)
            win._played_ok = False
            win._open_tries = 0
            win._view._state = pw.CameraView.LOADING
            win._on_frame_timeout()
            check("没画面先自动换隧道重试",
                  "重试" in win._status.text(), win._status.text())
            win._current = None  # 撤掉待办，别让延时任务真的重铺源

        # 进度条：总长取索引里的时长（RTSP 的 duration() 是 -1），当前进度要减掉
        # 热跳留的基线——热跳不重连，播放器 position 是整条会话的累计值。
        win._current = RecordSegment(1796212649, 60)
        check("总长来自索引", win._seg_total() == 60000, str(win._seg_total()))

        win._seg_base = 0
        win._view.position = lambda: 30000  # type: ignore[method-assign]
        check("新起一段：进度 30s", win._elapsed() == 30000, str(win._elapsed()))

        win._seg_base = 120000
        win._view.position = lambda: 150000  # type: ignore[method-assign]
        check("热跳后减基线", win._elapsed() == 30000, str(win._elapsed()))

        win._view.position = lambda: 999000  # type: ignore[method-assign]
        check("进度钳在段长内", win._elapsed() == 60000, str(win._elapsed()))

        win._on_progress(0, -1)
        check("进度条露出", not win._prog_row.isHidden())
        check("滑杆量程=段长", win._prog.maximum() == 60000, str(win._prog.maximum()))

        # 拖动：回放流本身不可 seek，走 go2rtc 段内 offset 热跳
        win._seek_cap = True
        win._seek_ok = True
        win._seg_base = 120000
        win._view.position = lambda: 150000  # type: ignore[method-assign]
        before = len([c for c in service.calls if c[0] == "jump"])
        win._prog.setValue(45000)
        win._on_seek_released()
        jumps = [c for c in service.calls if c[0] == "jump"]
        check(
            "段内跳转 offset=45s",
            len(jumps) == before + 1 and jumps[-1][3] == 45,
            str(jumps[-1:]),
        )
        check("跳转后进度对齐", win._elapsed() == 45000, str(win._elapsed()))
        win._seek_check.stop()  # 别让 1.5 秒后的核对恢复状态行

        # 旧组件没有 offset → 滑杆只读，不把"段头重播"当成跳转
        win._seek_ok = True
        win._seek_cap = False
        win._prog.setValue(30000)
        win._on_seek_released()
        check("旧组件拖动只读", not win._seek_ok and not win._prog.isEnabled())
        win._seek_cap = True

        # 点轨道任意位置就直接跳，不用先抓住小圆点
        win._seek_ok = True
        win._prog.setEnabled(True)
        win._seg_base = 0
        win._view.position = lambda: 0  # type: ignore[method-assign]
        win._prog.setValue(0)
        before = len([c for c in service.calls if c[0] == "jump"])
        QTest.mouseClick(win._prog, Qt.LeftButton, pos=win._prog.rect().center())
        jumps = [c for c in service.calls if c[0] == "jump"]
        check(
            "点击轨道直接跳",
            len(jumps) == before + 1 and 20 <= jumps[-1][3] <= 40,
            str(jumps[-1:]),
        )
        win._seek_check.stop()

        check("回放窗口没有独立窗口键", win._view._pop_btn is None)

        win.close()
        pump(app, 0.3)
        check("关窗拆回放隧道", any(c[0] == "leave_playback" for c in service.calls),
              str(service.calls))

        # 卡死复现：列表还在加载时点关闭。``leave_playback`` 要拿取流服务锁，而
        # 那一刻后台的 open() 很可能正握着它做 relay 握手（2–4 秒，不通时 20 秒）。
        # 以前在 closeEvent 里同步调，主线程直接冻住——窗口关不掉、整个程序像
        # 死机，最后只能杀进程（2026-12-02 真机）。
        slow = FakeService()

        def slow_leave(did: str) -> bool:
            time.sleep(1.0)
            slow.calls.append(("leave_playback", did))
            return True

        slow.leave_playback = slow_leave  # type: ignore[method-assign]
        pw.camera_service = lambda: slow  # type: ignore[assignment]
        win3 = pw.PlaybackWindow(
            FakeClient(), FakeNode(), theme.palette_for("light", "light"), accent="#3D7EFF"
        )
        win3._view.play = lambda url: None  # type: ignore[method-assign]
        pump(app, 1.2)
        started = time.monotonic()
        win3.close()
        took = time.monotonic() - started
        check("关窗不等锁（拆隧道甩到后台）", took < 0.5, f"{took:.2f}s")

        # 偶发超时要自动重试：第一次 records() 抛 device_timeout，第二次成功。
        # 重试前必须换一条新 relay（reset_relay：release 只挂闲置 TTL，会把半死的
        # 会话留下来复用，在上面再试一次只会再超时）。
        flaky = FakeService(fail_first=1)
        pw.camera_service = lambda: flaky  # type: ignore[assignment]
        win2 = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                 theme.palette_for("light", "light"), accent="#3D7EFF")
        win2._view.play = lambda url: None  # type: ignore[method-assign]
        pump(app, 3.0)
        tries = [c for c in flaky.calls if c[0] == "records"]
        check("失败后自动重试", len(tries) == 2, str(flaky.calls))
        check("重试前换新 relay", any(c[0] == "reset_relay" for c in flaky.calls),
              str(flaky.calls))
        check("重试成功后列表照常出来", win2._tree.topLevelItemCount() == 2,
              str(win2._tree.topLevelItemCount()))
        check("重试成功后不显示失败", win2._retry.isHidden())
        win2.close()
        pump(app, 0.2)

        # 起播就失败（go2rtc 在 DESCRIBE 里同步拨号，拨不通直接回 404）：要自动
        # 换隧道重铺源，而不是把 404 翻译成"Invalid data found"甩给用户。
        # 重试用完时状态行必须带上 go2rtc 侧的真原因。
        broken = FakeService()
        broken.stream_error = "设备没应答（多半是刚断开上一路画面），点重试"
        pw.camera_service = lambda: broken  # type: ignore[assignment]
        win4 = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                 theme.palette_for("light", "light"), accent="#3D7EFF")
        win4._view.play = lambda url: None  # type: ignore[method-assign]
        win4._RELEASE_WAIT = 0.05  # 真机要给设备 1.5 秒释放会话，测试里不等
        pump(app, 0.5)
        seg = broken._records[0]
        win4._play(seg)
        pump(app, 0.3)
        opens_before = len([c for c in broken.calls if c[0] == "open"])
        # 播放器报"打不开"：本窗口应自己重铺源（不是重连同一个死地址）
        win4._view._state = pw.CameraView.ERROR
        win4._on_view_state(pw.CameraView.ERROR)
        pump(app, 1.9)  # _OPEN_DELAYS 第一档 0.6 s + 换隧道 + 重铺源
        check("起播失败自动重铺源",
              len([c for c in broken.calls if c[0] == "open"]) > opens_before,
              str(broken.calls))
        check("重铺源前换新 relay", any(c[0] == "reset_relay" for c in broken.calls),
              str(broken.calls))
        # 再用完次数：该给结论了（说人话，不是 FFmpeg 原话）
        win4._open_tries = win4._OPEN_ATTEMPTS
        win4._on_view_state(pw.CameraView.ERROR)
        pump(app, 0.2)
        check("重试用完说真原因", "设备没应答" in win4._status.text(), win4._status.text())
        check("重试用完露出重试", not win4._retry.isHidden())
        win4.close()
        pump(app, 0.2)

        # 不可重试的失败（设备离线）不该白白多试两轮
        offline = FakeService()
        offline.prepare_index = lambda client, node: (_ for _ in ()).throw(
            CameraError("设备离线，无法取流", "offline")
        )
        pw.camera_service = lambda: offline  # type: ignore[assignment]
        win3 = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                 theme.palette_for("light", "light"), accent="#3D7EFF")
        pump(app, 1.5)
        check("离线不重试", not [c for c in offline.calls if c[0] == "reset_relay"],
              str(offline.calls))
        check("离线给结论", "设备离线" in win3._list_tip.text(), win3._list_tip.text())
        check("离线失败露出列表重试", not win3._list_retry.isHidden())
        win3.close()
        pump(app, 0.2)

        # 列表读取失败：提示和重试都留在列表区（用上面那个一定失败的离线服务）。
        fail_win = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                     theme.palette_for("light", "light"), accent="#3D7EFF")
        pump(app, 0.5)
        check("读取失败提示在列表区",
              fail_win._list_stack.currentWidget() is fail_win._list_tip_page
              and "读取失败" in fail_win._list_tip.text(),
              fail_win._list_tip.text())
        check("读取失败露出列表重试", not fail_win._list_retry.isHidden())
        fail_win.close()
        pump(app, 0.2)

        # 成功路径：读到索引后切回列表页，段数摘要留在右侧状态行。
        ok = FakeService()
        pw.camera_service = lambda: ok  # type: ignore[assignment]
        ok_win = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                   theme.palette_for("light", "light"), accent="#3D7EFF")
        ok_win._view.play = lambda url: None  # type: ignore[method-assign]
        pump(app, 0.8)
        check("读取成功后切到列表页", ok_win._list_stack.currentWidget() is ok_win._tree,
              str(ok_win._list_stack.currentWidget()))
        check("读取成功后隐藏列表重试", ok_win._list_retry.isHidden())
        check("段数摘要留在状态行", "5 段录像" in ok_win._status.text(), ok_win._status.text())
        ok_win.close()
        pump(app, 0.2)

        # 详情页正在播时打开回放：必须先让出设备（删流 + 关隧道），再读索引，
        # 否则设备只认一条 MISS 会话，列表请求会超时（2026-12-03 真机）。
        take = FakeService()
        pw.camera_service = lambda: take  # type: ignore[assignment]
        take_win = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                     theme.palette_for("light", "light"),
                                     accent="#3D7EFF", takeover=True)
        take_win._view.play = lambda url: None  # type: ignore[method-assign]
        pump(app, 0.8)
        names = [c[0] for c in take.calls]
        check("接手前先让出设备", "yield_device" in names, str(names))
        check("让出设备在读索引之前",
              names.index("yield_device") < names.index("records"), str(names))
        take_win.close()
        pump(app, 0.2)

        # 卡死回归：加载线程还在 records() 里慢慢等，此时关窗必须立刻返回。
        class SlowService(FakeService):
            def records(self, did):
                self.calls.append(("records", did))
                time.sleep(3.0)
                return list(self._records)

        slow_records = SlowService()
        pw.camera_service = lambda: slow_records  # type: ignore[assignment]
        win_slow = pw.PlaybackWindow(FakeClient(), FakeNode(),
                                     theme.palette_for("light", "light"), accent="#3D7EFF")
        win_slow._view.play = lambda url: None  # type: ignore[method-assign]
        pump(app, 0.15)  # 让后台线程进到 records() 的 sleep 里
        started = time.monotonic()
        win_slow.close()
        took = time.monotonic() - started
        check("加载中关窗不卡", took < 1.0, f"{took:.2f}s")
        pump(app, 0.3)

        # ---- 自动连播：段尾前热跳下一段 ---------------------------------
        # 为什么要提前：0x10D 只能在"这一段还在推"时发，段尾一过会话就被设备
        # 作废（实测两次 0 帧）；把 endtime 拉长也没用，设备按段推、段尾就停
        # （probe_seg_cross.py：end=段尾+120s，段尾后 0 帧）。所以判据用
        # _elapsed()，提前量 2200（真机 OSD 时间轴量出来的：丢的内容 = 提前量 -
        # 播放器缓冲 1.5 秒，3000 时实丢 2 秒、2200 时约 1 秒，而小于 1600 会撞上
        # 已停推的会话）。
        # 上一个用例把 camera_service 换成了 SlowService（读索引会卡住），
        # 这里必须换回来，否则 win2 永远拿不到索引。
        pw.camera_service = lambda: service  # type: ignore[assignment]
        win2 = pw.PlaybackWindow(
            FakeClient(), FakeNode(), theme.palette_for("light", "light"), accent="#3D7EFF"
        )

        def fake_play2(url: str) -> None:
            win2._view._muted = True
            win2._view._state = pw.CameraView.PLAYING

        win2._view.play = fake_play2  # type: ignore[method-assign]
        win2._RELEASE_WAIT = 0.05
        pump(app, 1.5)
        service.playback_source = True
        first, second = service._records[0], service._records[1]
        last = max(service._records, key=lambda s: s.start)

        def jumps_now() -> int:
            return len([c for c in service.calls if c[0] == "jump"])

        def arm(seg, elapsed_ms: int) -> int:
            win2._current = seg
            win2._chain_armed = True
            win2._switch_pending = False
            win2._tail_prep = False
            win2._prefetching = False
            win2._view._state = pw.CameraView.PLAYING
            win2._last_frame_at = time.monotonic()
            win2._last_frames = win2._view.frames
            win2._elapsed = lambda: elapsed_ms  # type: ignore[method-assign]
            return jumps_now()

        check(
            "默认开自动连播",
            win2._chain is True and win2._chain_box.isChecked(),
            f"chain={win2._chain} checked={win2._chain_box.isChecked()}",
        )
        check("连播用例拿到索引", len(win2._records) >= 3, str(len(win2._records)))

        base_jumps = arm(first, 58_000)  # 段尾前 2 秒（提前量 2200）
        win2._on_progress(0, 0)
        # 连播一旦发出就停用本段判定，等受理回来（`_on_jumped` 落了 `_seg_base`）
        # 再武装：受理前播放器常会先报一次 PLAYING 把 `_switch_pending` 清掉，而
        # `_seg_base` 还是旧值，那几十毫秒里 `_elapsed` 仍顶着上一段的尾巴。
        check("连播发出后停用本段判定", win2._chain_armed is False, str(win2._chain_armed))
        pump(app, 0.3)
        fired = [c for c in service.calls if c[0] == "jump"][base_jumps:]
        check(
            "段尾前自动跳下一段",
            len(fired) == 1 and fired[0][1] == second.start,
            str(fired),
        )
        check("连播换段更新当前段", win2._current is second, str(win2._current))

        # 中间有空洞（运动检测录像常见）就不接：跳过那段空白会让画面莫名跳时间
        gap_base = arm(second, 59_500)
        win2._on_progress(0, 0)
        pump(app, 0.2)
        check("跨度不连播", jumps_now() == gap_base, str(service.calls[-3:]))

        # 判据必须**接近段尾**才动手：段中就开始跳会把整段内容切成碎片
        mid_base = arm(first, 30_000)
        win2._on_progress(0, 0)
        pump(app, 0.2)
        check("段中不连播", jumps_now() == mid_base, str(service.calls[-3:]))

        # 提前量必须盖住播放器缓冲：`_elapsed` 比设备侧落后 1–1.8 秒，按 1.2 秒发
        # 会撞上已停推的会话（真机 03:31:26：jump=ok、5 秒 4 帧、落回重开断 19 秒）。
        # 这条守的是常量本身——以后有人把它调小，真机上就会重现那次 19 秒。
        check(
            "提前量盖得住播放器缓冲",
            win2._CHAIN_LEAD_MS >= 2000,
            str(win2._CHAIN_LEAD_MS),
        )

        tail_base = arm(last, 29_500)
        win2._on_progress(0, 0)
        pump(app, 0.2)
        check("最后一段不连播", jumps_now() == tail_base, str(service.calls[-3:]))

        # 关掉开关：正在有一段播着，也不许自己跳
        win2._chain_box.setChecked(False)
        off_base = arm(first, 59_500)
        win2._on_progress(0, 0)
        pump(app, 0.2)
        check("关掉开关不连播", jumps_now() == off_base and win2._chain is False,
              f"chain={win2._chain}")

        # 重新打开：连播时列表要跟着滚到下一段（树是惰性填充的，_reveal_seg
        # 要自己把天/小时展开）
        win2._chain_box.setChecked(True)
        on_base = arm(first, 59_500)
        win2._on_progress(0, 0)
        pump(app, 0.3)
        check("重新打开后继续连播", jumps_now() == on_base + 1, str(service.calls[-3:]))
        item = win2._tree.currentItem()
        payload = (item.data(0, pw.SEG_ROLE) or {}) if item is not None else {}
        picked = payload.get("value")
        check(
            "连播时列表跟到下一段",
            getattr(picked, "start", None) == second.start,
            str(getattr(picked, "start", None)),
        )

        # 受理成功之后才复位（_on_jumped 里落基线的那一行旁边）
        win2._chain_armed = False
        win2._on_jumped(win2._token, True)
        check("热跳成功后就绪", win2._chain_armed is True)

        # 基线要落在"画面真的换成新段"那一刻，而不是发出热跳那一刻：热跳只换
        # producer，播放器手上还压着约 1.5 秒旧帧（真机 OSD 时间轴：触发 t=56.8，
        # 画面 t≈58.3 才跳到下一段）。取发跳位置的话，进度条与连播判据都比画面
        # 快 1.5 秒，第二段起每次多丢 1.5 秒画面——用户看到的"将近 5 秒"就是它。
        win2._jump_base = 40_000
        win2._seg_base = 0
        win2._chain_armed = False
        win2._on_jumped(win2._token, True)
        check(
            "热跳基线让开换段延迟",
            win2._seg_base == 40_000 + win2._SWITCH_LAG_MS,
            f"base={win2._seg_base} lag={win2._SWITCH_LAG_MS}",
        )
        # 提前量必须大于换段延迟，否则命令还没到设备就已经停推了（真机 1.2 秒
        # 那次：jump=ok、5 秒 4 帧、落回重开断 19 秒）。
        check(
            "提前量大于换段延迟",
            win2._CHAIN_LEAD_MS > win2._SWITCH_LAG_MS,
            f"lead={win2._CHAIN_LEAD_MS} lag={win2._SWITCH_LAG_MS}",
        )
        win2._frame_watch.stop()
        win2.close()
        pump(app, 0.2)
    finally:
        pw.camera_service = original  # type: ignore[assignment]

    test_release_nonblocking()
    print(f"\n{OK} OK / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


def test_release_nonblocking() -> None:
    """取流服务锁被长耗时操作占着时，``release()`` 不能阻塞调用线程。

    这是“关回放窗口卡死”的真正入口：UI 线程走 ``PlaybackOwnership._release_one``
    同步调用 ``CameraService.release``，而后者以前是 ``with self._lock``。
    """
    import threading

    from mihome.core.camera import CameraService

    svc = CameraService()
    svc._relays["111"] = type("Session", (), {})()
    svc._relay_gen["111"] = 1

    holding = threading.Event()
    let_go = threading.Event()

    def hold() -> None:
        with svc._lock:
            holding.set()
            let_go.wait(5.0)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    holding.wait(2.0)
    started = time.monotonic()
    svc.release("111")
    took = time.monotonic() - started
    check("锁忙时 release 立即返回", took < 0.2, f"{took:.2f}s")

    # 期间用户又重开了这一路：迟到的释放必须作废，不能删掉新流。
    svc._relay_gen["111"] = 2
    let_go.set()
    t.join(2.0)
    time.sleep(0.2)
    check("迟到的释放不删新流", "111" in svc._relays, str(svc._relays))


if __name__ == "__main__":
    raise SystemExit(main())
