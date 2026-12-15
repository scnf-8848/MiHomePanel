"""云端访问层：把 mijiaAPI 包成"面向面板"的接口。

项目按 GPL-3.0 开源，所以直接复用 mijiaAPI 的签名 / 加解密 / token 刷新，不重造。
这一层只补它缺的五件事：

1. **能力学习**——"规格里有"不等于"这台设备认"。实测红外空调的 ``ir-mode``、
   部分门锁的 ``lock-action`` 回读会返回 ``-704002000``（设备不支持）。把确认
   不支持的 ``(did, siid, piid)`` 记下来，之后轮询直接跳过、UI 同时隐藏，
   而不是每 3 秒重试一次徒增延迟。
   注意：**离线 / 超时不算不支持**，否则设备离线一次就永久失去控制能力。

2. **子设备路由**——多键面板派生出的虚拟设备 did 形如 ``<父did>.s3``，云端只认
   父 did + 该路 siid，对子 did 发请求要拖到 6 秒才返回 ``-704083036``。

3. **批量读 + 分片**——一次请求带多条 ``(did, siid, piid)``，每片 20 条。
   一次轮询只发几个请求，而不是每台设备一个请求。

4. **属性级静默期**——本地写入后的一小段时间内，云端回读到的还是旧值。
   这期间的回读结果要丢弃，否则滑块会"松手弹回去"。

5. **请求语言**——上游按系统 locale 猜，中文 Windows 上猜出来的不是合法 locale 串，
   服务端会回退英文，设备名全变成厂商默认英文名（"Xiaomi Smart Wall Switch (3
   Gang)"）。这里在构造时钉死 ``zh_CN``，见 :func:`apply_locale`。

线程模型：``requests.Session`` 不是线程安全的，所有方法都在内部锁内串行执行，
调用方（``core/jobs.py`` 的单线程队列）不需要再加锁。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib import parse

import requests

from mijiaAPI import mijiaAPI
from mijiaAPI.errors import APIError, ERROR_CODE

from . import applog, device_catalog, dev_fault, paths
from .health import (
    NETWORK,
    PROTOCOL,
    RATE_LIMIT_TAIL,
    SERVER,
    Failure,
    PollHealth,
    classify_error,
)
from .tree import (
    UNASSIGNED_ROOM_ID,
    DeviceNode,
    group_devices,
    parse_virtual_did,
)

# 米家错误码格式：-70 + xxx(HTTP 状态码) + y(出错位置) + zzz(错误码)。
# 后三位才是语义，所以按 abs(code) % 1000 判断，比硬编码整个码值稳。
# 依据：https://iot.mi.com/v2/new/doc/help-support/faq/spec/error-code
_UNSUPPORTED_TAILS: frozenset[int] = frozenset(
    {
        1,  # Device 不存在
        2,  # Service 不存在
        3,  # Property 不存在
        4,  # Event 不存在
        5,  # Action 不存在
        8,  # 无效 ID
        13,  # 属性不可读（规格标了 read、固件不认）
        23,  # 属性不可写
        33,  # 属性不可订阅
        101,  # 红外设备不支持此操作
    }
)
# 明确"暂时性"的错误，绝不能记成不支持，否则设备离线一次就永久失去控制。
# 11=设备离线  36=设备操作超时  43=属性值错误（设备侧异常）  992=请求过于频繁
_TRANSIENT_TAILS: frozenset[int] = frozenset({0, 11, 36, 43, 100, 992})

SUCCESS_CODES: frozenset[int] = frozenset({0, 1})  # 上游把 0/1 都当成功

# 一次批量读最多带多少条属性。实测（2026-11-10，200 条真实属性各跑 3 次）：
# ``chunk=120`` → 2 个请求 510–620ms；``chunk=300`` → 1 个请求 261–357ms，返回条数一致。
# 分批是**串行**的，每多一批就多付一次往返，所以"批大一点"既省请求也更快。
# 代价：整批失败时影响面从"丢一半"变成"丢一整轮"——但失败本来就是网络层问题，
# 调用方一律保留旧值 + 指数退避，所以这个代价可以接受。
DEFAULT_CHUNK = 300
DEFAULT_MUTE = 3.0  # 写入后忽略回读的秒数

#: 请求语言。**必须显式指定**，不能交给 mijiaAPI 去猜——见 :func:`apply_locale`。
API_LOCALE = "zh_CN"

#: 云端请求超时（连接, 读取）秒。上游 mijiaAPI 的 ``session.post`` **没有 timeout**
#: （requests 默认无限等待）；本程序所有云端调用又排在单线程 ``SerialWorker`` 里，
#: 只要一条 TCP 连接僵住（2026-12-15 实测：进程卡在一条 20:02 建好的连接上，
#: 4 小时不返回），刷新和卡片指令就全部永久排队。给会话加上默认超时后，卡住的
#: 请求会在 20 秒内抛 ``requests.Timeout``，worker 记错误并继续跑下一个任务。
REQUEST_CONNECT_TIMEOUT = 5.0
REQUEST_READ_TIMEOUT = 20.0
REQUEST_TIMEOUT = (REQUEST_CONNECT_TIMEOUT, REQUEST_READ_TIMEOUT)


def _wrap_session_timeout(session: Any, timeout: tuple[float, float] = REQUEST_TIMEOUT) -> None:
    """给一个 ``requests.Session`` 的 ``request()`` 装默认超时（已装过就跳过）。

    改实例的 ``request`` 而不是子类：上游 ``session.post/get`` 都走
    ``self.request``，实例属性覆盖类方法对它们已经生效；调用方自己显式传了
    ``timeout`` 时尊重调用方（但 ``timeout=None`` 仍按无限等待处理，要换掉）。
    """
    if getattr(session, "_mihome_timeout", None) == timeout:
        return
    original = getattr(session, "request", None)
    if not callable(original):
        return

    def request(method: str, url: str, **kwargs: Any) -> Any:
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = timeout
        return original(method, url, **kwargs)

    session.request = request
    session._mihome_timeout = timeout  # type: ignore[attr-defined]  # noqa: SLF001


def install_request_timeout(api: Any, timeout: tuple[float, float] = REQUEST_TIMEOUT) -> None:
    """给上游 ``mijiaAPI`` 实例装请求超时，并让它以后重建的会话也带上。

    ``mijiaAPI`` 在登录成功 / 换 token 后会调 ``_init_session()`` 换一个新的
    ``requests.Session``——只包当前会话的话，一次刷新 token 就会丢超时。
    这里同时包住 ``_init_session``，每次重建后再包一次。
    另外 ``_get_location`` 里有一条裸 ``requests.get(serviceLogin)`` 不走会话，
    也顺手包成带超时的版本，否则 token 刷新时仍可能把 worker 卡死。
    """
    if getattr(api, "_mihome_timeout_armed", None) == timeout:
        return
    session = getattr(api, "session", None)
    if session is not None:
        _wrap_session_timeout(session, timeout)

    init_session = getattr(api, "_init_session", None)
    if callable(init_session):
        def _init_with_timeout(*args: Any, **kwargs: Any) -> None:
            init_session(*args, **kwargs)
            new_session = getattr(api, "session", None)
            if new_session is not None:
                _wrap_session_timeout(new_session, timeout)

        api._init_session = _init_with_timeout  # type: ignore[method-assign]

    get_location = getattr(api, "_get_location", None)
    if callable(get_location) and getattr(api, "_mihome_location_timed", False) is False:
        def _get_location_with_timeout() -> dict[str, Any]:
            auth = getattr(api, "auth_data", {}) or {}
            headers = {
                "User-Agent": api.user_agent,
                "Connection": "keep-alive",
                "Accept-Encoding": "gzip",
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": f"deviceId={api.deviceId};"
                          f"pass_o={api.pass_o};"
                          f"passToken={auth.get('passToken', '')};"
                          f"userId={auth.get('userId', '')};"
                          f"cUserId={auth.get('cUserId', '')};"
                          f"uLocale={api.locale};",
            }
            service_ret = requests.get(api.service_login_url, headers=headers, timeout=timeout)
            service_data = api._handle_ret(service_ret, verify_code=False)
            location = service_data["location"]
            if service_data.get("code") == 0:
                ret = api.session.get(location)
                if ret.status_code == 200 and ret.text == "ok":
                    cookies = api.session.cookies.get_dict()
                    auth.update(cookies)
                    auth["ssecurity"] = service_data["ssecurity"]
                    return {"code": 0, "message": "刷新Token成功"}
            location_data = parse.parse_qs(parse.urlparse(location).query)
            return {k: v[0] for k, v in location_data.items()}

        api._get_location = _get_location_with_timeout  # type: ignore[method-assign]
        api._mihome_location_timed = True

    api._mihome_timeout_armed = timeout


def apply_locale(api: mijiaAPI, locale: str = API_LOCALE) -> None:
    """把上游客户端的请求语言钉成中文，并重建会话。

    mijiaAPI 直接用 ``locale.getlocale()[0]`` 当 locale。中文 Windows 上它返回的是
    ``"Chinese (Simplified)_China"``——一个**显示名**，不是 locale 串。上游只检查
    里面有没有 ``_`` 就放行，于是两个值都坏了：

    * Cookie 里 ``locale=Chinese (Simplified)_China``（非法，服务端认不出）；
    * ``split('_')[1]`` 给出 ``countryCode=China``（该是 ``CN``，而且这个串被空格
      一截，实际只取到 ``China``）。

    服务端解析不了就只能回退英文，设备列表里返回的是**厂商默认英文名**
    （"Xiaomi Smart Wall Switch (3 Gang)"），而不是用户在米家 App 里看到的中文。
    实测同一份凭据：``locale`` 为 ``zh_CN`` 时 64 台设备全部中文，为默认值时
    只有用户自己改过名的那些是中文。

    locale 是拼接进 Cookie 的，所以改完必须重建 session 才生效；上游没有公开的
    setter，这里直接调它的 ``_init_session``（``Client.raw()`` 本来就是这个用途）。
    """
    if getattr(api, "locale", "") == locale:
        return
    api.locale = locale
    # 登录页的 URL 里也拼了一份 locale（``_locale=``），顺手换掉，否则登录页会用
    # 那个非法串去请求，扫码时的界面语言跟着不对。
    url = str(getattr(api, "service_login_url", ""))
    if "_locale=" in url:
        api.service_login_url = url.split("_locale=")[0] + f"_locale={locale}"
    data = getattr(api, "auth_data", None) or {}
    # 没登录时还没有 session（mijiaAPI 只在凭据存在时才 _init_session），
    # 此时不能碰它——登录流程会自己建。
    if data.get("cUserId") and data.get("serviceToken"):
        api._init_session()  # noqa: SLF001


def classify(code: int) -> str:
    """把错误码归成三类：ok / unsupported / transient / unknown。"""
    if code in SUCCESS_CODES:
        return "ok"
    tail = abs(code) % 1000
    if tail in _UNSUPPORTED_TAILS:
        return "unsupported"
    if tail in _TRANSIENT_TAILS:
        return "transient"
    return "unknown"


#: 会直接弹给用户看的错误码释义。完整表在上游 ``mijiaAPI/errors.py``
#: （注释里给了 ha_xiaomi_home 的 i18n 出处），这里只收本项目真碰得到的几条——
#: 全抄一遍既没必要，也会随上游变动而失修。
_CODE_TEXT: dict[int, str] = {
    -704010000: "授权失效，设备可能已被删除",
    -704014006: "没找到设备描述，先刷新设备列表",
    -704040002: "这个型号没有该服务",
    -704040005: "这个型号没有该动作",
    -704042001: "设备不存在",
    -704042011: "设备离线",
    -704053036: "设备操作超时",
    -704053100: "设备当前状态下不能做这个操作",
    -704220008: "参数 ID 无效",
    -704220025: "参数个数对不上（多半是参数没送到）",
    -704220035: "参数值不合法",
    -704222034: "动作返回值异常",
    -705201015: "设备执行失败",
}


def explain(code: int) -> str:
    """把错误码翻成一句人话，**始终带上原始码**，方便回头对文档。"""
    if code in SUCCESS_CODES:
        return ""
    text = _CODE_TEXT.get(code)
    return f"{text}（{code}）" if text else f"错误码 {code}"


# ---------------------------------------------------------------------------
# 寻址
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class PropRef:
    """属性的完整寻址：设备 + 服务 + 属性。"""

    did: str
    siid: int
    piid: int

    @property
    def method(self) -> str:
        return f"{self.siid}.{self.piid}"

    def to_wire(self) -> dict[str, Any]:
        return {"did": self.did, "siid": self.siid, "piid": self.piid}


@dataclass(frozen=True, slots=True)
class ReadValue:
    """一次属性读取的结果。

    ``ok=False`` 时 ``value`` 为 ``None``；``unsupported=True`` 表示设备明确不认
    这个属性（与"暂时读不到"区分开）。
    """

    ref: PropRef
    value: Any = None
    code: int = 0
    update_time: int = 0
    ok: bool = False
    unsupported: bool = False
    retryable: bool = True

    @property
    def changed_ago(self) -> float:
        """云端记录的这个值**最后一次变化**距今多少秒。

        注意：实测这个时间戳不会随读取推进——一台从没变过状态的插座会显示
        "3 天前"。所以它只表示"多久没变过"，**不能**当作数据新鲜度用。
        判断数据是否实时，要看本地最后一次成功读取的时间。
        """
        if not self.update_time:
            return 0.0
        return max(0.0, time.time() - self.update_time)


def _route(ref: PropRef) -> tuple[dict[str, Any], tuple[str, int, int] | None]:
    """把引用翻译成云端能接受的请求项。

    多键面板派生的虚拟设备 did 形如 ``<父did>.s3``，云端**只认父 did + 该路 siid**：
    对子 did 直接发请求会静默拖到约 6 秒再返回 ``-704083036``。虽然 ``tree.py`` 已经
    把子设备折叠进父设备、正常路径不会产生子 did，但只要有别处漏进来一条，
    整轮轮询就会被拖慢 6 秒，所以这一层必须兜住。

    返回 ``(请求项, 反向映射键)``，后者用来把响应里的父 did 还原成原来的引用。
    """
    virt = parse_virtual_did(ref.did)
    if virt is None:
        return ref.to_wire(), None
    parent, siid = virt
    wire = {"did": parent, "siid": siid, "piid": ref.piid}
    return wire, (parent, siid, ref.piid)


def _wire_batch(
    batch: Sequence[PropRef],
) -> tuple[list[dict[str, Any]], dict[tuple[str, int, int], PropRef]]:
    payload: list[dict[str, Any]] = []
    remap: dict[tuple[str, int, int], PropRef] = {}
    for ref in batch:
        item, routed = _route(ref)
        payload.append(item)
        if routed is not None:
            remap[routed] = ref
    return payload, remap


# ---------------------------------------------------------------------------
# 能力学习
# ---------------------------------------------------------------------------


class CapabilityBook:
    """记录"设备不认哪些属性"的小账本，落盘复用。

    结构::

        {"version": 1,
         "entries": {"<did>|<siid>|<piid>": {"code": -704002000, "at": 1793813501}},
         "devices": {"<did>": {"fingerprint": "urn:miot-spec-v2:device:...", "at": ...}}}

    ``devices`` 只记每台设备上次学习时的规格指纹（型号 + 规格版本），启动时
    指纹变了才 ``forget_device``，没变不动——见 :meth:`sync_devices`。
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (paths.cache_dir() / "capabilities.json")
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self._devices: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._load()

    # -- 落盘 ------------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        entries = raw.get("entries")
        if isinstance(entries, dict):
            kept: dict[str, dict[str, Any]] = {}
            dropped = 0
            for key, value in entries.items():
                # 常态自愈：按**当前**分类规则校验存量记录。早版本的分类把
                # "设备离线 / 设备不支持"也算进来了，这些结论现在既不成立、
                # 又会让对应属性永远被跳过，所以读入时就丢掉并回写。
                if not isinstance(value, dict):
                    dropped += 1
                    continue
                try:
                    code = int(value.get("code"))
                except (TypeError, ValueError):
                    dropped += 1
                    continue
                if classify(code) != "unsupported":
                    dropped += 1
                    continue
                kept[key] = value
            self._data = kept
            if dropped:
                self._dirty = True
        devices = raw.get("devices")
        if isinstance(devices, dict):
            self._devices = {k: v for k, v in devices.items() if isinstance(v, dict)}
        if self._dirty:
            self.save()

    def save(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            payload = {
                "version": 1,
                "entries": self._data,
                "devices": self._devices,
            }
            self._dirty = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    # -- 读写 ------------------------------------------------------------
    @staticmethod
    def _key(ref: PropRef) -> str:
        return f"{ref.did}|{ref.siid}|{ref.piid}"

    def unsupported(self, ref: PropRef) -> bool:
        return self._key(ref) in self._data

    def mark_unsupported(self, ref: PropRef, code: int) -> None:
        k = self._key(ref)
        with self._lock:
            if k in self._data:
                return
            self._data[k] = {"code": code, "at": int(time.time())}
            self._dirty = True

    def forget_device(self, did: str) -> int:
        """设备重新配对 / 换了型号时清掉旧账。返回清掉的条数。"""
        prefix = f"{did}|"
        with self._lock:
            stale = [k for k in self._data if k.startswith(prefix)]
            for k in stale:
                del self._data[k]
            if stale:
                self._dirty = True
            return len(stale)

    def count_for(self, did: str) -> int:
        """这台设备记了多少条「已确认不支持」。"""
        prefix = f"{did}|"
        with self._lock:
            return sum(1 for k in self._data if k.startswith(prefix))

    def clear(self) -> int:
        """清空全部设备的能力账本（含指纹），返回清掉的条数。"""
        with self._lock:
            n = len(self._data)
            if n or self._devices:
                self._data.clear()
                self._devices.clear()
                self._dirty = True
            return n

    def sync_devices(self, fingerprints: Mapping[str, str]) -> list[str]:
        """按规格指纹做常态校验：指纹变了的设备才清旧账。

        ``fingerprints`` 只应包含**拿得到规格**的设备；没有规格的调用方根本不传，
        这里也不猜（缺规格时清账会把机型差异的结论误删）。

        返回被清掉的 did 列表。只读写本地文件，**不发任何请求**。
        """
        cleared: list[str] = []
        now = int(time.time())
        with self._lock:
            for did, fingerprint in fingerprints.items():
                if not did or not fingerprint:
                    continue
                old = self._devices.get(did)
                if old is None:
                    self._devices[did] = {"fingerprint": fingerprint, "at": now}
                    self._dirty = True
                    continue
                if old.get("fingerprint") == fingerprint:
                    continue
                prefix = f"{did}|"
                stale = [k for k in self._data if k.startswith(prefix)]
                for k in stale:
                    del self._data[k]
                self._devices[did] = {"fingerprint": fingerprint, "at": now}
                self._dirty = True
                cleared.append(did)
        return cleared

    def __len__(self) -> int:
        return len(self._data)


# ---------------------------------------------------------------------------
# 拓扑
# ---------------------------------------------------------------------------


@dataclass
class RoomNode:
    id: str
    name: str
    order: int = 0


@dataclass
class HomeNode:
    id: str
    name: str
    rooms: list[RoomNode] = field(default_factory=list)
    shared: bool = False

    @property
    def display_name(self) -> str:
        """共享家庭的 name 有时就是数字 id（没设名字），退回"共享家庭"。"""
        if self.name and not self.name.isdigit():
            return self.name
        return "共享家庭" if self.shared else self.name or "我的家"


@dataclass
class Topology:
    homes: list[HomeNode] = field(default_factory=list)
    devices: list[DeviceNode] = field(default_factory=list)
    _by_did: dict[str, DeviceNode] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._by_did = {d.did: d for d in self.devices}

    def get(self, did: str) -> DeviceNode | None:
        return self._by_did.get(did)

    def by_room(self, home_id: str, room_id: str) -> list[DeviceNode]:
        return [
            d for d in self.devices
            if d.home_id == home_id and d.room_id == room_id
        ]

    def real_devices(self) -> list[DeviceNode]:
        return [d for d in self.devices if d.spec_type]


def _locate(
    homes_raw: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[str, str, str, str]]:
    """did → (家庭 id, 家庭名, 房间 id, 房间名)。

    设备列表本身不带房间，只能从 roomlist 反查；排序键用 id，显示仍用名字。
    """
    out: dict[str, tuple[str, str, str, str]] = {}
    for h in homes_raw:
        home_id = str(h.get("id") or "")
        home_name = str(h.get("name") or "")
        for r in h.get("roomlist") or []:
            room_id = str(r.get("id") or "")
            room_name = str(r.get("name") or "")
            for did in r.get("dids") or []:
                out[str(did)] = (home_id, home_name, room_id, room_name)
    return out


# ---------------------------------------------------------------------------
# 客户端
# ---------------------------------------------------------------------------


class Client:
    """米家云端访问入口。"""

    def __init__(self, *, api: mijiaAPI | None = None, health: PollHealth | None = None) -> None:
        self._lock = threading.RLock()
        self._api = api or mijiaAPI()
        # 中文界面就得用中文设备名。上游按系统 locale 猜，中文 Windows 上猜出来
        # 的是一个非法串，服务端回退英文（详见 apply_locale 的注释）。
        apply_locale(self._api)
        # 上游 requests 调用没有 timeout：不装超时，单线程队列遇到僵死连接就整程序卡死
        install_request_timeout(self._api)
        self.capabilities = CapabilityBook()
        #: 轮询健康账本。记账点在请求层——只有这里拿得到原始错误码与异常文本，
        #: 再往上（``Store``）异常已经变成空 dict 了。
        self.health = health or PollHealth()
        self._mute: dict[PropRef, float] = {}
        self._mute_window = DEFAULT_MUTE
        #: 拓扑加载时记下的 ``home_id → uid``。重读在线状态要逐家庭请求设备清单，
        #: 上游的 ``get_devices_list`` 会为拿 ``home_owner`` 再请求一次家庭列表，
        #: 两个家庭就是 5 次请求；这里用记下的 uid 直接发，一次家庭一次。
        self._owners: dict[str, int] = {}
        self.last_error: str = ""
        #: 最近一轮轮询到底读没读回来东西。``None`` = 上一次 ``read`` 不是轮询。
        #: ``Store`` 判退避只能看这个，别再拿"返回值是不是 Mapping"当判据——失败时
        #: ``read`` 返回的是空 dict，那也是 Mapping，会把整轮网络故障判成成功。
        #: 正常空转（没有可读属性 / 全部确认不支持）算成功，见 ``_record_poll``。
        self.last_poll_ok: bool | None = None

    # -- 认证 ------------------------------------------------------------
    @property
    def available(self) -> bool:
        try:
            return bool(self._api.available)
        except Exception:  # noqa: BLE001
            return False

    @property
    def auth_path(self) -> Path:
        try:
            return Path(self._api.auth_data_path)
        except Exception:  # noqa: BLE001
            return paths.auth_file()

    def raw(self) -> mijiaAPI:
        """逃生口：登录二维码等场景需要直接摸上游对象。"""
        return self._api

    def locked(self, action: Any) -> Any:
        """在串行锁里执行一次直接摸上游对象的调用。

        ``requests.Session`` 不是线程安全的，所有云端请求都要走同一把锁；
        摄像头跨网授权（``miss_get_vendor``）不在常规读写路径上，用它借锁。
        """
        with self._lock:
            return action()

    @property
    def signed_in(self) -> bool:
        """本地有没有可用凭据。只看文件内容，不联网（``available`` 会真的去请求）。"""
        data = getattr(self._api, "auth_data", None) or {}
        return bool(data.get("userId") and data.get("serviceToken"))

    def account_info(self) -> dict[str, str]:
        """账号页要展示的东西：状态、打码后的 uid、凭据文件位置。"""
        data = getattr(self._api, "auth_data", None) or {}
        uid = str(data.get("userId") or "")
        masked = f"{uid[:4]}****{uid[-2:]}" if len(uid) > 6 else ("已登录" if uid else "未登录")
        return {
            "signed_in": "1" if self.signed_in else "",
            "user": masked,
            "path": str(self.auth_path),
        }

    def logout(self) -> str:
        """退出登录：删掉本机凭据，并把内存里的 token / cookie 一起清掉。

        只动本机凭据，云端和米家 App 里的登录状态不受影响。返回凭据文件路径，
        方便上层在提示里说明"删了哪个文件"。
        """
        with self._lock:
            path = self.auth_path
            error = ""
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:  # 只读目录 / 文件被占用
                error = str(exc)
            # 就地清空而不是换对象：IconCache / Store 都持有这个 api 的引用
            auth = getattr(self._api, "auth_data", None)
            if isinstance(auth, dict):
                auth.clear()
            self._api._available_cache = None  # noqa: SLF001
            self._api._available_cache_time = 0  # noqa: SLF001
            session = getattr(self._api, "session", None)
            cookies = getattr(session, "cookies", None)
            if cookies is not None:
                cookies.clear()  # 不清的话下一次刷新 token 还是拿旧身份
            self.last_error = f"凭据文件删除失败：{error}" if error else ""
            return str(path)

    # -- 拓扑 ------------------------------------------------------------
    def load_topology(self) -> Topology:
        """拉家庭/房间/设备，整理成真机节点树。

        只读操作。失败时抛 ``APIError``，由上层决定是提示还是用缓存。
        """
        with self._lock:
            homes_raw = self._api.get_homes_list()
            devices_raw = self._api.get_devices_list()

        loc = _locate(homes_raw)
        rows: list[dict[str, Any]] = []
        for d in devices_raw:
            did = str(d.get("did", ""))
            if not did:
                continue
            home_id, home, room_id, room = loc.get(did, ("", "", "", ""))
            if not home_id:
                # 共享家庭的设备：roomlist 里没有，用 home_id 反查
                hid = str(d.get("home_id") or "")
                found = next(
                    (h for h in homes_raw if str(h.get("id") or "") == hid),
                    None,
                )
                if found is not None:
                    home_id = hid
                    home = str(found.get("name") or "")
            if not room_id:
                # 未分配到任何房间：用稳定占位值，不能用 0 冒充云端 id
                room_id = UNASSIGNED_ROOM_ID
                room = ""
            rows.append(
                {
                    "did": did,
                    "name": d.get("name"),
                    "model": d.get("model"),
                    "spec_type": d.get("spec_type") or "",
                    "online": bool(d.get("isOnline")),
                    "home": home,
                    "room": room,
                    "home_id": home_id,
                    "room_id": room_id,
                    # 摄像头取流用：go2rtc 的 xiaomi 源按局域网地址直连
                    "localip": str(d.get("localip") or ""),
                    "token": str(d.get("token") or ""),
                }
            )

        self._owners = {
            str(h.get("id") or ""): int(h.get("uid") or 0)
            for h in homes_raw
            if h.get("id")
        }

        homes: list[HomeNode] = []
        for h in homes_raw:
            rooms = [
                RoomNode(id=str(r.get("id") or ""), name=str(r.get("name") or ""), order=i)
                for i, r in enumerate(h.get("roomlist") or [])
            ]
            homes.append(
                HomeNode(
                    id=str(h.get("id") or ""),
                    name=str(h.get("name") or ""),
                    rooms=rooms,
                    shared=bool(h.get("shareflag")),
                )
            )

        # 设备档案：把这次拿到的原始记录顺手记一份（型号 / 规格 / 三条固件线）。
        # 数据已经在 ``devices_raw`` 里，**不需要再请求一次**——上面挑 11 个字段建树
        # 之后 ``extra`` 就被丢掉了，这里只是不让它白丢。见 core/device_catalog.py。
        # 放在构造 Topology 之前是因为它只读 ``devices_raw``，失败也全吞（旁路功能）。
        device_catalog.observe(devices_raw)

        return Topology(homes=homes, devices=group_devices(rows))

    # -- 在线状态 --------------------------------------------------------
    def device_online(self) -> dict[str, bool]:
        """读一次设备清单，返回 ``did → 是否在线``。

        **在线状态只有这一个来源**：``/miotspec/prop/get``（``datasource=1``，也就是
        我们轮询用的那条）对**离线设备**同样返回云缓存的旧值和 ``code=0``——实测
        四台掉线设备各读 20 条属性，一条离线码都没有；``datasource=2``（强制找设备）
        才会回 ``-704042011``，但 150 条批量要 1.05s（约是 ``datasource=1`` 的 9 倍），
        而且值一模一样，不能挂在 3 秒轮询上。所以"读成功"不等于在线，在线只能
        定期重读设备清单。

        走 ``_request`` 而不是上游的 ``get_devices_list``：后者为了拿 ``home_owner``
        会再请求一次家庭列表，两个家庭累计 5 次请求；这里用拓扑加载时记下的
        ``home_id → uid``，一次家庭一次。设备数 64 条远小于单页 200，不翻页。
        """
        owners = dict(self._owners)
        out: dict[str, bool] = {}
        if not owners:
            return out
        for home_id, owner in owners.items():
            data = {
                "home_owner": owner,
                "home_id": int(home_id) if home_id.isdigit() else home_id,
                "limit": 200,
                "start_did": "",
                "get_split_device": True,
                "support_smart_home": True,
                "get_cariot_device": True,
                "get_third_device": True,
            }
            with self._lock:
                try:
                    ret = self._api._request("/home/home_device_list", data)
                except Exception as exc:  # noqa: BLE001  网络层什么都可能抛
                    self.last_error = f"读取设备在线状态失败: {exc}"
                    continue
            for d in (ret or {}).get("device_info") or []:
                did = str(d.get("did") or "")
                if did:
                    out[did] = bool(d.get("isOnline"))
        return out

    # -- 读 --------------------------------------------------------------
    def read(
        self,
        refs: Iterable[PropRef],
        *,
        chunk: int = DEFAULT_CHUNK,
        source: str = "",
    ) -> dict[PropRef, ReadValue]:
        """批量读属性。已确认不支持的、静默期内的会被跳过。

        返回的 dict 只包含"真的发了请求并且拿到响应"的条目；被跳过的不会出现，
        调用方据此保留旧值。

        ``source="poll"`` 表示这是属性轮询（``Store.poll``），成功与失败都会记进
        ``self.health``。详情页按需读、写后补读这些一次性请求传空串即可——它们不该
        影响"轮询健康"的连续失败计数。
        """
        wanted: list[PropRef] = []
        seen: set[PropRef] = set()
        now = time.monotonic()
        for r in refs:
            if r in seen:
                continue
            seen.add(r)
            if self.capabilities.unsupported(r):
                continue
            until = self._mute.get(r)
            if until and until > now:
                continue
            wanted.append(r)
        if not wanted:
            if source == "poll":
                # 这一轮没有任何属性要读（都被确认不支持 / 仍在静默期）。
                # 这是正常空转，不能算失败，否则设备全掉线时会误报。
                self.last_poll_ok = True
            return {}

        out: dict[PropRef, ReadValue] = {}
        failure: Failure | None = None
        # 开发用故障注入：按「轮询轮次」取一次异常工厂，只对 source="poll" 生效。
        # 没设 MIHOME_DEV_FAULT 时 injector 为 None，这里等于什么都没做。
        injector = dev_fault.current() if source == "poll" else None
        injected = injector.next_poll_error() if injector is not None else None
        for i in range(0, len(wanted), chunk):
            batch = wanted[i : i + chunk]
            part, fail = self._read_batch(batch, injected)
            out.update(part)
            if fail is not None and failure is None:
                # 一次 read 可能分多片，只按第一片的错误记一条，避免把
                # "连续失败次数"按分片放大
                failure = fail

        if source == "poll":
            self._record_poll(out, failure, len(wanted))
        return out

    def _record_poll(
        self,
        out: Mapping[PropRef, ReadValue],
        failure: Failure | None,
        wanted: int,
    ) -> None:
        """把这一轮轮询的结果记进健康账本，并给出"这轮到底成没成"的结论。"""
        if failure is not None:
            self.last_poll_ok = False
            self.health.failure(failure)
            return
        good = sum(1 for rv in out.values() if rv.ok)
        # 请求都回来了，但一条都没读到：整批属性都被服务端按错误码拒了
        # （设备集体离线 / 网关掉线 / 属性集体不可读）。这不能算成功。
        bad = [rv for rv in out.values() if not rv.ok and not rv.unsupported]
        if not good and bad:
            self.last_poll_ok = False
            counts: dict[int, int] = {}
            for rv in bad:
                counts[rv.code] = counts.get(rv.code, 0) + 1
            code = max(counts, key=lambda c: counts[c])
            tail = abs(code) % 1000
            kind = SERVER if tail == RATE_LIMIT_TAIL else NETWORK
            detail = ERROR_CODE.get(str(code), "未知错误")
            self.health.failure(
                Failure(kind, str(code), f"{detail}（本轮 {len(bad)}/{wanted} 条全部失败）")
            )
            return
        # 读到东西了，或压根没有"被拒绝"的条目（全是确认不支持）→ 这轮正常
        self.last_poll_ok = True
        self.health.success(items=good)

    def _read_batch(
        self,
        batch: Sequence[PropRef],
        injected: Callable[[], BaseException] | None = None,
    ) -> tuple[dict[PropRef, ReadValue], Failure | None]:
        """读一片属性。返回值第二项是请求层错误（用于健康记账），不改异常语义。

        ``injected`` 只由开发用故障注入传入：在真正发请求的位置抛出，异常照样走
        下面两个 ``except``，分类与真实故障一模一样。
        """
        payload, remap = _wire_batch(batch)
        with self._lock:
            try:
                if injected is not None:
                    raise injected()
                resp = self._api.get_devices_prop(payload)
            except APIError as exc:
                self.last_error = f"读取失败: {exc}"
                return {}, classify_error(exc)
            except Exception as exc:  # noqa: BLE001  网络层什么都可能抛
                self.last_error = f"读取异常: {exc}"
                return {}, classify_error(exc)

        if isinstance(resp, Mapping):
            resp = [resp]
        if not isinstance(resp, list):
            self.last_error = f"读取失败: 响应结构异常（{type(resp).__name__}）"
            return {}, Failure(PROTOCOL, "", self.last_error)

        # 响应按 (did, siid, piid) 回填；缺的条目说明也没读成功
        out: dict[PropRef, ReadValue] = {}
        for item in resp:
            if not isinstance(item, Mapping):
                continue
            try:
                wire = (
                    str(item.get("did", "")),
                    int(item.get("siid", -1)),
                    int(item.get("piid", -1)),
                )
            except (TypeError, ValueError):
                continue
            ref = remap.get(wire) or PropRef(did=wire[0], siid=wire[1], piid=wire[2])
            code = int(item.get("code") or 0)
            kind = classify(code)
            if kind == "ok":
                out[ref] = ReadValue(
                    ref=ref,
                    value=item.get("value"),
                    code=code,
                    update_time=int(item.get("updateTime") or 0),
                    ok=True,
                )
            elif kind == "unsupported":
                self.capabilities.mark_unsupported(ref, code)
                out[ref] = ReadValue(ref=ref, code=code, unsupported=True, retryable=False)
            else:
                # transient / unknown：可以重试，绝不记死
                out[ref] = ReadValue(ref=ref, code=code, retryable=(kind != "unknown"))

        for r in batch:
            if r not in out:
                out[r] = ReadValue(ref=r, code=-1)
        return out, None

    # -- 写 --------------------------------------------------------------
    def write(
        self,
        values: Sequence[tuple[PropRef, Any]],
        *,
        mute: float | None = None,
    ) -> dict[PropRef, int]:
        """写属性，返回每个 ref 的错误码（0/1 为成功）。

        成功的条目会进入静默期：这之后 ``mute`` 秒内该属性的回读结果一律不采信。
        """
        if not values:
            return {}
        payload: list[dict[str, Any]] = []
        remap: dict[tuple[str, int, int], PropRef] = {}
        for ref, value in values:
            item, routed = _route(ref)
            item["value"] = value
            payload.append(item)
            if routed is not None:
                remap[routed] = ref

        with self._lock:
            try:
                resp = self._api.set_devices_prop(payload)
            except APIError as exc:
                self.last_error = f"写入失败: {exc}"
                return {ref: -1 for ref, _ in values}
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"写入异常: {exc}"
                return {ref: -1 for ref, _ in values}

        if isinstance(resp, Mapping):
            resp = [resp]
        codes: dict[PropRef, int] = {}
        if isinstance(resp, list):
            for item in resp:
                if not isinstance(item, Mapping):
                    continue
                try:
                    wire = (
                        str(item.get("did", "")),
                        int(item.get("siid", -1)),
                        int(item.get("piid", -1)),
                    )
                except (TypeError, ValueError):
                    continue
                ref = remap.get(wire) or PropRef(did=wire[0], siid=wire[1], piid=wire[2])
                codes[ref] = int(item.get("code") or 0)

        window = self._mute_window if mute is None else mute
        now = time.monotonic()
        for ref, _ in values:
            code = codes.get(ref, -1)
            if classify(code) == "ok":
                self._mute[ref] = now + window
        # 顺手清理过期条目，避免长跑后无限增长
        if len(self._mute) > 256:
            self._mute = {k: v for k, v in self._mute.items() if v > now}
        return {ref: codes.get(ref, -1) for ref, _ in values}

    # -- 动作 / 场景 -----------------------------------------------------
    def run_action(self, ref: tuple[str, int, int], value: Sequence[Any] | None = None) -> int:
        """执行一次设备方法，(did, siid, aiid) → 错误码。

        参数键是 ``in``，**不是** ``value``：``value`` 是属性（``prop/set``）的键，
        action 上用它会静默失效——云端按 ``in`` 找参数，一个都找不到，于是报
        ``-704220025 Action参数个数不匹配``，看起来像"设备不支持"，实际是键名错。
        依据：虚拟事件 ``siid 4 / aiid 1`` 用 ``in:["事件名"]`` 实测 ``code 0``
        （见 ``docs/reference/mijia-automation-events.md``）；``-704220025`` 的释义
        见 ``mijiaAPI/errors.py``。
        """
        did, siid, aiid = ref
        virt = parse_virtual_did(did)
        if virt is not None:  # 子设备 did 同样要换成父 did + 该路 siid
            did, siid = virt[0], virt[1]
        item: dict[str, Any] = {"did": did, "siid": siid, "aiid": aiid}
        if value is not None:
            item["in"] = list(value)
        with self._lock:
            try:
                resp = self._api.run_action(item)
            except APIError as exc:
                self.last_error = f"动作失败: {exc}"
                return -1
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"动作异常: {exc}"
                return -1
        if isinstance(resp, list) and resp and isinstance(resp[0], Mapping):
            return int(resp[0].get("code") or 0)
        if isinstance(resp, Mapping):
            return int(resp.get("code") or 0)
        return 0

    def run_scene(self, scene_id: str, home_id: str) -> bool:
        with self._lock:
            try:
                return bool(self._api.run_scene(scene_id, home_id))
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"场景执行失败: {exc}"
                return False

    def scenes(self, home_id: str | None = None) -> list[dict[str, Any]] | None:
        """拉一个家庭的快捷场景。

        **不走 ``mijiaAPI.get_scenes_list()``**（2026-11-26 改）。库内
        ``_get_scenes_list`` 的判据是 ``if ret and "manual_scene_info_list" in ret``，
        不满足就 ``return []``——于是"接口结构不符（云端改了字段 / 返回了别的键）"
        和"这家真没场景"**在调用方看来一模一样**，首页那排胶囊会被整排清掉，
        用户以为场景被删了。这里自己发请求，把两种情况分开：

        * 结构不符 / 请求失败 → 抛 → 返回 ``None`` → 调用方沿用上次的表；
        * 返回空表 → 真切空。

        **失败返回 ``None``，不是空表**：见 ``Store._load_job`` 的兜底。
        诊断落 ``<data>/logs/scene.log``（只记键名与条数，不记场景名）。
        """
        uri = "/appgateway/miot/appsceneservice/AppSceneService/GetSimpleSceneList"
        with self._lock:
            try:
                if home_id:
                    homes = [str(home_id)]
                else:
                    homes = [str(h["id"]) for h in self._api.get_homes_list()]
                out: list[dict[str, Any]] = []
                for hid in homes:
                    data = {
                        "app_version": 12,
                        "get_type": 2,
                        "home_id": hid,
                        "owner_uid": self._api._get_home_owner(hid),
                    }
                    ret = self._api._request(uri, data)
                    if not isinstance(ret, dict):
                        raise APIError(
                            -1, f"场景列表返回的不是对象：{type(ret).__name__}"
                        )
                    items = ret.get("manual_scene_info_list")
                    if items is None:
                        # 关键分支：结构不符**不能**当成"没有场景"
                        applog.log(
                            "scene",
                            f"结构不符：home ...{hid[-4:]} result 键={sorted(ret)}",
                        )
                        raise APIError(
                            -1,
                            "场景列表结构不符（result 里没有 manual_scene_info_list，"
                            f"实际有 {sorted(ret)}）",
                        )
                    if items:
                        # 字段名变了会让界面静默跳过每一条（缺 scene_id / name），
                        # 那种"接口有数据但一个都不画"最难查，先把键名记下来。
                        miss = [
                            k for k in ("scene_id", "name")
                            if k not in items[0]
                        ]
                        if miss:
                            applog.log(
                                "scene",
                                f"字段缺失 {miss}：home ...{hid[-4:]} "
                                f"首条键={sorted(items[0])}",
                            )
                    for s in items:
                        if isinstance(s, dict):
                            s["home_id"] = hid
                            out.append(s)
                    applog.log(
                        "scene",
                        f"home ...{hid[-4:]} 拉到 {len(items)} 条"
                        f"（enable 为真 {sum(1 for s in items if s.get('enable', True)) if items else 0}）",
                    )
                return out
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"场景列表失败: {exc}"
                applog.log("scene", f"失败：{type(exc).__name__}: {exc}")
                return None

    def messages(self, limit: int = 30) -> dict[str, Any]:
        """读一次消息中心（``POST /v2/message/v2/typelist``），返回云端原始 payload。

        **只读**：标已读 / 删除是写账号数据，这条链路上没有对应方法，也不该有。
        归一化交给 :mod:`mihome.core.messages`，这里只管把请求发出去。

        失败**抛异常**、不吞成空 dict：空 dict 和"真的没有消息"在界面上长得一模一样，
        用户会以为手机里也没消息。异常由 ``core/jobs.py`` 转成回调的 ``error``，
        界面据此显示"读取失败"。

        两个已知限制（2026-11-23 本机只读实测，见
        ``docs/reference/mihome-pc-unofficial.md`` §4.5）：这个接口**没有游标**，
        ``limit`` / ``type`` / ``home_id`` / ``timestamp`` 传什么都不改变结果；
        ``ctime`` 是 unix **秒**。家庭 id 只在 ``params.body.home_id`` 里（顶层那个
        恒为 0），归一化见 :func:`mihome.core.messages.parse`。
        """
        data: dict[str, Any] = {
            "timestamp": int(time.time() * 1000),
            "limit": int(limit),
        }
        with self._lock:
            ret = self._api._request("/v2/message/v2/typelist", data)
        return ret if isinstance(ret, dict) else {}

    def consumable_items(self) -> dict[str, Any]:
        """读一次云端耗材清单：每家一次 ``POST /v2/home/standard_consumable_items``。

        **只读**：这是米家 App「耗材」页背后的台账（滤芯该换了、哪块电池剩多少），
        没有对应的写接口，我们也不写。返回 ``{home_id: 云端原始 payload}``，
        归一化交给 :func:`mihome.core.consumables.cloud_items`。

        三个实测细节（2026-11-24，见 ``docs/reference/mijia-api-ecosystem-research.md``
        §3.4）：``owner_id`` 要的是**家庭所有者**的 uid（共享家庭也是），所以用拓扑
        加载时记下的 ``home_id → uid``，别用账号自己的；一家里有耗材的只有十几条；
        一家失败不影响别家（共享家庭拿不到就跳过），**全失败才抛**——``Store``
        那边把异常转成"读取失败"，与"没有耗材"分开。
        """
        owners = dict(self._owners)
        if not owners:
            with self._lock:
                homes_raw = self._api.get_homes_list()
            owners = {
                str(h.get("id") or ""): int(h.get("uid") or 0)
                for h in homes_raw
                if h.get("id")
            }
            self._owners = owners

        out: dict[str, Any] = {}
        last: Exception | None = None
        for home_id, owner in owners.items():
            if not owner:
                continue
            data = {
                "home_id": int(home_id) if home_id.isdigit() else home_id,
                "owner_id": owner,
                "filter_ignore": True,
            }
            with self._lock:
                try:
                    ret = self._api._request("/v2/home/standard_consumable_items", data)
                except Exception as exc:  # noqa: BLE001  网络层什么都可能抛
                    last = exc
                    self.last_error = f"读取耗材清单失败: {exc}"
                    continue
            out[home_id] = ret if isinstance(ret, dict) else {}
        if not out and last is not None:
            raise last
        return out

    # -- 杂务 ------------------------------------------------------------
    def flush(self) -> None:
        """把能力账本落盘（退出前 / 定时调用）。"""
        self.capabilities.save()


__all__ = [
    "CapabilityBook",
    "Client",
    "DEFAULT_CHUNK",
    "HomeNode",
    "PropRef",
    "ReadValue",
    "RoomNode",
    "SUCCESS_CODES",
    "Topology",
    "classify",
]
