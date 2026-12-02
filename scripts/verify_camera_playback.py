# SPDX-License-Identifier: GPL-3.0-or-later
"""验证存储卡回放的程序侧接线（不碰真机、不占观看位）。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_camera_playback.py``

覆盖这几件事：
1. ``_playback_url`` 把同一路直播源换成 ``xiaomipvr://``，参数插在 ``?`` 之后，
   远程源（127.0.0.1 relay）也照样能换。
2. ``set_source(playback=...)`` 真的把回放地址 PUT 出去，而 ``set_live`` 换回来。
3. ``records`` 解析索引、``jump_playback`` 在没有回放流时返回 False（不抛）。
4. ``playback_state`` 的三种答案：服务没起来是 ``idle``（不是"不支持"），
   404 是 ``no`` 且按构建缓存，200 是 ``yes``，探测超时回到 ``idle`` 不缓存。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = Path(tempfile.mkdtemp(prefix="mihome-playback-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP / "data")

from mihome.core.camera import (  # noqa: E402
    CameraError,
    CameraSource,
    Go2rtcRuntime,
    RecordSegment,
    explain_stream_error,
    retryable,
)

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


class FakeProc:
    def poll(self):
        return None


def new_runtime() -> Go2rtcRuntime:
    rt = Go2rtcRuntime(Path("go2rtc.exe"), "1000", "token")
    rt.api_port = 1984
    rt.rtsp_port = 8554
    rt._proc = FakeProc()  # running == True
    return rt


def main() -> int:
    rt = new_runtime()
    # 2026-12-02 起只走远程中继：源一律带 relay 的 host/port
    lan = CameraSource(
        did="111",
        model="chuangmi.camera.069a01",
        localip="192.0.2.9",
        remote=True,
        host="127.0.0.1",
        port=32000,
    )
    remote = CameraSource(
        did="222",
        model="chuangmi.camera.069a01",
        localip="192.0.2.9",
        remote=True,
        host="127.0.0.1",
        port=32110,
    )

    # 1. URL 拼接
    url = rt._playback_url(lan, 1796212649, 60)
    check("回放 scheme", url.startswith("xiaomipvr://"), url)
    check("did", "did=111" in url, url)
    check("start", "start=1796212649" in url, url)
    check("duration", "duration=60" in url, url)
    check("单问号", url.count("?") == 1, url)
    check("不带 xiaomi://", "xiaomi://" not in url, url)
    check("指向 relay 端口", "@127.0.0.1:32000" in url, url)

    rurl = rt._playback_url(remote, 1796212649, 30)
    check("remote host", "127.0.0.1:32110" in rurl, rurl)
    check("remote transport", "transport=udp" in rurl, rurl)
    check("remote start", "start=1796212649&duration=30" in rurl, rurl)

    # 2. set_source 真的换了源
    calls: list[tuple[str, dict]] = []

    def fake_api(method: str, **params: str) -> int:
        calls.append((method, params))
        return 200

    rt._api = fake_api  # type: ignore[method-assign]
    rt._sources["111"] = lan
    rt.set_source(lan, playback=(1796212649, 60))
    puts = [p for m, p in calls if m == "PUT"]
    check("set_source 有 PUT", len(puts) == 1, str(calls))
    check("set_source 用回放地址", puts and puts[-1]["src"].startswith("xiaomipvr://"), str(puts))

    calls.clear()
    rt._live.add("cam_111")  # 第二次要先 DELETE
    rt.set_source(lan, playback=(1796212709, 30))
    check("换段先 DELETE", calls[0][0] == "DELETE", str(calls))
    check("换段再 PUT", calls[-1][0] == "PUT", str(calls))
    check("换段新起点", "start=1796212709" in calls[-1][1]["src"], str(calls))

    calls.clear()
    rt.set_live("111")
    check("set_live 回到 xiaomi://", calls[-1][1]["src"].startswith("xiaomi://"), str(calls))

    # 3. records 解析
    rt._call = lambda method, path, **kw: {  # type: ignore[method-assign]
        "ok": True,
        "records": [
            {"start": 1796212649, "duration": 60, "event": True},
            {"start": 1796212709, "duration": 30, "event": False},
            {"bad": 1},
        ],
    }
    recs = rt.records("111")
    check("records 条数", len(recs) == 2, str(recs))
    check("records 事件位", recs[0].event and not recs[1].event, str(recs))
    check("records end", recs[1].end == 1796212739, str(recs[1]))

    rt._call = lambda method, path, **kw: {"ok": False, "error": "no card"}  # type: ignore[method-assign]
    try:
        rt.records("111")
        check("records 失败要抛", False)
    except CameraError as exc:
        check("records 失败要抛", True)
        check("没卡照原话说", "no card" in str(exc) and exc.kind == "go2rtc", str(exc))

    # 设备在这段时间一个字都没回：Go 侧原话是 ``read udp [::]:65126: i/o timeout``，
    # 这句既看不出原因也给不出下一步，换成"设备没有响应"并标成可重试。
    rt._call = lambda method, path, **kw: {  # type: ignore[method-assign]
        "ok": False, "error": "read udp [::]:65126: i/o timeout"
    }
    try:
        rt.records("111")
        check("超时要抛", False)
    except CameraError as exc:
        check("超时说人话", "设备没有响应" in str(exc), str(exc))
        check("超时可重试", exc.kind == "device_timeout" and retryable(exc), exc.kind)

    # 3.5 go2rtc 侧的真原因：RTSP 只会回 404，原因只写在它自己的日志里
    import tempfile as _tempfile
    from datetime import datetime as _dt
    from pathlib import Path as _Path

    _log = _Path(_tempfile.mkdtemp()) / "go2rtc.log"
    _stamp = _dt.now().strftime("%H:%M:%S.%f")[:-3]
    _log.write_text(
        f'{_stamp} WRN [rtsp] error="streams: 401 Unauthorized" stream=cam_111\n'
        f'{_stamp} WRN [rtsp] error="streams: miss: read udp [::]:1: i/o timeout" stream=cam_999\n',
        encoding="utf-8",
    )
    rt._log_path = _log
    _raw = rt.last_stream_error("111")
    check("读到 go2rtc 侧原因", _raw == "streams: 401 Unauthorized", _raw)
    check("换票失败说人话", "授权" in explain_stream_error(_raw), explain_stream_error(_raw))
    check("别的流不串", rt.last_stream_error("222") == "", rt.last_stream_error("222"))
    check(
        "握手超时说人话",
        "没应答" in explain_stream_error(rt.last_stream_error("999")),
        explain_stream_error(rt.last_stream_error("999")),
    )

    # 4. jump_playback：接口不通时返回 False，不抛
    def boom(method: str, path: str, **kw):
        raise OSError("connection refused")

    rt._call = boom  # type: ignore[method-assign]
    check("jump 失败返回 False", rt.jump_playback("111", 1796212649, 60) is False)

    rt._call = lambda method, path, **kw: {"ok": True}  # type: ignore[method-assign]
    check("jump 成功返回 True", rt.jump_playback("111", 1796212649, 60) is True)

    # 5. RecordSegment 边界
    check("end 计算", RecordSegment(100, 61).end == 161)
    check("默认非事件", RecordSegment(100, 60).event is False)

    # 6. playback_state 三态：没起来 ≠ 不支持（2026-12-02 真机踩到过——
    #    旧组件装着的机器上提示是对的，但服务没起来时也会给同一句话，
    #    把人引到"重装组件"上去）
    from mihome.core import camera as cam

    svc = cam.CameraService()
    check("没起服务 = idle", svc.playback_state() == "idle")
    check("idle 不算支持", svc.playback_supported() is False)

    real_urlopen = cam.urllib.request.urlopen

    def fake_404(url, timeout=None):
        raise cam.urllib.error.HTTPError(url, 404, "not found", None, None)

    def fake_ok(url, timeout=None):
        class _R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"ok":false,"error":"unknown stream"}'

        return _R()

    try:
        svc._runtime = new_runtime()
        cam.urllib.request.urlopen = fake_404  # type: ignore[assignment]
        check("404 = no（官方构建）", svc.playback_state() == "no")
        cam.urllib.request.urlopen = fake_ok  # type: ignore[assignment]
        check("no 按构建缓存", svc.playback_state() == "no")

        svc2 = cam.CameraService()
        svc2._runtime = new_runtime()
        check("200 = yes（带补丁）", svc2.playback_state() == "yes")
        check("yes → playback_supported", svc2.playback_supported() is True)

        def fake_timeout(url, timeout=None):
            raise TimeoutError("timed out")

        svc3 = cam.CameraService()
        svc3._runtime = new_runtime()
        cam.urllib.request.urlopen = fake_timeout  # type: ignore[assignment]
        check("探测超时 = idle", svc3.playback_state() == "idle")
        cam.urllib.request.urlopen = fake_ok  # type: ignore[assignment]
        check("超时不缓存，回头再问就 yes", svc3.playback_state() == "yes")
    finally:
        cam.urllib.request.urlopen = real_urlopen  # type: ignore[assignment]

    # 7. 读索引前让出直播：设备同一时刻只认一条 MISS 会话。有人在看这一路时
    #    要先掐掉生产者（否则索引请求石沉大海，20 秒零响应），没人看就别乱动。
    svc4 = cam.CameraService()
    rt4 = new_runtime()
    events: list[tuple] = []
    rt4.has_stream = lambda did: True  # type: ignore[method-assign]
    rt4.consumers_of = lambda did: 1  # type: ignore[method-assign]
    rt4.detach = lambda did: events.append(("detach", did))  # type: ignore[method-assign]
    rt4.records = lambda did: [RecordSegment(100, 60)]  # type: ignore[method-assign]
    svc4._runtime = rt4
    svc4.records("111")
    check("读索引前先让出直播", events == [("detach", "111")], str(events))

    # 没消费者也要让出：只按"有没有消费者"判断会漏掉"刚停画面、producer 还挂着"
    # 的那几秒，设备那边 MISS 会话还在，索引请求照样石沉大海（2026-12-02 真机）。
    events.clear()
    rt4.consumers_of = lambda did: 0  # type: ignore[method-assign]
    svc4.records("111")
    check("没消费者也让出一次", events == [("detach", "111")], str(events))

    # 8. 读索引前把流重新铺回去。真机上的 "unknown stream: cam_<did>" 就是这么来的：
    #    关详情页画面时 release 会把走远程那台的流删掉（连 relay 一起关），
    #    窗口再去读索引，go2rtc 里已经没这条流了。
    class FakeNode:
        did = "111"
        model = "chuangmi.camera.069a01"
        name = "测试摄像头"
        online = True
        localip = "192.0.2.9"

    svc5 = cam.CameraService()
    rt5 = new_runtime()
    rt5._api = lambda method, **params: 200  # type: ignore[method-assign]
    svc5._runtime = rt5
    steps: list[tuple] = []
    svc5.open = (  # type: ignore[method-assign]
        lambda client, node, *, playback=None, guard=None:
        steps.append(("open", playback)) or "rtsp://127.0.0.1:8554/cam_111"
    )

    rt5._live.add("cam_111")
    svc5.prepare_index(None, FakeNode())
    check("流已在就什么都不动", steps == [], str(steps))

    rt5._sources["111"] = lan
    rt5._live.discard("cam_111")
    steps.clear()
    svc5.prepare_index(None, FakeNode())
    check("流被删了就重铺一次", steps == [("open", None)], str(steps))

    # 正在放回放时重读列表：源是 xiaomipvr，得先换回直播源
    rt5._live.add("cam_111")
    rt5._pvr.add("cam_111")
    steps.clear()
    svc5.prepare_index(None, FakeNode())
    check("回放源换回直播源", steps == [("open", None)], str(steps))

    rt5._pvr.discard("cam_111")
    rt5._live.discard("cam_111")
    try:
        svc5.records("111")
        check("没流时不去问设备", False)
    except CameraError as exc:
        check("没流时给可操作的话", "重新打开画面" in str(exc), str(exc))

    # 回放标记跟着换源 / 删流走，不然读索引会一直以为在放回放
    rt5._pvr.add("cam_111")
    rt5._live.add("cam_111")
    check("认得回放源", rt5.is_playback("111") is True)
    rt5.set_source(lan)
    check("换回直播就清标记", rt5.is_playback("111") is False)
    rt5._pvr.add("cam_111")
    rt5.drop_source("111")
    check("删流就清标记", rt5.is_playback("111") is False)

    print(f"\n{OK} OK / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
