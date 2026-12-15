# SPDX-License-Identifier: GPL-3.0-or-later
"""验证云端请求超时保护：``core/api.py`` 的会话超时 + 单线程 worker 超时后继续。

背景（2026-12-15 实测事故）：上游 ``mijiaAPI`` 的 ``session.post`` 没设 timeout，
一条 TCP 连接僵住后，进程卡在唯一一条网络队列上 4 小时——刷新一直"正在刷新"，
发送指令也全部排队。修法是给上游会话装默认超时，让请求抛 ``Timeout``，
``SerialWorker`` 记错误后继续跑下一个任务。

只测纯逻辑（假 Session / 假 API），不联网、不建 Qt 窗口。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_network_timeout.py``
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Client 构造会建 CapabilityBook（默认路径在真实数据目录），先隔离
_TMP = Path(tempfile.mkdtemp(prefix="mihome-timeout-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP / "data")

from requests.exceptions import ReadTimeout  # noqa: E402

from mihome.core.api import (  # noqa: E402
    REQUEST_CONNECT_TIMEOUT,
    REQUEST_READ_TIMEOUT,
    REQUEST_TIMEOUT,
    Client,
    _wrap_session_timeout,
    install_request_timeout,
)
from mihome.core.jobs import PRIORITY_CONTROL, SerialWorker  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}", flush=True)
    if not ok:
        FAILS.append(f"{name} {detail}")


class _FakeSession:
    """模仿 requests.Session：post/get 都转调 ``self.request``。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, url: str, **kwargs):  # noqa: ANN003, ANN201
        self.calls.append((method, url, dict(kwargs)))
        return {"ok": True, "method": method, "url": url}

    def post(self, url: str, **kwargs):  # noqa: ANN003, ANN201
        return self.request("POST", url, **kwargs)

    def get(self, url: str, **kwargs):  # noqa: ANN003, ANN201
        return self.request("GET", url, **kwargs)


class _FakeAPI:
    def __init__(self) -> None:
        self.session = _FakeSession()
        self.rebuilt: list[_FakeSession] = []

    def _init_session(self) -> None:
        self.session = _FakeSession()
        self.rebuilt.append(self.session)


def test_session_wrapper() -> None:
    check("超时常量：连接 5 秒 / 读取 20 秒",
          REQUEST_TIMEOUT == (REQUEST_CONNECT_TIMEOUT, REQUEST_READ_TIMEOUT)
          == (5.0, 20.0), str(REQUEST_TIMEOUT))

    session = _FakeSession()
    _wrap_session_timeout(session)
    session.post("https://api.mijia.tech/app/x", data={"a": "b"})
    call = session.calls[0]
    check("session.post 没传 timeout 时自动带上默认超时",
          call[2].get("timeout") == REQUEST_TIMEOUT, str(call[2].get("timeout")))
    check("请求方法 / URL / body 原样透传",
          (call[0], call[1], call[2].get("data")) ==
          ("POST", "https://api.mijia.tech/app/x", {"a": "b"}))

    session.get("https://api.mijia.tech/app/y", timeout=3)
    check("调用方显式传的 timeout 不被覆盖",
          session.calls[-1][2].get("timeout") == 3, str(session.calls[-1][2]))

    session.post("https://api.mijia.tech/app/z", timeout=None)
    check("timeout=None 仍按默认超时兜底（None 等于无限等待）",
          session.calls[-1][2].get("timeout") == REQUEST_TIMEOUT,
          str(session.calls[-1][2]))

    before = session.request
    _wrap_session_timeout(session)
    check("重复包装不叠加（幂等）", session.request is before)


def test_rebuild_and_get_location() -> None:
    api = _FakeAPI()
    install_request_timeout(api)
    api.session.post("https://api.mijia.tech/app/1")
    check("安装后当前会话立即带超时",
          api.session.calls[-1][2].get("timeout") == REQUEST_TIMEOUT)

    # 模拟换 token / 登录成功后上游重建 Session
    old_session = api.session
    api._init_session()
    new_session = api.session
    check("重建后是新会话", new_session is not old_session)
    new_session.post("https://api.mijia.tech/app/2")
    check("重建后的新会话也自动带上超时",
          new_session.calls[-1][2].get("timeout") == REQUEST_TIMEOUT,
          str(new_session.calls[-1][2]))

    # 再次安装不应把 _init_session 包两层，也不应重装已有会话
    wrapped_init = api._init_session
    install_request_timeout(api)
    check("重复安装是幂等操作",
          api._init_session is wrapped_init and api._mihome_timeout_armed == REQUEST_TIMEOUT)

    # 真正的接线点：Client 构造时就会装上（不是只有测试直接调 helper 才生效）
    wired = _FakeAPI()
    wired.locale = "zh_CN"
    wired.service_login_url = "https://account.xiaomi.com/pass/serviceLogin?_json=true&sid=mijia&_locale=zh_CN"
    wired.auth_data = {}
    Client(api=wired)
    wired.session.post("https://api.mijia.tech/app/wired")
    check("Client 构造后上游会话已带超时",
          wired.session.calls[-1][2].get("timeout") == REQUEST_TIMEOUT,
          str(wired.session.calls[-1][2]))


def test_worker_survives_timeout() -> None:
    worker = SerialWorker()
    errors: list[BaseException] = []
    results: list[object] = []
    order: list[str] = []
    finished: list[str] = []

    def hung() -> None:
        order.append("hung-start")
        raise ReadTimeout("模拟读取超时（20 秒后）")

    def next_job() -> str:
        order.append("next-run")
        return "after-timeout"

    def done_first(result, error) -> None:  # noqa: ANN001
        if error is not None:
            errors.append(error)
        finished.append("first")

    def done_second(result, error) -> None:  # noqa: ANN001
        if error is None:
            results.append(result)
        finished.append("second")

    worker.submit(hung, priority=PRIORITY_CONTROL, callback=done_first)
    worker.submit(next_job, priority=PRIORITY_CONTROL, callback=done_second)
    with contextlib.redirect_stderr(io.StringIO()):  # worker 的 traceback 是预期输出
        worker.start()
        deadline = time.time() + 5
        while "second" not in finished and time.time() < deadline:
            worker.drain()
            time.sleep(0.01)
        worker.stop()

    check("超时的任务把 Timeout 交给错误回调",
          len(errors) == 1 and isinstance(errors[0], ReadTimeout), repr(errors))
    check("worker 没被超时弄死，下一个任务照常执行",
          order == ["hung-start", "next-run"] and results == ["after-timeout"],
          f"order={order} results={results}")
    check("队列清空（pending 归零）", worker.pending == 0, str(worker.pending))


def main() -> int:
    test_session_wrapper()
    test_rebuild_and_get_location()
    test_worker_survives_timeout()
    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：")
        for f in FAILS:
            print("  -", f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
