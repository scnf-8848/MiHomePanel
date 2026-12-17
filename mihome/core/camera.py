"""摄像头实时画面：把 P2P 取流交给可选的 go2rtc 外部进程。

米家摄像头没有 ``stream_address``，码流走 TUTK/MISS 私有 P2P（UDP 打洞 + 帧加密）。
厂商 SDK 是商业授权、不能进 GPL 发行包；``go2rtc``（MIT）已经把这套协议栈实现完整，
本机实测 ``chuangmi.camera.069a01`` 能出画。所以这里的职责很窄：

* 找到 go2rtc 可执行文件（用户自备，或跑 ``scripts/install_go2rtc.py`` 下载）
* 用登录凭据生成一份**只监听 127.0.0.1** 的配置
* 起子进程、等 API 就绪、把每个摄像头的 ``rtsp://`` 地址交出去
* 退出时收干净

解码与渲染不在这里，那是 ``ui/camera_view.py`` 的事。

凭据只写 ``<data>/go2rtc/go2rtc.yaml``，不进日志、不进仓库；端口从 1984 / 8554
往后找空位，避免跟用户自己的 go2rtc 或别的服务打架。

**没装 go2rtc 时功能降级为一句明确的提示**，不静默失败——这是外部依赖，不是本程序
能兜底的东西。
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import applog, paths, relay, timing

API_PORT = 1984
RTSP_PORT = 8554
START_TIMEOUT = 12.0
# 上次异常退出留下的进程记录。正常退出会删掉，留着就说明是崩溃/强杀
PIDFILE = "runtime.json"
# go2rtc 日志里代表"这条流被对端掐了"的片段
_FAILURE_MARKS = ("cs2: EOF", "read media")
# `MIHOME_CAMERA_AUDIO` 取这些值时整条音轨都不要（排障用，不是静音开关）
_AUDIO_OFF = ("0", "off", "false", "no")

#: 云台指令编号，和自建 go2rtc 的 ``/api/xiaomi/ptz`` 对齐（MISS 0x112 的 operation）
PTZ_LEFT, PTZ_RIGHT, PTZ_UP, PTZ_DOWN, PTZ_CALIBRATE = 1, 2, 3, 4, 5
PTZ_OPS = frozenset({PTZ_LEFT, PTZ_RIGHT, PTZ_UP, PTZ_DOWN, PTZ_CALIBRATE})


def audio_enabled() -> bool:
    """这次取的流要不要带音轨（默认要；``MIHOME_CAMERA_AUDIO=0`` 关掉）。

    注意它和"静音"不是一回事：静音由界面上的 ``QAudioOutput.setMuted()`` 完成，
    音轨照常收、点一下就能出声；这里关的是**整条音轨**，关掉之后界面上的喇叭
    会因为 ``hasAudio()`` 为假自动消失。只在排障时用（怀疑音频拖慢首帧、或跨网
    带宽紧张），不做成设置项——它不该是日常操作。
    """
    flag = os.environ.get("MIHOME_CAMERA_AUDIO", "").strip().lower()
    return flag not in _AUDIO_OFF


class CameraError(RuntimeError):
    """取流失败。``kind`` 给 UI 决定是提示重试还是提示安装。"""

    def __init__(self, message: str, kind: str = "unknown") -> None:
        super().__init__(message)
        self.kind = kind


def is_camera(model: str, category: str = "") -> bool:
    """摄像头品类判定。品类来自 catalog，model 是兜底。"""
    return category == "camera" or "camera" in (model or "").lower()


#: 规格里的「有视频」服务（2026-12-14 实测）：带猫眼的门锁 ``category`` 全是
#: ``lock``，但规格带其中之一就能走摄像头同一条取流链路（V6 Max 实测 1984×1984）。
VIDEO_SERVICES = ("p2p-stream", "video-doorbell", "door-lock-camera")

#: 门锁实时取流被云端拒绝时的提示（实测 4 Pro 非实时档 ``miss_get_vendor`` 立即回
#: ``code=-106``，根本没到拨流那一步）。只告诉用户当前拿不到画面，不猜触发方式
#: （不同门锁唤醒 / 出流的条件不一样，不能保证"有人经过"就一定行）。
LOCK_STANDBY_MESSAGE = "门锁当前获取不到画面"
#: 设备清单标离线时的提示（摄像头沿用通用文案，门锁只说明拿不到画面）。
LOCK_OFFLINE_MESSAGE = "门锁未联网，当前获取不到画面"


def has_video_services(spec: Any) -> bool:
    """规格里有没有视频服务。``spec`` 是 ``DeviceSpec``（无则返 False）。"""
    if spec is None:
        return False
    try:
        return any(spec.service(name) is not None for name in VIDEO_SERVICES)
    except Exception:  # noqa: BLE001 - 规格对象异常不该让详情页崩掉
        return False


def is_video_capable(node: Any, category: str = "", spec: Any = None) -> bool:
    """这台设备能不能在详情页看画面：摄像头品类，或规格带视频服务的门锁。

    监控页 / 卡片墙的选源仍只认 :func:`is_camera`（门锁不变成摄像头卡片）；
    这里只给详情页与 ``CameraService._open`` 用（2026-12-16）。
    """
    model = str(getattr(node, "model", "") or "")
    return (
        is_camera(model, category)
        or bool(getattr(node, "video_capable", False))
        or has_video_services(spec)
    )


#: Go 侧「设备没回包」的几种原话。它给的是 Go 的 net 错误（``read udp [::]:65126:
#: i/o timeout``）或 ``miss: records timeout``，都只有一个意思：设备在这段时间里
#: 一个字节都没回。这类错误**重试有意义**，别的（没卡、没权限）没有。
_TIMEOUT_WORDS = ("i/o timeout", "records timeout", "records read failed", "timed out")


def _is_timeout_text(text: str) -> bool:
    low = (text or "").lower()
    return any(word in low for word in _TIMEOUT_WORDS)


_vendor_purged = False


def _purge_playback_tickets() -> None:
    """删掉 ``vendor-cache.json`` 里回放换来的票（旧 go2rtc 构建的兼容处理）。

    旧构建的换票缓存键是 ``did|host``，直播和回放共用；回放票里带着
    ``start/duration``，直播命中它就会直接放出几天前的录像（2026-12-03 真机）。
    新构建会按 scheme 分开且不再缓存回放票；这里在 go2rtc 启动前把旧的回放票
    清掉，避免跨进程残留。进程内只做一次。
    """
    global _vendor_purged
    if _vendor_purged:
        return
    _vendor_purged = True
    path = paths.data_dir() / "go2rtc" / "vendor-cache.json"
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data, dict):
            return
        kept = {
            key: val
            for key, val in data.items()
            if not str((val or {}).get("url", "")).startswith("xiaomipvr://")
        }
        if len(kept) != len(data):
            path.write_text(json.dumps(kept), "utf-8")
            applog.log("camera", f"清掉 {len(data) - len(kept)} 张回放换票缓存")
    except (OSError, ValueError):
        pass


#: 这些 kind 重试没有意义：设备离线、缺组件、凭据不全，重试多少次都是同一句话，
#: 只会让用户多等十几秒。
_NO_RETRY_KINDS = frozenset({
    "not_camera",
    "offline",
    "no_binary",
    "auth",
    "unknown_device",
    "cancelled",
})


def retryable(exc: CameraError) -> bool:
    """这次失败值不值得自动重试。

    远程中继的 UDP 握手（2–4 秒）和后面 MISS 的 32108 握手（5 秒上限）都会偶发
    无响应：2026-12-02 真机上读一次录像索引失败率不低，手动点一次「重试」通常就
    过去了。这种必须自动重试；离线 / 缺组件那几种重试是纯浪费。
    """
    return exc.kind not in _NO_RETRY_KINDS


#: go2rtc 侧原因的翻译表：原文是 ``streams: 401 Unauthorized`` / ``miss: dial
#: ... i/o timeout`` 这类，用户看不懂，也推不出下一步该做什么。
_STREAM_ERROR_HINTS = (
    ("401", "云端没给取流授权，重新登录再试"),
    ("unauthorized", "云端没给取流授权，重新登录再试"),
    ("403", "这个账号没有这台设备的权限"),
    ("forbidden", "这个账号没有这台设备的权限"),
    ("i/o timeout", "设备没应答（多半是刚断开上一路画面），点重试"),
    ("deadline exceeded", "设备没应答（多半是刚断开上一路画面），点重试"),
    ("no route", "连不上中继，检查网络"),
    ("connection refused", "中继端口已经关了，点重试重连"),
    ("eof", "设备把连接关了（观看位可能被别的端占了）"),
    ("start is required", "内部参数丢了段起点，重开这段"),
    ("no xiaomi source", "这一路当时是回放源，先停下再重读列表"),
)


def explain_stream_error(raw: str) -> str:
    """把 go2rtc 的报错翻成一句能指导下一步的话。

    兜底保留原文（截断）：翻不出来时宁可让用户看到技术细节，也别只给一句
    ``Invalid data found when processing input``——那句话既没说哪一步断的，
    也没说该怎么办。
    """
    low = (raw or "").lower()
    if not low:
        return ""
    for mark, hint in _STREAM_ERROR_HINTS:
        if mark in low:
            return hint
    text = raw.strip()
    return text if len(text) <= 160 else text[:157] + "…"



#: 2026-12-02 起**只走远程中继**：局域网直连那条路（探测 + 直连 URL + lan_first 回落）
# 整条删掉了（用户定的）。``CameraSource.localip`` 只作为设备信息留着。

#: 界面不再观看之后，relay 还留多久（秒）。只走远程之后每条 relay 都要现做云端
#: 授权 + 2–4 秒 UDP 握手，"关掉页面又点开"是最常见的动作，留个窗口让重开直接
#: 复用隧道。代价是这段时间里仍占着设备的一个观看位（设备上限 3 路）。
RELAY_IDLE_SECONDS = 120.0

#: 删掉流之后，等多久再关 socket / 再开新会话（秒）。
#:
#: **这是 2026-12-08 用真机探针跑出来的，不是拍的**：``drop_source`` 只是让
#: go2rtc DELETE 一条流，producer 的 ``Close`` 是**异步**的，那条 MSG_CLOSE
#: 要经 relay 才发得出去。如果紧接着就 ``_close_relay`` 把 UDP socket 关掉，
#: MSG_CLOSE 一半时候根本没发出去 —— 设备于是仍认为"还有一条会话在推"，
#: 新会话（INIT + 0x10D）一律不回包，go2rtc 侧只剩
#: ``read udp … i/o timeout``，界面上就是"一直转圈 / 播几秒冻住"。
#:
#: 探针（同一台 069a01，段尾之后要切下一段）：
#:   gap=0   → 连续 3 档等待（1.2 / 2.5 / 5.0 s）全是 0 帧
#:   gap=0.3 → 15 秒出 204 帧，从发起到出画 2.95 秒
#: 所以每一条"删流 → 关隧道"和"删流 → 立刻 PUT 新源"的路径都要先等这一下。
_DROP_GAP = 0.3

def _exe_name() -> str:
    return "go2rtc.exe" if sys.platform == "win32" else "go2rtc"


def program_dirs() -> list[Path]:
    """程序自己能放资源的目录，按优先级排。

    源码运行时只有一个：仓库根。**打包后不是这样**——PyInstaller 会把模块塞进
    ``_internal``（onedir）或临时解包目录（onefile），``Path(__file__).parents[2]``
    算回仓库根这条就失效了。要显式补上两个候选：exe 所在目录与其解包目录，否则
    开发机上好好的，打包版一律"没有找到 go2rtc"。
    """
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        try:
            dirs.append(Path(sys.executable).resolve().parent)
        except OSError:
            pass
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        dirs.append(Path(meipass))
    dirs.append(Path(__file__).resolve().parents[2])

    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        key = os.path.normcase(str(d))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def find_binary(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    """按"显式指定 → 环境变量 → 程序目录 → 数据目录 → PATH"找 go2rtc。

    程序目录排在数据目录前面：打包版把 go2rtc.exe 一起装在安装目录里，它跟着程序
    版本走，是默认项；数据目录那份是用户自己下载/编译的，属于覆盖，要压过它请用
    ``MIHOME_GO2RTC`` 或 ``explicit``。
    """
    exe = _exe_name()
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env = os.environ.get("MIHOME_GO2RTC", "").strip()
    if env:
        candidates.append(Path(env).expanduser())
    for root in program_dirs():
        candidates.append(root / "go2rtc" / exe)
        candidates.append(root / "tools" / "go2rtc" / exe)
    candidates.append(paths.data_dir() / "go2rtc" / exe)
    for c in candidates:
        if c.is_file():
            return c
    found = shutil.which("go2rtc")
    return Path(found) if found else None


def missing_binary_hint() -> str:
    """缺 go2rtc 时该怎么说。

    打包版没有 ``scripts/`` 目录，让用户"运行 install_go2rtc.py"是一句空话，
    得改成"把它放到这个位置"。
    """
    if getattr(sys, "frozen", False):
        target = program_dirs()[0] / "go2rtc" / _exe_name()
        return (
            f"没有找到 go2rtc。把 go2rtc 放到 {target}，"
            "或设置环境变量 MIHOME_GO2RTC 指向它"
        )
    return (
        "没有找到 go2rtc。运行 scripts/install_go2rtc.py 自动下载，"
        "或设置环境变量 MIHOME_GO2RTC 指向 go2rtc.exe"
    )


def _port_free(port: int) -> bool:
    # Windows 上 SO_REUSEADDR 允许 bind 到别人已经 listen 的端口（Linux 不允许），
    # 拿它探测会误判成空闲，于是新实例抢不到端口、start() 却连上了旧实例的 API。
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pick_port(preferred: int, span: int = 20) -> int:
    for port in range(preferred, preferred + span):
        if _port_free(port):
            return port
    raise CameraError(
        f"本机没有可用端口（试过 {preferred}–{preferred + span - 1}）", "port"
    )


def _process_image(pid: int) -> str:
    """进程映像名。只用来确认这个 pid 没被别的程序复用。"""
    if sys.platform != "win32":
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return ""
        return raw.split(b"\0")[0].decode("utf-8", "replace")
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdin=subprocess.DEVNULL,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    first = out.strip().splitlines()[0] if out.strip() else ""
    return first.split(",")[0].strip().strip('"').lower()


def _command_line(pid: int) -> str:
    """进程命令行，用来确认"这个 go2rtc 是我们起的"。拿不到就返回空。"""
    if sys.platform != "win32":
        return _process_image(pid)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    attempts = [
        ["wmic", "process", "where", f"processid={pid}", "get", "commandline", "/value"],
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine",
        ],
    ]
    for cmd in attempts:
        try:
            out = subprocess.run(
                cmd, check=False, capture_output=True, text=True,
                errors="replace", timeout=8, creationflags=flags,
                stdin=subprocess.DEVNULL,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        out = out.replace("CommandLine=", "").strip()
        if out:
            return out
    return ""


def _kill_pid(pid: int) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if sys.platform == "win32":
        cmd = ["taskkill", "/F", "/PID", str(pid)]
    else:
        cmd = ["kill", "-9", str(pid)]
    try:
        subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            timeout=8,
            creationflags=flags,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _log_age(line: str, now: datetime) -> float | None:
    """go2rtc 日志行首是 `HH:MM:SS.mmm`，算它离现在多少秒；认不出就返回 None。"""
    head = line.split(" ", 1)[0].strip()
    try:
        stamp = datetime.strptime(head, "%H:%M:%S.%f").time()
    except ValueError:
        return None
    age = (now - datetime.combine(now.date(), stamp)).total_seconds()
    # 跨零点：刚过 00:00 时那行的时间在"未来"，补一天
    return age + 86400 if age < -60 else age


def cleanup_stale() -> int | None:
    """清掉上次异常退出留下的 go2rtc，返回被清掉的 pid。

    程序被强杀时 Windows 不会跟着结束子进程，那个 go2rtc 会一直活着占住
    1984 / 8554；下一次启动只能漂到 1985 / 8555，开几次就攒几个。
    它自己不再占摄像头的观看位（消费者断开后生产者就停了），但要收掉。

    只认自己写的进程记录，并且三样都对上才动手：pid 还活着、映像名是 go2rtc、
    命令行里有本程序的配置文件路径。用户自己跑的 go2rtc 不会命中。
    """
    record = paths.data_dir() / "go2rtc" / PIDFILE
    try:
        info = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid = int(info.get("pid") or 0)
    config = str(info.get("config") or "")
    killed: int | None = None
    if pid > 0 and _process_image(pid) == "go2rtc.exe":
        line = _command_line(pid)
        if not line or (config and config in line):
            _kill_pid(pid)
            killed = pid
    record.unlink(missing_ok=True)
    return killed


@dataclass
class CameraSource:
    """一台摄像头在 go2rtc 配置里的最小信息。

    2026-12-02 起只剩远程中继一种通道：``host/port`` 指向本机的 relay 代理
    （``127.0.0.1:<本机端口>``）。``localip`` 与 ``remote`` 作为设备信息 / 历史字段
    留着（界面和排障脚本还在读），**不参与取流决定**。
    """

    did: str
    model: str
    localip: str
    name: str = ""
    online: bool = True
    remote: bool = True
    host: str = ""
    port: int = 0


@dataclass(frozen=True)
class RecordSegment:
    """存储卡录像的一段。``start`` 是 Unix 秒，且**必须**原样回传给设备——
    起回放时给一个不在索引里的起点，设备不回数据，读超时会把整条连接弄死。
    """

    start: int
    duration: int
    event: bool = False

    @property
    def end(self) -> int:
        return self.start + self.duration


def _same_source(old: CameraSource | None, new: CameraSource) -> bool:
    """只看会影响取流地址的字段；改个显示名 / 局域网地址不该重建生产者。"""
    return (
        old is not None
        and old.online == new.online
        and old.model == new.model
        and old.host == new.host
        and old.port == new.port
    )


class Go2rtcRuntime:
    """一个 go2rtc 子进程。进程内只应有一个实例（同一台摄像头只允许一个 P2P 会话）。"""

    def __init__(self, binary: Path, user_id: str, pass_token: str, *, region: str = "CN") -> None:
        self.binary = Path(binary)
        self.user_id = str(user_id)
        self.pass_token = str(pass_token)
        self.region = region
        self.api_port = 0
        self.rtsp_port = 0
        #: 每起一次子进程 +1。RTSP 端口是"找一个空的"（见 ``_pick_port``），重启后
        #: 可能换一个，所以**缓存过的地址要带上它**：算出来的时代不对就作废
        #: （监控页的地址预热靠这个判断，见 ``ui/monitor_page.py`` 的 ``prefetch_urls``）。
        self.epoch = 0
        self._proc: subprocess.Popen[bytes] | None = None
        self._sources: dict[str, CameraSource] = {}
        #: 这个进程里**实际登记着**的流名。和 ``_sources`` 不是一回事：``_sources``
        #: 是"配置里有哪些源"（重启时要写进 yaml），这里只记当前 go2rtc 认识的。
        #: 关中继后会把这台设备从这儿摘掉（流也删掉），下次取址要重新 PUT。
        self._live: set[str] = set()
        #: 这些流现在是**回放源**（``xiaomipvr://``），不是直播源。读索引要求源是
        #: ``xiaomi://``（见补丁里的 ``apiRecords``），所以要区分一下：不然回放中
        #: 想重读列表会得到一句 "stream has no xiaomi source"。
        self._pvr: set[str] = set()
        #: 当前 go2rtc 构建支不支持回放段内 offset（能力探测一次，见
        #: ``seek_supported``）。旧构建没有 ``offset``，拖进度条只会回到段头。
        self._seek_cap: bool | None = None
        #: ``/api/streams`` 的增删串行化：``release`` 的删除和别处的取址可能来自
        #: 不同线程，同一条流两次并发 PUT 会留下半条配置。
        self._api_lock = threading.Lock()
        self._workdir = paths.data_dir() / "go2rtc"
        self._log_path = self._workdir / "go2rtc.log"

    # -- 状态 ------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def dids(self) -> set[str]:
        return set(self._sources)

    @property
    def sources(self) -> list[CameraSource]:
        return list(self._sources.values())

    def url(self, did: str) -> str:
        if not self.running:
            raise CameraError("取流服务没有在运行", "not_running")
        src = self._sources.get(did)
        if src is None:
            raise CameraError("这台摄像头还没有登记到取流服务", "unknown_device")
        if not src.online:
            raise CameraError("设备离线，无法取流", "offline")
        if not src.host or not src.port:
            raise CameraError("远程通道还没有准备好", "relay")
        return f"rtsp://127.0.0.1:{self.rtsp_port}/{self.stream_name(did)}"

    @staticmethod
    def stream_name(did: str) -> str:
        return f"cam_{did}"

    def consumers(self) -> int:
        """现在有几路消费者在收流。``-1`` = 问不出来（别拿它做"可以重启"的依据）。

        只有"0"这一个值有用：重启进程会掐断所有消费者，所以动手之前必须确认没人看。
        """
        if not self.running or not self.api_port:
            return -1
        url = f"http://127.0.0.1:{self.api_port}/api/streams"
        try:
            with urllib.request.urlopen(url, timeout=0.8) as resp:
                data = json.loads(resp.read().decode("utf-8") or "{}")
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return -1
        if not isinstance(data, dict):
            return -1
        total = 0
        for stream in data.values():
            if isinstance(stream, dict):
                total += len(stream.get("consumers") or ())
        return total

    def _stream_names(self) -> set[str]:
        return {
            self.stream_name(src.did)
            for src in self._sources.values()
            if src.online
        }

    # -- 单流级增删（不重启进程）-----------------------------------------
    def has_stream(self, did: str) -> bool:
        """这个进程里现在有没有这条流（配置里登记过不算，得真被 PUT 进去）。"""
        return self.stream_name(did) in self._live

    def is_playback(self, did: str) -> bool:
        """这条流现在是回放源（``xiaomipvr://``）还是直播源。

        读索引的 ``/api/xiaomi/records`` 只认 ``xiaomi://`` 前缀，拿回放源去问会
        回 "stream has no xiaomi source"；调用方据此决定要不要先换回直播源。
        """
        return self.stream_name(did) in self._pvr

    def _api(self, method: str, **params: str) -> int:
        """打一次 ``/api/streams``，返回 HTTP 状态码；连不上就抛 OSError。"""
        query = urllib.parse.urlencode(params)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.api_port}/api/streams?{query}",
            method=method,
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            resp.read()
            return int(resp.status)

    def _call(
        self, method: str, path: str, *, _timeout: float = 45.0, **params: str
    ) -> dict[str, Any]:
        """打一次任意 API，返回解析后的 JSON。

        超时默认 **45 秒**，比 Go 侧 ``Client.Records`` 自己那个 20 秒上限长：设备
        不回包时，先由 Go 报 ``miss: records timeout``，我们拿到的是"设备没响应"，
        而不是 urllib 的 ``timed out``——这两句话给用户的下一步动作完全不同。
        （2026-12-02 真机踩到：两边都是 20 秒，谁先到看运气，界面上只剩一句
        ``读录像索引失败：timed out``。）

        ``_timeout`` 是给"会在 UI 线程上调"的接口用的（热跳、能力探测）：那些
        请求一旦排在 producer 的 ``read udp`` 后面，等 45 秒就是整个界面冻住
        （2026-12-07 真机踩到）。读索引这类后台请求才用默认值。
        """
        query = urllib.parse.urlencode(params)
        url = f"http://127.0.0.1:{self.api_port}/{path.lstrip('/')}"
        if query:
            url += "?" + query
        req = urllib.request.Request(url, method=method)
        with urllib.request.urlopen(req, timeout=_timeout) as resp:
            raw = resp.read()
        return json.loads(raw or b"{}")

    def consumers_of(self, did: str) -> int:
        """**这一路**现在有几个消费者（播放器）。

        问不出来就按 0 算——探测失败不该改变主流程的行为，大不了还是走原来那条
        路（直接读索引）。
        """
        name = self.stream_name(did)
        try:
            body = self._call("GET", "api/streams", src=name)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return 0
        stream = body.get(name) or {}
        items = stream.get("consumers") if isinstance(stream, dict) else None
        return len(items) if isinstance(items, list) else 0

    def detach(self, did: str) -> bool:
        """掐掉这一路的生产者、把源留在原地（读索引前要做的一步）。

        设备同一时刻只认**一条** MISS 会话：直播正推的时候另开一条去读索引，
        设备干脆不回包（实测 20 秒零响应）。探针当时是 0.75 秒读完的，差别就是
        "设备上有没有一条正在推流的会话"。

        做法是 DELETE 再 PUT 同一条**直播**源：消费者被打断（看回放本来就要断
        直播，用户已经接受），但没有消费者的流不会拨号（2026-11-19 实测：预置源
        ``consumers: null``、日志零 dial），于是索引请求和探针时一样快。
        """
        src = self._sources.get(did)
        if src is None:
            return False
        self.drop_source(did)
        # 删流之后要等生产者真的走完、MSG_CLOSE 发出去，再 PUT 同一条源：
        # 否则设备还认为旧会话在推，读索引照样 20 秒零响应（见 ``_DROP_GAP``）。
        time.sleep(_DROP_GAP)
        try:
            self.set_source(src)
        except CameraError:
            return False
        return True

    def records(self, did: str) -> list[RecordSegment]:
        """读一次这台设备的存储卡录像索引（正序）。

        一次就把整张卡读完：实测 8531 段 / 516 KB / 覆盖 5.9 天、0.75 秒，所以
        回放窗口打开时取一次即可，不用按天分页。空列表 = 卡里没有录像或卡不可读。
        """
        name = self.stream_name(did)
        try:
            # 22 秒：Go 侧 ``Client.Records`` 自己 20 秒就放弃，这里只兜住"HTTP
            # 请求本身排不上队"的情况（producer 卡在 read udp 时真会遇到，2026-12-08
            # 真机等了 46 秒）。正常读一次 0.35 秒，这个上限不会被碰到。
            body = self._call(
                "GET",
                "api/xiaomi/records",
                name=name,
                channel="0",
                bytes="24",
                _timeout=22.0,
            )
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise CameraError("设备没有响应（可能刚断开上一路画面）", "device_timeout") from exc
        if not body.get("ok"):
            raw = str(body.get("error") or "")
            if _is_timeout_text(raw):
                # 别把 ``read udp [::]:65126: i/o timeout`` 这种原样甩给用户：
                # 这句话既看不出是设备没答，也说不出下一步该干什么。
                raise CameraError("设备没有响应（可能刚断开上一路画面）", "device_timeout")
            raise CameraError(
                f"读录像索引失败：{raw or '设备没有返回数据'}",
                "go2rtc",
            )
        out: list[RecordSegment] = []
        for item in body.get("records") or []:
            try:
                out.append(
                    RecordSegment(
                        start=int(item["start"]),
                        duration=int(item.get("duration") or 60),
                        event=bool(item.get("event")),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def jump_playback(
        self,
        did: str,
        start: int,
        duration: int,
        offset: int = 0,
        *,
        timeout: float = 3.0,
    ) -> bool:
        """在当前回放 producer 上直接换段（热跳），不重连。

        ``offset`` 是段内偏移（秒）。非 0 时需要带 ``go2rtc-playback-seek.patch``
        的构建；调用方应先用 ``seek_supported`` 判断。

        返回 False 表示没有在跑的回放 producer（或接口不可用），调用方应改走
        ``set_source(..., playback=...)`` 重新起流。实测换段 0.46–0.53 秒。

        ``timeout`` 默认 **3 秒**（不是 ``_call`` 的 45）：换段是用户点一下就要
        有反应的路径，而 producer 若卡在 ``read udp`` 上，请求排在它后面根本不会
        被处理。等 45 秒等于界面冻住——宁可早点判定失败、换隧道重开。
        """
        try:
            body = self._call(
                "POST",
                "api/xiaomi/playback",
                name=self.stream_name(did),
                start=str(int(start)),
                duration=str(int(duration)),
                offset=str(int(offset)),
                _timeout=timeout,
            )
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return False
        return bool(body.get("ok"))

    def seek_supported(self, name: str) -> bool:
        """问一次当前构建支不支持段内 offset（只探测一次，结果缓存在实例上）。

        ``apiPlayback`` 收到 ``probe=1`` 时新构建回 ``{"ok":true,"seek":true}``；
        旧构建会因为没有 ``start`` 回 ``{"ok":false,"error":"start is required"}``。
        用 1.2 秒短超时直接打，别走 ``_call`` 的 45 秒——这段代码在 UI 线程上。
        """
        if self._seek_cap is not None:
            return self._seek_cap
        if not self.running or not self.api_port:
            return False
        url = (
            f"http://127.0.0.1:{self.api_port}/api/xiaomi/playback"
            f"?name={urllib.parse.quote(name)}&probe=1"
        )
        try:
            with urllib.request.urlopen(url, timeout=1.2) as resp:
                body = json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                self._seek_cap = False
            return False
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            # 忙/没起来：不缓存，下次点段再问
            return False
        self._seek_cap = bool(body.get("ok") and body.get("seek"))
        return self._seek_cap

    def _playback_url(self, src: CameraSource, start: int, duration: int) -> str:
        """同一路流的回放源：scheme 换成 ``xiaomipvr`` 并带上段起点。

        流名不变 → RTSP 地址不变，所以播放器拿到的地址不用换；退出回放时把源
        换回 ``xiaomi://`` 即可。这也意味着**回放和直播复用同一个观看位**，
        看回放时直播必然断——这是有意为之，一台设备只有 3 个位。
        """
        live = self._stream_url(src)
        pvr = "xiaomipvr://" + live[len("xiaomi://") :]
        sep = "&" if "?" in pvr else "?"
        return f"{pvr}{sep}start={int(start)}&duration={int(duration)}"

    def set_source(self, src: CameraSource, *, playback: tuple[int, int] | None = None) -> str:
        """把一条源热更新进运行中的 go2rtc，返回 RTSP 地址。

        以前"改一条源"要重启整个进程（0.85 s），重启会掐断所有消费者——监控页
        多路同屏时，每新开一路就把已经播着的其它路全踢黑（实测播放器直接
        ``Demuxing failed``、不会自愈，得手动点重试）。go2rtc 的 ``/api/streams``
        本来就支持运行时增删：实测 PUT 3–5 ms、DELETE 3–27 ms，别的流的消费者
        一个包都不掉（2026-11-29 实测：在播那路帧数 1→162 没断过）。

        先 DELETE 再 PUT：同名 PUT 在 go2rtc 里只是换个 Stream 对象，旧生产者
        goroutine 不会停，会留着连已经废弃的端口——这正是 ``release`` 之后
        卡 60 s 的那个坑（见 ``docs/dev/camera.md``「关中继之后必须复位 go2rtc」）。

        ``playback=(start, duration)`` 时把这一路换成回放源：流名不变、观看位不变，
        只是 producer 改成从 ``start`` 那段开始推。
        """
        name = self.stream_name(src.did)
        url = self._playback_url(src, *playback) if playback else self._stream_url(src)
        with self._api_lock:
            if name in self._live:
                try:
                    self._api("DELETE", src=name)
                except (urllib.error.URLError, OSError, TimeoutError):
                    pass  # 删不掉也继续 PUT：同名覆盖总比什么都不做强
                self._live.discard(name)
            self._sources[src.did] = src
            try:
                self._api("PUT", name=name, src=url)
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise CameraError(f"登记取流源失败：{exc}", "go2rtc") from exc
            self._live.add(name)
            if playback:
                self._pvr.add(name)
            else:
                self._pvr.discard(name)
        return self.url(src.did)

    def set_live(self, did: str) -> None:
        """把这一路从回放换回直播（还是同一个观看位）。

        比给设备补一条 ``0x102`` 干净：换源会让旧 producer 停掉，新 producer 按
        正常直播流程重新 dial + StartMedia。
        """
        src = self._sources.get(did)
        if src is None:
            raise CameraError("这台摄像头还没有登记到取流服务", "unknown_device")
        self.set_source(src)

    def drop_source(self, did: str) -> None:
        """删掉一条流（只影响这一路）：生产者跟着停，不会留着连已关掉的端口。

        ``_sources`` 里保留这条源——那只是配置，下次启动 / 取址会重新 PUT。
        """
        name = self.stream_name(did)
        with self._api_lock:
            if name not in self._live:
                return
            try:
                self._api("DELETE", src=name)
            except urllib.error.HTTPError:
                pass  # 已经不在了：目的达到
            except (urllib.error.URLError, OSError, TimeoutError):
                return  # 问不出来就保持原样，下次取址会按新源覆盖
            self._live.discard(name)
            self._pvr.discard(name)

    # -- 配置 ------------------------------------------------------------
    def _stream_url(self, src: CameraSource) -> str:
        # 默认高清（subtype=0）。想更快出画面可以设 MIHOME_CAMERA_SUBTYPE=sd：
        # 关键帧从 ~177KB 降到 ~21KB，解码也便宜，代价是清晰度明显下降。
        # 注意它**消不掉等 GOP 的那 3–4 秒**——那是摄像头编码器决定的。
        subtype = os.environ.get("MIHOME_CAMERA_SUBTYPE", "").strip() or "0"
        # 声音：`xiaomi://` 的 `audio` 参数**不写就是开**（go2rtc 默认 "1"，直接拼进
        # MISS 的 enableaudio）。以前跨网分支写死 `audio=0`，现在要出声就得让设备发。
        # 静音是客户端 `QAudioOutput.setMuted()`，**不是**关掉这条音轨——关轨要重建
        # producer，点一下喇叭就得重新等 GOP。所以只有排障才用环境变量关：
        # `MIHOME_CAMERA_AUDIO=0`（音频疑似拖慢首帧 / 跨网带宽不够时）。
        audio = "" if audio_enabled() else "&audio=0"
        # 只走本机 relay 代理。必须显式 transport=udp：代理只搬 UDP，
        # go2rtc 默认会先 UDP 再 TCP，TCP 那一轮只会白等。
        return (
            f"xiaomi://{self.user_id}:{self.region}@{src.host}:{src.port}"
            f"?did={src.did}&model={src.model}&channel=0&subtype={subtype}"
            f"{audio}&transport=udp"
        )

    def _write_config(self) -> Path:
        self._workdir.mkdir(parents=True, exist_ok=True)
        # 取流计时开着（MIHOME_CAMERA_TIMING=1）时默认用 trace：
        # LoadingMedia 那几秒只能靠 go2rtc 的 RTSP 请求行（DESCRIBE/SETUP/PLAY）拆开。
        # 平时（计时关闭）是 warn；只想看 go2rtc 自己的日志可单独 MIHOME_GO2RTC_LOG=debug。
        level = os.environ.get("MIHOME_GO2RTC_LOG", "").strip()
        if not level:
            level = "trace" if timing.on else "warn"
        lines = [
            "log:",
            f"  level: {level}",
            "api:",
            f'  listen: "127.0.0.1:{self.api_port}"',
            "rtsp:",
            f'  listen: "127.0.0.1:{self.rtsp_port}"',
            "xiaomi:",
            f'  "{self.user_id}": "{self.pass_token}"',
        ]
        streams: list[str] = []
        for src in self._sources.values():
            if not src.online:
                continue
            streams.append(f'  "{self.stream_name(src.did)}":')
            streams.append(f'    - "{self._stream_url(src)}"')
        if streams:
            # 一条都没有时别写 `streams:`——YAML 里那是 null，go2rtc 会当成配置错误。
            # 只预热进程（`prepare`）时就是这种情形，源靠后面 PUT 热加。
            lines.append("streams:")
            lines.extend(streams)
        cfg = self._workdir / "go2rtc.yaml"
        cfg.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(cfg, 0o600)
        except OSError:
            pass
        return cfg

    # -- 启停 ------------------------------------------------------------
    def start(self, sources: Sequence[CameraSource]) -> None:
        if self.running:
            return
        self.epoch += 1
        self._seek_cap = None
        self._sources = {s.did: s for s in sources}
        self.api_port = _pick_port(API_PORT)
        self.rtsp_port = _pick_port(RTSP_PORT, span=40)
        # 端口可能和 api 撞，避开
        if self.rtsp_port == self.api_port:
            self.rtsp_port = _pick_port(self.rtsp_port + 1, span=40)
        cfg = self._write_config()
        timing.mark(
            "go2rtc 配置写好",
            f"api={self.api_port} rtsp={self.rtsp_port}",
        )

        flags = 0
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # 上一次的日志先留一份：go2rtc 的 "为什么拨不通" 只在它自己的日志里写
        # （形如 ``WRN [rtsp] error="streams: ..." stream=cam_x``），而 RTSP 客户端
        # 那边只会收到一个 404。用 ``wb`` 直接清空的话，用户一重启程序证据就没了
        # （2026-12-02 真机：回放一直 404，日志 0 字节，无从下手）。
        try:
            if self._log_path.exists() and self._log_path.stat().st_size:
                self._log_path.replace(self._log_path.with_suffix(".prev.log"))
        except OSError:
            pass
        try:
            with open(self._log_path, "wb") as log:
                self._proc = subprocess.Popen(
                    [str(self.binary), "-config", str(cfg)],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    cwd=str(self._workdir),
                    creationflags=flags,
                )
        except OSError as exc:
            self._proc = None
            raise CameraError(f"go2rtc 启动失败：{exc}", "start") from exc
        timing.mark("go2rtc 子进程已拉起", f"pid={self._proc.pid}")
        # 把 go2rtc 自己的日志行镜像进主计时日志；探针关掉时 watch_log 直接返回
        timing.watch_log(self._log_path)
        timing.mark("go2rtc 日志文件", str(self._log_path))

        self._write_record()

        deadline = time.time() + START_TIMEOUT
        # 探测 /api/streams 而不是 /api：万一端口被别的 go2rtc 占着，只有看到
        # 我们自己登记的流才算"起来了"，否则会拿别人的实例去取流、报错还看不懂
        probe = f"http://127.0.0.1:{self.api_port}/api/streams"
        want = self._stream_names()
        while time.time() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                tail = self.tail_log()
                self.stop()
                raise CameraError(f"go2rtc 启动后立即退出。{tail}", "start")
            try:
                with urllib.request.urlopen(probe, timeout=1) as resp:
                    if resp.status == 200:
                        body = json.loads(resp.read() or b"{}")
                        if want <= set(body):
                            # API 比协议模块先就绪：`xiaomi` 排在 init 列表靠后，
                            # 这时候发来的 RTSP 请求会撞上"handler 还没注册"、报
                            # unsupported scheme。等一小会儿比再探一次端点更省事。
                            time.sleep(0.3)
                            timing.mark(
                                "go2rtc /api 就绪",
                                f"api={self.api_port} rtsp={self.rtsp_port}",
                            )
                            self._live = want
                            return
            except (urllib.error.URLError, OSError, ValueError):
                time.sleep(0.2)
            else:
                time.sleep(0.2)
        timing.mark("go2rtc 启动超时", f"{START_TIMEOUT:.0f}s")
        self.stop()
        raise CameraError(
            f"go2rtc 在 {START_TIMEOUT:.0f} 秒内没有就绪。{self.tail_log()}", "start"
        )

    def restart(self, sources: Sequence[CameraSource]) -> None:
        self.stop()
        self.start(sources)

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        self._live.clear()
        if proc is None:
            return
        timing.mark("go2rtc 子进程停止")
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                # 进程已经自己退了，或者系统拒绝结束它——都没有可补救的动作
                self._proc = None
        self._forget_record(proc)

    # -- 进程记录 --------------------------------------------------------
    def _record_path(self) -> Path:
        return self._workdir / PIDFILE

    def _write_record(self) -> None:
        """落一份 pid 记录，供下次启动清理孤儿进程。正常退出会删掉。"""
        proc = self._proc
        if proc is None:
            return
        try:
            self._record_path().write_text(
                json.dumps(
                    {
                        "pid": proc.pid,
                        "api_port": self.api_port,
                        "rtsp_port": self.rtsp_port,
                        "config": str(self._workdir / "go2rtc.yaml"),
                    }
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    def _forget_record(self, proc: subprocess.Popen[bytes] | None = None) -> None:
        """只删自己那条：pid 对不上就别动，免得把别人写的记录删了。"""
        path = self._record_path()
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if proc is not None and int(info.get("pid") or 0) != proc.pid:
            return
        path.unlink(missing_ok=True)

    # -- 排障 ------------------------------------------------------------
    def tail_log(self, lines: int = 6) -> str:
        """日志末尾几行，用于把"为什么没起来"说出来。凭据不落日志。"""
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        picked = [ln.strip() for ln in text.splitlines() if ln.strip()][-lines:]
        return "｜".join(picked)

    def last_stream_error(self, did: str, window: float = 90.0) -> str:
        """这条流最近一次 producer 报错，用 go2rtc 自己的话。

        为什么非要有它：go2rtc 在 RTSP 的 ``DESCRIBE`` 里**同步**拨号
        （``Stream.AddConsumer`` → ``prod.Dial()``），拨不通就直接回 404
        —— 2026-12-02 实测：真源拨号失败也是 0.5 秒回 404，和不存在的流长得
        一模一样。客户端（Qt/FFmpeg）只能把它压成
        ``Invalid data found when processing input``，真正的原因（换票 401、
        MISS 握手超时、中继断开）只写在 go2rtc 日志里。

        形如 ``23:09:17 WRN [rtsp] error="streams: 401 Unauthorized" stream=cam_1``。
        只认 ``window`` 秒内的：日志是整个进程共用的，上一次的错不能让这次背锅。
        """
        name = self.stream_name(did)
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        now = datetime.now()
        for line in reversed(text.splitlines()[-400:]):
            if f"stream={name}" not in line or "error=" not in line:
                continue
            age = _log_age(line, now)
            if age is not None and age > window:
                return ""
            tail = line.split("error=", 1)[1].strip()
            if tail.startswith('"'):
                end = tail.find('"', 1)
                if end > 0:
                    return tail[1:end].strip()
            cut = tail.find(" stream=")
            return (tail[:cut] if cut > 0 else tail).strip()
        return ""

    def recent_failure(self, window: float = 20.0) -> str:
        """最近 ``window`` 秒内日志里有没有"流被对端掐断"。

        返回 ``"eof"``（设备断开 / 观看位被占满）或空串。只认新鲜记录：日志是整个
        进程共用的，昨天那条 EOF 不能让今天的错误背锅。
        """
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        now = datetime.now()
        for line in reversed(text.splitlines()[-200:]):
            if not any(mark in line for mark in _FAILURE_MARKS):
                continue
            age = _log_age(line, now)
            if age is None or age <= window:
                return "eof"
        return ""


class CameraService:
    """进程级单例：一个 go2rtc 实例服务所有摄像头。"""

    def __init__(self) -> None:
        self._runtime: Go2rtcRuntime | None = None
        self._binary: Path | None = None
        self._cleaned_stale = False
        #: 远程会话**按设备各一条**（2026-11-19 从单槽改多槽）：监控页要同屏多路，
        #: 而换一台设备就掐掉上一台的 relay 等于多路永远只有一路。每台设备仍有
        #: 3 个观看位的限制，但那是设备侧的，不同设备之间互不相干。
        #: 端口由 ``relay._bind_udp`` 从 32108 往后找空位，多条会话天然不撞。
        self._relays: dict[str, relay.RelaySession] = {}
        #: ``release`` 之后 relay 还留着的定时器（见 ``_idle_relay``）
        self._idle_relays: dict[str, threading.Timer] = {}
        # 详情页与卡片墙会从不同线程调 open/release（墙面取址在工作线程）。
        # ``open`` 可能阻塞数秒，串行是预期——宁可让墙面多等一会儿，也不能让
        # 两条会话同时改 go2rtc 的源、互相把 relay 抢掉。
        self._lock = threading.RLock()
        #: 每个 did 的一次"打开意图"编号。``release`` 在锁忙时会转后台延迟释放，
        #: 释放前比对编号：期间用户又重开了这一路，这次迟到的释放就作废，免得把
        #: 刚建好的流删掉（UI 线程绝不能等锁，详见 ``release``）。
        self._relay_gen: dict[str, int] = {}
        #: 每个 did 一条读索引串行锁。读索引不再持全局锁跨 MISS 读取，但同一台
        #: 设备仍然只能同时读一条（设备只认一条会话），用它保证串行。
        self._index_locks: dict[str, threading.Lock] = {}
        #: 这一路用过的**回放** relay 端口。go2rtc 旧构建的换票缓存键是
        #: ``did|host``，直播和回放共用；回放票里带 start/duration，直播拿到它会
        #: 直接放出几天前的录像（2026-12-03 真机）。直播开流时避开这些端口，
        #: 让它命中不到回放票；端口范围只有 20 个，集合天然有界。
        self._pvr_ports: dict[str, set[int]] = {}
        #: 这个 go2rtc 构建带不带云台接口；None = 还没问过
        self._ptz_ok: bool | None = None
        #: 带不带存储卡回放接口（四补丁构建才有）；None = 还没问过
        self._playback_ok: bool | None = None

    @property
    def available(self) -> bool:
        return find_binary() is not None

    @property
    def binary(self) -> Path | None:
        return find_binary()

    @property
    def epoch(self) -> int:
        """go2rtc 子进程已经是第几次起来了；没起来时是 0。

        监控页拿它给"预热好的 RTSP 地址"打标签：RTSP 端口是动态挑的
        （``_pick_port``），一次重启就可能换号，旧地址直接连会失败。所以缓存的
        地址只在这个值没变时可信——变了就重新 ``open()``，不猜。
        """
        runtime = self._runtime
        return runtime.epoch if runtime is not None else 0

    def open(
        self,
        client: Any,
        node: Any,
        *,
        guard: Any = None,
        playback: tuple[int, int] | None = None,
    ) -> str:
        """加锁的公开入口；``guard`` 在真正动 relay / go2rtc 前再确认一次是否还需取流。

        卡片墙的取址在工作线程里跑，用户可能刚点播放就进了详情页。``guard``
        在拿到锁之后才调用，所以"墙面的旧任务"不会在详情页已经接管 relay 之后
        再改一次 go2rtc 的源。

        ``playback=(段起点, 段时长)`` 让这一路直接以回放模式起流：流名和 RTSP 地址
        都不变，观看位也还是那一个（看回放时直播必然断）。

        2026-12-02 起通道只有一条：**远程中继**。以前那个 ``remote=`` 参数连同内部
        的局域网分支一起删了。
        """
        with self._lock:
            if guard is not None and not guard():
                raise CameraError("取流已取消", "cancelled")
            did = str(getattr(node, "did", "") or "")
            if did:
                # 每次打开都算一次新的意图：迟到的 release 靠这个编号判断自己
                # 是不是已经过时了。
                self._relay_gen[did] = self._relay_gen.get(did, 0) + 1
            return self._open(client, node, playback=playback)

    def _open(
        self,
        client: Any,
        node: Any,
        *,
        playback: tuple[int, int] | None = None,
    ) -> str:
        """确保 go2rtc 已带这台摄像头启动，返回本机 rtsp 地址。

        先建立（或复用）relay 会话，把 go2rtc 的源指到本机代理；地址不走局域网。
        """
        timing.mark("取流 open 开始", "远程中继")
        # 必须在 go2rtc 启动前做：旧构建会把文件里的票读进内存，启动后再删就没用了。
        _purge_playback_tickets()
        model = str(getattr(node, "model", "") or "")
        is_cam = is_camera(model)
        video_node = bool(getattr(node, "video_capable", False))
        if not (is_cam or video_node):
            raise CameraError("这不是摄像头", "not_camera")
        if not bool(getattr(node, "online", True)):
            raise CameraError(
                "设备离线，无法取流" if is_cam else LOCK_OFFLINE_MESSAGE,
                "offline",
            )
        localip = str(getattr(node, "localip", "") or "")

        binary = find_binary()
        if binary is None:
            raise CameraError(missing_binary_hint(), "no_binary")

        auth = getattr(client.raw(), "auth_data", {}) or {}
        user_id = str(auth.get("userId", "") or "")
        pass_token = str(auth.get("passToken", "") or "")
        if not user_id or not pass_token:
            raise CameraError("登录凭据不完整，请重新扫码登录", "auth")

        if not self._cleaned_stale:
            # 上次是崩溃/强杀退出的：先把那个还活着、占着端口的 go2rtc 收掉，
            # 否则这次会漂到 1985/8555，开几次攒几个
            self._cleaned_stale = True
            cleanup_stale()

        did = str(getattr(node, "did", ""))
        rt = self._runtime
        if playback is None and rt is not None and rt.running and rt.is_playback(did):
            # 从回放切回直播：设备侧的回放 MISS 会话不会因为 go2rtc 删流就立刻
            # 释放，复用同一条中继隧道去拨直播会被当成"还有一条在推"，一直拨不上
            # （2026-12-03 真机：Qt 只报 ``Invalid data found``）。这里先删回放流、
            # 关隧道（relay 关闭会发 MSG_CLOSE），下面重新建一条新隧道。
            #
            # 放在 ``_open`` 里而不是只放在关窗路径上：详情页的 ``open()`` 和窗口
            # 的收尾线程是并发的，谁先拿到锁都可能，必须让"切回直播"这条路径自己
            # 保证换隧道，才能做到与顺序无关。
            old = self._relays.get(did)
            if old is not None:
                # 记住回放用过的端口：旧 go2rtc 的换票缓存按 did|host 共享，
                # 直播若命中回放票就会放出几天前的录像。
                self._pvr_ports.setdefault(did, set()).add(old.port)
            rt.drop_source(did)
            # 让 producer 先把 MSG_CLOSE 发出去，再关隧道（见 ``_DROP_GAP``）
            time.sleep(_DROP_GAP)
            self._close_relay(did)
            timing.mark("切回直播：换新隧道", did)
        avoid = self._pvr_ports.get(did, set()) if playback is None else set()
        if avoid:
            existing = self._relays.get(did)
            if existing is not None and existing.port in avoid:
                self._close_relay(did)
        bind_port = relay.DEFAULT_BIND_PORT
        if playback is None:
            for offset in range(relay.BIND_SPAN):
                if bind_port + offset not in avoid:
                    bind_port += offset
                    break
        try:
            session = self._ensure_relay(client, did, bind_port=bind_port)
        except CameraError as exc:
            # 门锁非实时档 / 未联网：云端 ``miss_get_vendor`` 0.2 秒就回 code=-106，
            # 走不到 relay 握手（2026-12-15 4 Pro 实测）。翻成能照着做的一句话，
            # 别显示"远程取流授权被拒绝（code=-106）"这种看不懂的报错。
            if (not is_cam) and video_node and "-106" in str(exc):
                timing.mark("门锁未在实时档（-106）", str(exc))
                raise CameraError(LOCK_STANDBY_MESSAGE, "lock_standby") from exc
            raise
        if playback is not None:
            # 回放换来的票带 start/duration，记下这条隧道端口，直播绕开它。
            self._pvr_ports.setdefault(did, set()).add(session.port)
        timing.mark("relay 通道就绪", f"proxy=127.0.0.1:{session.port}")
        src = CameraSource(
            did=did,
            model=model,
            localip=localip,
            name=str(getattr(node, "name", "") or ""),
            online=True,
            remote=True,
            host="127.0.0.1",
            port=session.port,
        )

        if self._runtime is None or not self._runtime.running or self._binary != binary:
            timing.mark("go2rtc 首次启动")
            self._stop_runtime()  # 旧实例必须先收掉，否则会漏一个进程和两个端口
            self._runtime = Go2rtcRuntime(binary, user_id, pass_token)
            self._binary = binary
            self._runtime.start([src])
        elif self._runtime.user_id != user_id or self._runtime.pass_token != pass_token:
            # 重新登录过：配置里的 passToken 要跟着换，否则下一次启动会用旧凭据
            timing.mark("go2rtc 重启：登录凭据变化")
            self._stop_runtime()
            self._runtime = Go2rtcRuntime(binary, user_id, pass_token)
            self._binary = binary
            self._runtime.start([src])
        else:
            current = {s.did: s for s in self._runtime.sources}.get(did)
            # 配置里那条源不一定还在这个进程里：``release`` 关中继时会把它 DELETE
            # 掉（生产者要跟着停，否则会留着连已关掉的端口）。所以两个条件都要满足
            # 才算"能直接复用"。
            if (
                _same_source(current, src)
                and self._runtime.has_stream(did)
                and playback is None
                # 这一路还停在回放源（xiaomipvr://）时不能复用：回放窗口关掉后
                # 换回直播是后台线程，可能还没轮到；直接复用会拿回放流当直播播。
                and not self._runtime.is_playback(did)
            ):
                timing.mark("go2rtc 复用现有流")
                return self._runtime.url(did)
            # 单流级增删，不重启进程：监控页多路同屏时，开一路不能把别的路踢黑。
            timing.mark(
                "go2rtc 热加取流源"
                if current is None
                else ("go2rtc 切回放源" if playback else "go2rtc 热更取流源")
            )
            self._runtime.set_source(src, playback=playback)
        url = self._runtime.url(src.did)
        timing.mark("RTSP 地址下发", url)
        return url

    # -- 进程预热 --------------------------------------------------------
    def warm(self, client: Any) -> bool:
        """把 go2rtc 子进程提前拉起来（**只起进程，不登记任何源**）。

        2026-12-02 起只走远程中继，"预置源"这件事本身没有意义了：源的地址要现建
        relay 才知道，给 N 台各建一条 relay 反而白占端口和云端会话。所以这里只剩
        原来就有的两件好事——清掉上次崩溃留下的旧进程，把子进程和换票缓存暖起来。

        为什么还值得做：2026-11-28 掐表，程序启动 3 s 后再开同一台摄像头，首帧
        3.45 s；把 go2rtc 提前起来（并让它后台把云端换票做好）后 2.61 s。真正省的
        是"进程启动 0.85 s + 换票 0.7 s"这两段。只做一次，失败不影响任何功能。

        返回 ``True`` = 进程在跑（新起的或原来就在），``False`` = 缺条件（没二进制 /
        凭据不全）。
        """
        with self._lock:
            binary = find_binary()
            if binary is None:
                return False
            # go2rtc 一起来就会把换票缓存读进内存：必须先清旧回放票，再启动。
            _purge_playback_tickets()
            if not self._cleaned_stale:
                self._cleaned_stale = True
                cleanup_stale()
            auth = getattr(client.raw(), "auth_data", {}) or {}
            user_id = str(auth.get("userId", "") or "")
            pass_token = str(auth.get("passToken", "") or "")
            if not user_id or not pass_token:
                return False
            runtime = self._runtime
            if (
                runtime is not None
                and runtime.running
                and self._binary == binary
                and runtime.user_id == user_id
                and runtime.pass_token == pass_token
            ):
                return True
            self._stop_runtime()
            self._runtime = Go2rtcRuntime(binary, user_id, pass_token)
            self._binary = binary
            self._runtime.start([])
            timing.mark("go2rtc 进程预热", "只起进程，不登记源")
            return True

    # -- relay 会话 ------------------------------------------------------
    def _ensure_relay(
        self, client: Any, did: str, *, bind_port: int = relay.DEFAULT_BIND_PORT
    ) -> relay.RelaySession:
        """这台设备复用自己那条会话；没有 / 不能用时才新建。

        **不能跨设备复用**：会话里带着 vendor 授权和 P2P id，是绑死一台摄像头的。
        以前只有一个槽，换设备就得关掉旧的；现在按 did 分开存，多路同屏才互不干扰。
        """
        session = self._relays.get(did)
        if session is not None and session.usable:
            # 闲置到期前又被打开：把那个关闭定时器撤掉，别刚复用就被关
            self._cancel_idle_relay(did)
            timing.mark("复用 relay 会话", f"port={session.port}")
            return session
        self._close_relay(did)
        timing.mark("申请远程 P2P 授权")
        try:
            # 借用 Client 的串行锁：Session 不是线程安全的，不能和轮询并发打请求
            vendor = client.locked(
                lambda: relay.request_vendor(client.raw(), did)
            )
            timing.mark("创建 relay 会话")
            session = relay.RelaySession(vendor, bind_port=bind_port)
            session.start()
        except relay.RelayError as exc:
            timing.mark("relay 启动失败", str(exc))
            raise CameraError(str(exc), f"relay_{exc.kind}") from exc
        except OSError as exc:
            timing.mark("relay 启动失败", str(exc))
            raise CameraError(f"远程中继启动失败：{exc}", "relay") from exc
        self._relays[did] = session
        timing.mark("relay 会话可用", f"port={session.port}")
        return session

    def _close_relay(self, did: str = "") -> None:
        """关掉一条远程会话；``did`` 为空时全部关掉（程序退出 / 停服务）。"""
        if did:
            self._cancel_idle_relay(did)
            session = self._relays.pop(did, None)
            if session is not None:
                timing.mark("释放 relay 会话", did)
                session.close()
            return
        for key in list(self._relays):
            self._close_relay(key)
        for key in list(self._idle_relays):
            self._cancel_idle_relay(key)

    def release(self, did: str = "") -> None:
        """界面不再观看（关闭详情页 / 闲置释放）：放掉这台设备的远程会话。

        ``did`` 为空 = 全部放掉（退出前的统一收尾）。

        **流立刻删、隧道留一小会儿**（2026-12-02 晚改）：只走远程之后，每条 relay
        都要现做云端授权 + 2–4 秒 UDP 握手，而"关掉页面又点开"是最常见的动作。
        所以这里只把流从 go2rtc 删掉（为什么要删见下），relay 走 ``_idle_relay``
        挂一个 TTL，期间重开直接复用——重复打开从 6–10 秒变成 3–4 秒。

        **为什么流要立刻删**（2026-11-29 实测）：中继一断，那条源的生产者就废了
        ——它的 CS2 连的是已经关掉的端口，而源 URL 一个字没变，下一次取流会命中
        "复用现有流"，消费者一个包都收不到，要等 60 s 才自己缓过来（实测 62.6 s）。
        现在换成单流级 DELETE（实测 27 ms）：生产者跟着停，别的路一个包都不掉，
        下次取址再 PUT 一条新的。

        删除放在服务锁里**同步**做：后台删会和"用户马上又点开"撞车——PUT 刚把
        新流建好，迟到的 DELETE 又把它删了。

        **调用方可能就在 UI 线程**（关回放窗口、详情页切换都会走到这里），所以
        锁忙时绝不阻塞：只做一次非阻塞 ``acquire``，拿不到就丢给后台线程等锁，
        并用 ``_relay_gen`` 保证迟到的那次释放不会删掉期间重开的新流。
        """
        if not did:
            with self._lock:
                self._close_relay()
            return
        gen = self._relay_gen.get(did, 0)
        if not self._lock.acquire(blocking=False):
            threading.Thread(
                target=self._release_when_idle, args=(did, gen), daemon=True
            ).start()
            return
        try:
            self._release_locked(did)
        finally:
            self._lock.release()

    def _release_when_idle(self, did: str, gen: int) -> None:
        """后台补一次释放（调用方持锁时用）。期间重开过就作废。"""
        if not self._lock.acquire(timeout=60.0):
            return
        try:
            if self._relay_gen.get(did, 0) != gen:
                timing.mark("延迟释放作废", f"{did} 期间已重新打开")
                return
            self._release_locked(did)
        finally:
            self._lock.release()

    def _release_locked(self, did: str) -> None:
        """释放一台设备（调用方持锁）。"""
        if did not in self._relays:
            return
        runtime = self._runtime
        if runtime is not None and runtime.running:
            runtime.drop_source(did)
        self._idle_relay(did)

    def reset_relay(self, did: str) -> None:
        """立刻关掉这一路的 relay（不等闲置 TTL），并把流一起删掉。

        读索引重试、回放换段重开都走它：``release()`` 现在会把 relay 留 120 秒，
        而这两种场景要的正是一条**新**隧道——半死的会话（握手完成、上游已断）
        在上面再试一次只会再超时。

        删流与关 socket 之间必须留 ``_DROP_GAP``：那条流的生产者关闭时才发
        MSG_CLOSE，紧接着关 socket 会让消息丢掉，设备以为会话还在（见该常量）。
        """
        with self._lock:
            runtime = self._runtime
            if runtime is not None and runtime.running:
                runtime.drop_source(did)
            time.sleep(_DROP_GAP)
            self._close_relay(did)

    def _idle_relay(self, did: str) -> None:
        """让一条 relay 闲置 ``RELAY_IDLE_SECONDS`` 秒后再关（调用方持锁）。"""
        self._cancel_idle_relay(did)
        timer = threading.Timer(RELAY_IDLE_SECONDS, self._expire_relay, args=(did,))
        timer.daemon = True
        self._idle_relays[did] = timer
        timer.start()
        timing.mark("relay 转入闲置", f"{did} · {RELAY_IDLE_SECONDS:.0f} 秒后关")

    def _cancel_idle_relay(self, did: str) -> None:
        timer = self._idle_relays.pop(did, None)
        if timer is not None:
            timer.cancel()

    def _expire_relay(self, did: str) -> None:
        with self._lock:
            if self._idle_relays.pop(did, None) is None:
                return  # 期间被重开或已经被收掉
            if did not in self._relays:
                return
            timing.mark("relay 闲置到期", did)
            self._close_relay(did)

    def _stop_runtime(self) -> None:
        if self._runtime is not None:
            timing.mark("停止 go2rtc 子进程")
            self._runtime.stop()
        self._runtime = None

    def shutdown(self) -> None:
        # 退出路径上**不能无限等锁**：后台的 ``open()`` 可能正握着它做 relay
        # 握手（正常 2–4 秒，不通时 20 秒）。用户从托盘退出时会看到"点了没反应"，
        # 和"关回放窗口卡死"是同一类事故（2026-12-02 真机）。拿不到锁就只收
        # go2rtc 子进程、跳过 relay——进程马上就没了，socket 交给 OS 回收，
        # 比让界面卡住好。
        if not self._lock.acquire(timeout=2.0):
            timing.mark("程序退出：取流服务忙，只收子进程")
            runtime = self._runtime
            if runtime is not None:
                runtime.stop()
            return
        try:
            timing.mark("程序退出：收 go2rtc 与 relay")
            self._stop_runtime()
            self._close_relay()
        finally:
            self._lock.release()

    def stream_hint(self) -> str:
        """画面中断的"人话"解释；判断不出来就给空串，让控件用默认文案。"""
        for session in self._relays.values():
            hint = session.hint()
            if hint:
                return hint
        rt = self._runtime
        if rt is None or not rt.running:
            return ""
        if rt.recent_failure() == "eof":
            return "画面中断：观看位可能已满（最多 3 路）"
        return ""

    # -- 云台 ------------------------------------------------------------
    def ptz_supported(self) -> bool:
        """这个 go2rtc 构建带不带云台接口。

        只有**自建版**有（``go2rtc-ptz.patch``）：这台机型的 MIoT 规格里没有 ptz
        服务，云台只能走取流那条 MISS 连接的 ``0x112``，得由 go2rtc 发。官方构建
        没有这条路由（404），界面据此把方向键整块隐藏。

        结论按构建缓存一次（同一个二进制不会中途变），但**连不上不缓存**——
        go2rtc 可能刚重启，下次进页面再问。
        """
        if self._ptz_ok is not None:
            return self._ptz_ok
        rt = self._runtime
        if rt is None or not rt.running or not rt.api_port:
            return False
        url = f"http://127.0.0.1:{rt.api_port}/api/xiaomi/ptz"
        try:
            with urllib.request.urlopen(url, timeout=0.8) as resp:
                reply = json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                # 官方构建：根本没有这条路由，不必每次进页面再问一遍
                self._ptz_ok = False
            return False
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return False
        self._ptz_ok = bool(reply.get("ok"))
        return self._ptz_ok

    def playback_state(self) -> str:
        """这个 go2rtc 构建带不带存储卡回放接口：``"yes"`` / ``"no"`` / ``"idle"``。

        只有四补丁的自建构建有（``go2rtc-playback.patch``）。官方构建没有这条
        路由（404），界面据此给出明确提示，而不是让用户点到一半才发现。

        ``"idle"`` 是"取流服务还没起来、问不出来"，**不等于不支持**——这两种
        情况该跟用户说的话完全不同（一个要他换组件，一个只要等画面出来），
        所以必须分开。跟云台一样按构建缓存一次，但 idle 与探测失败都不缓存。
        """
        if self._playback_ok is not None:
            return "yes" if self._playback_ok else "no"
        rt = self._runtime
        if rt is None or not rt.running or not rt.api_port:
            return "idle"
        # 故意用一个不存在的流名：带这条路由时会回 200 + {"ok":false}，
        # 官方构建回 404。这样不会顺便去碰任何真实设备。
        url = f"http://127.0.0.1:{rt.api_port}/api/xiaomi/records?name=__probe__"
        try:
            with urllib.request.urlopen(url, timeout=1.2) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                self._playback_ok = False
                return "no"
            return "idle"
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return "idle"
        self._playback_ok = True
        return "yes"

    def playback_supported(self) -> bool:
        """只要"能回放"这一个答案时的快捷方式（``playback_state() == "yes"``）。"""
        return self.playback_state() == "yes"

    def ptz(self, did: str, op: int) -> bool:
        """发一条云台指令（1 左 / 2 右 / 3 上 / 4 下 / 5 校准），返回是否受理。

        一次一条、单步：连续转动由界面按 220ms 补发，这里不做队列。
        指令走的是**正在取流的那条连接**，所以没在播放时会被 go2rtc 拒
        （``stream has no ptz producer``）——那是预期，不是错误。
        """
        rt = self._runtime
        if rt is None or not rt.running or not rt.api_port or not did:
            return False
        if op not in PTZ_OPS:
            return False
        name = Go2rtcRuntime.stream_name(did)
        url = (
            f"http://127.0.0.1:{rt.api_port}/api/xiaomi/ptz"
            f"?name={urllib.parse.quote(name)}&op={op}"
        )
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                reply = json.loads(resp.read().decode("utf-8") or "{}")
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            timing.mark("云台指令失败", f"op={op} {exc}")
            return False
        if not reply.get("ok"):
            timing.mark("云台指令被拒", f"op={op} {reply.get('error', '')}")
            return False
        timing.mark("云台指令", f"op={op}")
        return True

    # -- 存储卡回放 ------------------------------------------------------
    def prepare_index(self, client: Any, node: Any) -> None:
        """读索引前把这一路重新铺回 go2rtc（只登记，不取流）。

        为什么非要有这一步：``GET /api/xiaomi/records`` 是先用 ``streams.Get(name)``
        找流、再在源里挑 ``xiaomi://`` 前缀的地址（见补丁 ``apiRecords``）。流不在
        就直接回 ``unknown stream: cam_<did>``。而流很容易不在——

        * 关掉详情页画面时会 ``playbacks().release()``，那会把 relay 一起关，
          ``CameraService.release`` 顺手把流删了（2026-11-29 的 60 s 卡顿修复）；
        * 刚点开回放窗口、详情页还没起过流，进程里根本没有这条流。

        只有远程一条通道，所以"铺回去"就是走一次 ``open()``：复用或新建 relay，
        再把这一路的直播源 PUT 进 go2rtc。没人在看，PUT 完 producer 也不会拨号。
        """
        did = str(getattr(node, "did", "") or "")
        if not did:
            raise CameraError("缺少设备 did", "unknown_device")
        rt = self._runtime
        with self._lock:
            if rt is not None and rt.running and rt.has_stream(did) and not rt.is_playback(did):
                return  # 已经在，而且是直播源：读索引直接可用
        # 不在锁里做握手：``open()`` 内部自己会拿锁串行化，而这里再持一层锁
        # 会把 2–20 秒的 relay 握手暴露给所有调用方（UI 线程的 release 就在
        # 其中）。锁只用来做上面那个快速判断。
        self.open(client, node)

    def records(self, did: str) -> list[RecordSegment]:
        """读这台设备的存储卡录像索引（一次读全，实测 0.75 秒 / 覆盖 5.9 天）。

        只读索引、不取流：go2rtc 那边建一条短连接读完就关，占用观看位一两秒。
        调用前应保证流已登记且是直播源（见 ``prepare_index``）。
        """
        rt = self._runtime
        if rt is None or not rt.running:
            raise CameraError("取流服务没有在运行", "not_running")
        if not did:
            raise CameraError("缺少设备 did", "unknown_device")
        if not rt.has_stream(did):
            raise CameraError("取流服务里没有这一路，先重新打开画面", "unknown_stream")
        if rt.is_playback(did):
            raise CameraError("这一路正在放回放，先停下再重读列表", "busy_playback")
        with self._lock:
            # 读索引必须独占这条 MISS 会话：设备同一时刻只认一条，另开一条去读
            # 就是 20 秒零响应。所以不看"有没有消费者"，直接把流 DELETE + PUT
            # 一遍（实测 27 ms，没有消费者的流不会拨号）——只看消费者会漏掉
            # "刚停了画面、producer 还挂着"的那几秒（2026-12-02 真机就卡在这）。
            index_lock = self._index_locks.setdefault(did, threading.Lock())
            if rt.has_stream(did):
                rt.detach(did)
        # 真正的读（最长 20 秒）**不持全局锁**：UI 线程的 release 不能在这里排队
        # 干等。同一台设备用一条专用锁串行，避免两次读取各开一条 MISS 会话。
        with index_lock:
            return rt.records(did)

    def is_playback(self, did: str) -> bool:
        """这一路现在是不是回放源。

        回放窗口用它决定"换段"怎么走：已经是回放源就优先热跳，不要 DELETE+PUT
        重起一条——重起等于新开一条 MISS 会话，设备同一时刻只认一条，新的那条会
        一直卡在初连直到超时（2026-12-02 真机表现是"回放一直在加载"）。
        """
        rt = self._runtime
        return bool(rt is not None and rt.running and rt.is_playback(did))

    def last_stream_error(self, did: str) -> str:
        """这一路最近一次失败的原因（人话）；说不出来就返回空串。

        go2rtc 把 producer 拨号失败一律变成 RTSP 404，客户端只能看到
        ``Invalid data found``。真正的原因在 go2rtc 自己的日志里，这里读出来
        翻译一次，界面就能说"设备没应答"而不是"无法打开画面"。
        """
        rt = self._runtime
        if rt is None or not rt.running:
            return ""
        raw = rt.last_stream_error(did)
        if not raw:
            return ""
        timing.mark("go2rtc 侧失败原因", raw)
        return explain_stream_error(raw)

    def tail_go2rtc(self, lines: int = 8) -> str:
        """go2rtc 日志末尾几行。排障用：回放打不开时写进 camera.log。

        用户机器上"回放一直转圈"这类问题，界面上永远只有一个
        ``Invalid data found``；真正的原因只在 go2rtc 自己的日志里，而那份
        日志以前每次启动都会被清空（现在留一份 ``.prev.log``）。
        """
        rt = self._runtime
        if rt is None:
            return ""
        return rt.tail_log(lines)

    def jump_playback(
        self,
        did: str,
        start: int,
        duration: int,
        offset: int = 0,
        *,
        timeout: float = 3.0,
    ) -> bool:
        """在当前回放流上直接换段（热跳，实测 0.46–0.53 秒）。

        ``offset`` 是段内偏移（秒）；非 0 需要新版取流组件，先用
        ``seek_supported`` 判断。返回 False 表示现在没有在跑的回放 producer
        （还没起流 / 刚换回直播），调用方改走 ``open(..., playback=...)``。
        """
        rt = self._runtime
        if rt is None or not rt.running or not did:
            return False
        return rt.jump_playback(did, start, duration, offset, timeout=timeout)

    def seek_supported(self, did: str) -> bool:
        """当前取流组件支不支持回放段内 offset 跳转。"""
        rt = self._runtime
        if rt is None or not rt.running or not did:
            return False
        return rt.seek_supported(rt.stream_name(did))

    def set_live(self, did: str) -> None:
        """把这一路从回放换回直播（还是同一个观看位、同一个流名）。

        **只在确实是回放源时才换**：关回放窗口时这一步是甩到后台线程的，可能
        在新一轮回放已经起播之后才轮到。无条件 DELETE+PUT 会把正在播的 RTSP
        连接直接掐断（Qt 那边只报 ``Demuxing failed``，go2rtc 侧看不到错误）。
        """
        with self._lock:
            rt = self._runtime
            if rt is None or not rt.running:
                return
            if not rt.is_playback(did):
                return
            try:
                rt.set_live(did)
            except CameraError as exc:
                timing.mark("切回直播失败", str(exc))

    def leave_playback(self, did: str) -> bool:
        """回放窗口关闭：若这一路还是回放源，删流并**关掉这条 relay**。

        为什么不能只 ``set_live``（2026-12-03 真机日志定位）：回放 producer 结束
        时只关 socket、不发 MSG_CLOSE，设备要靠自己超时才放掉 MISS 会话；而换回
        直播如果复用同一条中继隧道，设备仍把新连接当成"另一条在推"，直播一直拨
        不上（Qt 只报 ``Invalid data found``，go2rtc 侧没有错误行）。关隧道会由
        relay 发 MSG_CLOSE，设备立刻释放会话；下一次 ``open()`` 用新隧道重建直播源。

        只在这个窗口确实留下回放源时才动手：只是读了列表、或用户已经又开了回放
        窗口，都不该拆别人的隧道。
        """
        if not did:
            return False
        with self._lock:
            rt = self._runtime
            if rt is None or not rt.running or not rt.is_playback(did):
                return False
            session = self._relays.get(did)
            if session is not None:
                # 记下回放端口：下次直播开流要绕开它，别命中回放的换票缓存。
                self._pvr_ports.setdefault(did, set()).add(session.port)
            rt.drop_source(did)
            time.sleep(_DROP_GAP)  # 先让 MSG_CLOSE 发出去，再关 socket（见 _DROP_GAP）
            self._close_relay(did)
            timing.mark("退出回放：关掉旧隧道", did)
            return True

    def yield_device(self, did: str) -> bool:
        """把设备让给另一处播放器：删掉这一路的流，并关掉 relay（发 MSG_CLOSE）。

        打开回放窗口时用：详情页的播放器虽然 ``stop()`` 了，go2rtc 里那条直播
        producer 不一定已经退干净，设备侧仍占着那条 MISS 会话。直接去读索引会
        石沉大海（2026-12-03 真机：详情页播着时开回放，列表 45 秒超时）。这里先
        把流和隧道一起收掉，读索引再用新隧道重新建。

        只在**真有流**时动手：没有流说明没人在推，保留 relay 让读索引直接复用
        （用户没看画面时开回放仍然是 1–2 秒）。
        """
        if not did:
            return False
        with self._lock:
            rt = self._runtime
            if rt is None or not rt.running or not rt.has_stream(did):
                return False
            rt.drop_source(did)
            time.sleep(_DROP_GAP)  # 先让 MSG_CLOSE 发出去，再关 socket（见 _DROP_GAP）
            self._close_relay(did)
            timing.mark("让出设备：关掉旧隧道", did)
            return True


_SERVICE: CameraService | None = None


def shared() -> CameraService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = CameraService()
    return _SERVICE


def _shutdown_all() -> None:
    if _SERVICE is not None:
        _SERVICE.shutdown()


atexit.register(_shutdown_all)

__all__ = [
    "LOCK_OFFLINE_MESSAGE",
    "LOCK_STANDBY_MESSAGE",
    "VIDEO_SERVICES",
    "PTZ_DOWN",
    "PTZ_LEFT",
    "PTZ_OPS",
    "PTZ_RIGHT",
    "PTZ_UP",
    "CameraError",
    "CameraService",
    "CameraSource",
    "Go2rtcRuntime",
    "explain_stream_error",
    "find_binary",
    "has_video_services",
    "is_camera",
    "is_video_capable",
    "missing_binary_hint",
    "program_dirs",
    "retryable",
    "shared",
]
