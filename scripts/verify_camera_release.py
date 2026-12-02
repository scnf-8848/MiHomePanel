# SPDX-License-Identifier: GPL-3.0-or-later
"""摄像头：关中继之后的流清理 + 单流级增删（全打桩，不碰真摄像头、不起真进程）。

2026-11-29 真机实测的两个问题：

1. 中继一断，go2rtc 里那条源的生产者就废了——它的 CS2 连的是已经关掉的端口，
   而源 URL 一个字没变，下一次取流照样命中"复用现有流"，消费者一个包都收不到。
   监控页"退出再进来"卡在加载中 62.6 s 才出画面就是这么来的。
2. 以前清这条废流是**重启整个进程**（0.85 s）。重启会掐断所有消费者：监控页
   多路同屏时，每新开一路就把已经播着的其它路全踢黑（实测播放器直接
   ``Demuxing failed``，不会自愈）。

现在改成单流级增删（``PUT/DELETE /api/streams``，实测 3–27 ms）。这段逻辑
四条都要卡住：

1. ``release(did)`` 关中继的同时 DELETE 掉这条流，**一次都不重启**；
2. 别的画面在看也照样删自己那条（只影响这一路，不需要"确认没人在看"）；
3. 取址时源没变、但流被删过 → 重新 PUT；换了源 → DELETE+PUT，都不重启；
4. 新增一路也不重启，别的流一个包都不掉。

2026-12-02 起只走远程中继（局域网直连整条删了），所以这里的源一律带
``host/port``；"换源"指中继换了端口。

    .venv\\Scripts\\python.exe -X utf8 scripts\\verify_camera_release.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mihome.core.camera import CameraService, CameraSource, find_binary  # noqa: E402

FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'OK  ' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILED.append(name)


class FakeRuntime:
    """够用的替身：实现 CameraService 用到的那几个成员。

    ``live`` = 这个"进程"里实际登记着的流；``restarts`` 必须一直是 0 —— 新实现
    任何情况下都不许重启进程。
    """

    def __init__(self, sources: list[CameraSource], *, epoch: int = 1, busy: int = 0) -> None:
        self.sources = list(sources)
        self.epoch = epoch
        self.running = True
        self.api_port = 0
        self.user_id = "u"
        self.pass_token = "p"
        self._busy = busy
        self.restarts = 0
        self.live = {f"cam_{s.did}" for s in sources}
        self.puts: list[CameraSource] = []
        self.drops: list[str] = []

    def consumers(self) -> int:
        return self._busy

    def restart(self, sources) -> None:
        self.restarts += 1
        self.sources = list(sources)
        self.epoch += 1

    def stop(self) -> None:
        self.running = False

    def has_stream(self, did: str) -> bool:
        return f"cam_{did}" in self.live

    def is_playback(self, did: str) -> bool:
        return did in getattr(self, "pvr", set())

    def set_source(self, src: CameraSource, *, playback: tuple[int, int] | None = None) -> str:
        self.puts.append(src)
        self.playbacks = [*getattr(self, "playbacks", []), playback]
        self.sources = [s for s in self.sources if s.did != src.did]
        self.sources.append(src)
        self.live.add(f"cam_{src.did}")
        return self.url(src.did)

    def drop_source(self, did: str) -> None:
        self.drops.append(did)
        self.live.discard(f"cam_{did}")

    def url(self, did: str) -> str:
        return f"rtsp://127.0.0.1:8554/cam_{did}"


class FakeSession:
    usable = True

    def __init__(self, port: int = 32108) -> None:
        self.port = port
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def hint(self) -> str:
        return ""


NODE = SimpleNamespace(
    did="1000000001",
    model="chuangmi.camera.069a01",
    localip="192.0.2.9",
    name="客厅摄像头",
    online=True,
)
NODE2 = SimpleNamespace(
    did="1000000002",
    model="chuangmi.camera.069a01",
    localip="192.0.2.10",
    name="书房摄像头",
    online=True,
)
CLIENT = SimpleNamespace(
    raw=lambda: SimpleNamespace(auth_data={"userId": "u", "passToken": "p"}),
    locked=lambda fn: fn(),
)


def make_service(runtime: FakeRuntime) -> CameraService:
    svc = CameraService()
    svc._runtime = runtime
    svc._binary = find_binary()
    svc._cleaned_stale = True  # 别去动本机可能正在跑的 go2rtc
    return svc


def remote_source(did: str = NODE.did, name: str = NODE.name, port: int = 32108) -> CameraSource:
    node = NODE if did == NODE.did else NODE2
    return CameraSource(
        did=did,
        model=node.model,
        localip=node.localip,
        name=name,
        remote=True,
        host="127.0.0.1",
        port=port,
    )


def main() -> int:
    if find_binary() is None:
        print("没有 go2rtc 二进制，跳过（这段逻辑不依赖它，但 _open 会直接报错）")
        return 0

    print("\n1) release：DELETE 这条流，relay 转入闲置（不立刻关），进程不重启")
    runtime = FakeRuntime([remote_source()])
    svc = make_service(runtime)
    session = FakeSession()
    svc._relays[NODE.did] = session
    svc.release(NODE.did)
    check("这条流被删了", runtime.drops == [NODE.did], str(runtime.drops))
    check("进程里不再有它", not runtime.has_stream(NODE.did))
    check("relay 还在（留 TTL 复用）", NODE.did in svc._relays and not session.closed)
    check("挂了关闭定时器", NODE.did in svc._idle_relays)
    check("一次都没重启", runtime.restarts == 0, f"restarts={runtime.restarts}")

    print("\n1b) 闲置到期才真关；期间重开就撤掉定时器复用同一条")
    svc._cancel_idle_relay(NODE.did)  # 别让真定时器 120 秒后在后台捣乱
    svc._relays[NODE.did] = session
    svc._idle_relay(NODE.did)
    svc._expire_relay(NODE.did)
    check("到点就关了", session.closed)
    check("关完从表里删掉", NODE.did not in svc._relays)

    reused = FakeSession()
    svc._relays[NODE.did] = reused
    svc._idle_relay(NODE.did)
    again = svc._ensure_relay(CLIENT, NODE.did)
    check("重开复用同一条", again is reused)
    check("定时器被撤掉", NODE.did not in svc._idle_relays)
    check("刚才那条没被关", not reused.closed)

    print("\n1c) reset_relay：不等 TTL，立刻关掉换新的（重试读索引要用）")
    runtime_r = FakeRuntime([remote_source()])
    svc_r = make_service(runtime_r)
    target = FakeSession()
    svc_r._relays[NODE.did] = target
    svc_r.reset_relay(NODE.did)
    check("立刻关了", target.closed)
    check("流也删了", runtime_r.drops == [NODE.did], str(runtime_r.drops))
    check("不留闲置定时器", NODE.did not in svc_r._idle_relays)

    print("\n1d) leave_playback：回放源才拆隧道（直播源不动）")
    runtime_p = FakeRuntime([remote_source()])
    runtime_p.pvr = {NODE.did}
    svc_p = make_service(runtime_p)
    playing = FakeSession()
    svc_p._relays[NODE.did] = playing
    switched = svc_p.leave_playback(NODE.did)
    check("回放源会拆", switched)
    check("流删了", runtime_p.drops == [NODE.did], str(runtime_p.drops))
    check("隧道立刻关了", playing.closed)
    check("不留闲置定时器", NODE.did not in svc_p._idle_relays)

    runtime_l = FakeRuntime([remote_source()])
    svc_l = make_service(runtime_l)
    living = FakeSession()
    svc_l._relays[NODE.did] = living
    not_switched = svc_l.leave_playback(NODE.did)
    check("直播源不拆", not not_switched and not living.closed and runtime_l.drops == [],
          str(runtime_l.drops))

    print("\n2) 还有别的画面在看：照样只删自己那条，不重启")
    runtime2 = FakeRuntime([remote_source(), remote_source(NODE2.did, NODE2.name)])
    runtime2._busy = 1
    svc2 = make_service(runtime2)
    svc2._relays[NODE.did] = FakeSession()
    svc2.release(NODE.did)
    check("只删了这台", runtime2.drops == [NODE.did], str(runtime2.drops))
    check("另一台的流还在", runtime2.has_stream(NODE2.did))
    check("仍然没重启", runtime2.restarts == 0, f"restarts={runtime2.restarts}")

    print("\n3) 取址：源没变但流被删过 → 重新 PUT，不重启")
    runtime3 = FakeRuntime([remote_source()])
    svc3 = make_service(runtime3)
    svc3._relays[NODE.did] = FakeSession(32108)
    runtime3.drop_source(NODE.did)  # 模拟 release 删过
    url = svc3.open(CLIENT, NODE)
    check("重新登记了一次", [s.did for s in runtime3.puts] == [NODE.did],
          str([s.did for s in runtime3.puts]))
    check("源还是远程中继", bool(runtime3.puts) and runtime3.puts[0].remote)
    check("地址照旧下发", url.endswith(f"cam_{NODE.did}"), url)
    check("没有重启", runtime3.restarts == 0, f"restarts={runtime3.restarts}")

    print("\n4) 取址：中继换了端口 → 换源（DELETE+PUT），不重启")
    runtime4 = FakeRuntime([remote_source(port=32000)])
    svc4 = make_service(runtime4)
    svc4._relays[NODE.did] = FakeSession(32108)
    svc4.open(CLIENT, NODE)
    check("走了一次热更", len(runtime4.puts) == 1, str(len(runtime4.puts)))
    check("热更到新端口", runtime4.puts[0].port == 32108, str(runtime4.puts[0]))
    check("没有重启", runtime4.restarts == 0, f"restarts={runtime4.restarts}")

    print("\n5) 新增一路：只 PUT 新的，已在播的那条不动，不重启")
    runtime5 = FakeRuntime([remote_source()])
    svc5 = make_service(runtime5)
    svc5._relays[NODE2.did] = FakeSession(32109)
    svc5.open(CLIENT, NODE2)
    check("只登记了新的一台", [s.did for s in runtime5.puts] == [NODE2.did],
          str([s.did for s in runtime5.puts]))
    check("老那台仍在进程里", runtime5.has_stream(NODE.did))
    check("没有重启（老那台一个包都不会掉）", runtime5.restarts == 0)
    check("配置里两条源都在", {s.did for s in runtime5.sources} == {NODE.did, NODE2.did})

    print("\n6) release() 不带 did：只收全部中继，不删流不重启")
    runtime6 = FakeRuntime([remote_source()])
    svc6 = make_service(runtime6)
    svc6._relays[NODE.did] = FakeSession()
    svc6.release()
    check("没删流", not runtime6.drops, str(runtime6.drops))
    check("没重启", runtime6.restarts == 0, f"restarts={runtime6.restarts}")

    print("\n7) warm()：进程已在跑就什么都不动")
    runtime7 = FakeRuntime([remote_source()])
    svc7 = make_service(runtime7)
    check("返回 True", svc7.warm(CLIENT) is True)
    check("没有 PUT 任何源", not runtime7.puts, str(runtime7.puts))
    check("没有重启", runtime7.restarts == 0, f"restarts={runtime7.restarts}")

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
