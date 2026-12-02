# SPDX-License-Identifier: GPL-3.0-or-later
"""验证存储卡回放的程序侧接线（不碰真机、不占观看位）。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_camera_playback.py``

覆盖三件事：
1. ``_playback_url`` 把同一路直播源换成 ``xiaomipvr://``，参数插在 ``?`` 之后，
   远程源（127.0.0.1 relay）也照样能换。
2. ``set_source(playback=...)`` 真的把回放地址 PUT 出去，而 ``set_live`` 换回来。
3. ``records`` 解析索引、``jump_playback`` 在没有回放流时返回 False（不抛）。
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
    lan = CameraSource(did="111", model="chuangmi.camera.069a01", localip="192.0.2.9")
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
    check("lan scheme", url.startswith("xiaomipvr://"), url)
    check("lan did", "did=111" in url, url)
    check("lan start", "start=1796212649" in url, url)
    check("lan duration", "duration=60" in url, url)
    check("lan 单问号", url.count("?") == 1, url)
    check("lan 不带 xiaomi://", "xiaomi://" not in url, url)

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
    except CameraError:
        check("records 失败要抛", True)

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

    print(f"\n{OK} OK / {FAIL} FAIL")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
