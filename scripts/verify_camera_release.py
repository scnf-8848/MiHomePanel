# SPDX-License-Identifier: GPL-3.0-or-later
"""摄像头：关中继之后的 go2rtc 复位（全打桩，不碰真摄像头、不起真进程）。

2026-11-29 真机实测的问题：中继一断，go2rtc 里那条源的生产者就废了——它的 CS2
连的是已经关掉的端口，而源 URL 一个字没变，下一次取流照样命中"复用现有流"，
消费者一个包都收不到。监控页"退出再进来"卡在加载中 62.6 s 才出画面就是这么来的。

这段逻辑有三块，各自都要卡住：

1. ``release`` 关掉中继后记一笔"这条源废了"（``_stale_epoch``），并在**确认没人在
   看**之后后台重启一次 go2rtc；
2. 还有别的画面在看就不许重启（会把人家掐断），记账留着；
3. 取址时如果这笔账还对得上当前进程，即使源没变也要重启——换了进程（代号变了）
   就不必了。

    .venv\\Scripts\\python.exe -X utf8 scripts\\verify_camera_release.py
"""

from __future__ import annotations

import sys
import time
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
    """够用的替身：只实现 CameraService 用到的那几个成员。"""

    def __init__(self, sources: list[CameraSource], *, epoch: int = 1, busy: int = 0) -> None:
        self.sources = list(sources)
        self.epoch = epoch
        self.running = True
        self.api_port = 0
        self.user_id = "u"
        self.pass_token = "p"
        self._busy = busy
        self.restarts = 0

    def consumers(self) -> int:
        return self._busy

    def restart(self, sources) -> None:
        self.restarts += 1
        self.sources = list(sources)
        self.epoch += 1

    def stop(self) -> None:
        self.running = False

    def url(self, did: str) -> str:
        return f"rtsp://127.0.0.1:8554/cam_{did}"


class FakeSession:
    port = 32108
    usable = True

    def __init__(self) -> None:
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
CLIENT = SimpleNamespace(
    raw=lambda: SimpleNamespace(auth_data={"userId": "u", "passToken": "p"})
)


def make_service(runtime: FakeRuntime) -> CameraService:
    svc = CameraService()
    svc._runtime = runtime
    svc._binary = find_binary()
    svc._cleaned_stale = True  # 别去动本机可能正在跑的 go2rtc
    return svc


def lan_source() -> CameraSource:
    return CameraSource(
        did=NODE.did, model=NODE.model, localip=NODE.localip, name=NODE.name
    )


def wait_for(pred, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def main() -> int:
    if find_binary() is None:
        print("没有 go2rtc 二进制，跳过（这段逻辑不依赖它，但 _open 会直接报错）")
        return 0

    print("\n1) 关中继：记账 + 没人在看就后台重启一次")
    runtime = FakeRuntime([lan_source()])
    svc = make_service(runtime)
    session = FakeSession()
    svc._relays[NODE.did] = session
    svc.release(NODE.did)
    check("中继会话真的关了", session.closed)
    check("记下了'这条源废了'", svc._stale_epoch.get(NODE.did) == 1, str(svc._stale_epoch))
    check(
        "后台把 go2rtc 重启了",
        wait_for(lambda: runtime.restarts == 1),
        f"restarts={runtime.restarts}",
    )
    check("重启之后记账清空", not svc._stale_epoch, str(svc._stale_epoch))

    print("\n2) 还有别的画面在看：不许重启，记账留着")
    runtime2 = FakeRuntime([lan_source()], busy=1)
    svc2 = make_service(runtime2)
    svc2._relays[NODE.did] = FakeSession()
    svc2.release(NODE.did)
    time.sleep(0.8)  # 复位线程至少会先等 200 ms 再问一次
    check("一个消费者都不许动", runtime2.restarts == 0, f"restarts={runtime2.restarts}")
    check("记账仍留着，等下次取址", svc2._stale_epoch.get(NODE.did) == 1, str(svc2._stale_epoch))

    print("\n3) 取址时这笔账对得上：源没变也要重启")
    runtime3 = FakeRuntime([lan_source()], epoch=1)
    svc3 = make_service(runtime3)
    svc3._stale_epoch[NODE.did] = 1
    url = svc3.open(CLIENT, NODE, remote=False)
    check("确实重启了一次", runtime3.restarts == 1, f"restarts={runtime3.restarts}")
    check("地址照旧下发", url.endswith(f"cam_{NODE.did}"), url)
    check("重启之后记账清空", not svc3._stale_epoch, str(svc3._stale_epoch))

    print("\n4) 账对不上（中间换过进程）：照常复用，不重启")
    runtime4 = FakeRuntime([lan_source()], epoch=7)
    svc4 = make_service(runtime4)
    svc4._stale_epoch[NODE.did] = 1  # 旧进程的账
    svc4.open(CLIENT, NODE, remote=False)
    check("没有多余的重启", runtime4.restarts == 0, f"restarts={runtime4.restarts}")

    print("\n5) release() 不带 did：只收全部中继，不记账不复位")
    runtime5 = FakeRuntime([lan_source()])
    svc5 = make_service(runtime5)
    svc5._relays[NODE.did] = FakeSession()
    svc5.release()
    time.sleep(0.4)
    check("没记当", not svc5._stale_epoch, str(svc5._stale_epoch))
    check("没重启", runtime5.restarts == 0, f"restarts={runtime5.restarts}")

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
