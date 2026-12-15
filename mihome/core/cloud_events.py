# SPDX-License-Identifier: GPL-3.0-or-later
"""门锁（猫眼 / 可视门铃）云端事件录像：列表 + 下载解密。

和摄像头取流、存储卡回放是两条独立的路（2026-12-15 只读探针实测）：

* 域名 ``business.smartcamera.api.io.mi.com``，走 ``serviceLogin?sid=xiaomiio``
  换出 ``ssecurity`` + 新 ``serviceToken``，再用新 ``ssecurity`` 做 RC4 签名；
* ``/common/app/get/eventlist`` 拿事件视频单元（``thirdPartPlayUnits``），
  ``doorBell=true / eventType=Default / needMerge=true / sortType=DESC``，
  ``limit=20``（``limit=100`` 回 ``code=400201``），``nextTime`` 当新 ``endTime`` 翻页；
* ``/common/app/m3u8`` 取 HLS：``#EXT-X-KEY:METHOD=AES-128`` + 每段 3–4 秒、
  **每段都是独立的 fMP4**（``ftyp+moov+(moof+mdat)×N+mfra``，各段 ``tfdt`` 从 0 开始，
  段间 DISCONTINUITY）。解密后按段存文件，再由 ``core/fmp4_merge.py`` 重封装成
  单个连续 fMP4（不改码流）；结构不兼容时由播放窗口退回逐段连播；
* 免费事件短视频约保留 **72 小时**（``expireTime - createTime ≈ 3.0 天``），
  与是否 VIP 无关（``NONE_VIP`` 也有）。

只读：只发 GET，不写设备属性、不碰 go2rtc / P2P。票据只在本机内存里。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests

HOST = "business.smartcamera.api.io.mi.com"
LOGIN_URL = "https://account.xiaomi.com/pass/serviceLogin?sid=xiaomiio&_json=true"
UA = "Android-7.1.1-1.0.0-ONEPLUS A3010-136-ABCDEF"
REQUEST_TIMEOUT = (5.0, 20.0)
#: 单页条数。服务端对 ``limit=100`` 会回 ``code=400201``，20 是实测能用的值。
PAGE_LIMIT = 20
#: 一次列表最多收多少条（3 天滚动约 70–90 条；留余量，防止翻页死循环）。
MAX_EVENTS = 200
#: 查询窗口。云端只保留约 72 小时，要 7 天也是同一批。
LIST_DAYS = 7
#: xiaomiio 票据缓存多久（秒）。过期会自动重新换。
TICKET_TTL = 600.0

#: 云端事件类型 → 界面短标签。认不出的保留原文（按分隔符逐段翻译）。
EVENT_LABELS = {
    "pass": "有人经过",
    "faceunlock": "人脸解锁",
    "unlockfrominside": "室内开锁",
    "doorbell": "按门铃",
    "motion": "移动侦测",
}


class CloudError(RuntimeError):
    """云录像请求失败。``kind``：auth / network / cloud / media / cancelled。"""

    def __init__(self, message: str, kind: str = "cloud") -> None:
        super().__init__(message)
        self.kind = kind


def event_label(event_type: str) -> str:
    """把 ``Pass`` / ``FaceUnlock:Pass`` 这类枚举翻成中文短标签。"""
    raw = (event_type or "").strip()
    if not raw:
        return "门锁事件"
    parts = [p.strip() for p in re.split(r"[:|,;/]", raw) if p.strip()]
    if not parts:
        return raw
    return " · ".join(EVENT_LABELS.get(p.lower(), p) for p in parts)


@dataclass(frozen=True)
class CloudEvent:
    """一条云事件录像。``create_time`` 与 ``expire_time`` 是毫秒时间戳。"""

    file_id: str
    create_time: int
    duration: float  # 秒（云端给的是 float，如 9.023）
    event_type: str
    is_alarm: bool = False
    channel: str = ""
    expire_time: int = 0

    @property
    def time_text(self) -> str:
        try:
            return datetime.fromtimestamp(self.create_time / 1000).strftime("%H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return "--:--:--"

    @property
    def date_key(self) -> str:
        try:
            return datetime.fromtimestamp(self.create_time / 1000).strftime("%Y-%m-%d")
        except (OverflowError, OSError, ValueError):
            return "----"

    @property
    def duration_text(self) -> str:
        seconds = max(1, int(round(float(self.duration or 0))))
        return f"{seconds} 秒"

    @property
    def label(self) -> str:
        return event_label(self.event_type)


def parse_event(row: object) -> CloudEvent | None:
    """把 ``thirdPartPlayUnits`` 的一条转成 :class:`CloudEvent`；缺字段的丢掉。"""
    if not isinstance(row, dict):
        return None
    file_id = str(row.get("fileId") or "")
    if not file_id:
        return None
    try:
        create = int(row.get("createTime") or 0)
        expire = int(row.get("expireTime") or 0)
        duration = float(row.get("duration") or 0.0)
    except (TypeError, ValueError):
        return None
    if create <= 0:
        return None
    return CloudEvent(
        file_id=file_id,
        create_time=create,
        duration=duration,
        event_type=str(row.get("eventType") or ""),
        is_alarm=bool(row.get("isAlarm")),
        channel=str(row.get("channel") or ""),
        expire_time=expire,
    )


@dataclass(frozen=True)
class M3u8Segment:
    url: str
    key_url: str = ""
    iv: bytes = b""


_KEY_ATTRS = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')


def parse_m3u8(text: str) -> list[M3u8Segment]:
    """解析云端 ``m3u8``：每段带自己的密钥地址与 IV（缺 IV 按 HLS 序号规则补）。"""
    segments: list[M3u8Segment] = []
    key_url = ""
    iv_hex = ""
    seq = 0
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                seq = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if line.startswith("#EXT-X-KEY:"):
            attrs: dict[str, str] = {}
            for key, val in _KEY_ATTRS.findall(line[len("#EXT-X-KEY:") :]):
                attrs[key.upper()] = val.strip().strip('"')
            method = attrs.get("METHOD", "").upper()
            if method == "NONE":
                key_url, iv_hex = "", ""
            elif method == "AES-128":
                key_url = attrs.get("URI", "")
                raw_iv = attrs.get("IV", "")
                iv_hex = raw_iv[2:] if raw_iv.lower().startswith("0x") else raw_iv
            else:
                # 其它加密方式（SAMPLE-AES 等）不支持：留空让下载阶段报明确错误
                key_url, iv_hex = "", ""
            continue
        if line.startswith("#"):
            continue
        if not key_url:
            segments.append(M3u8Segment(url=line))
            seq += 1
            continue
        if iv_hex and len(iv_hex) == 32:
            try:
                iv = bytes.fromhex(iv_hex)
            except ValueError:
                iv = int(seq).to_bytes(16, "big")
        else:
            iv = int(seq).to_bytes(16, "big")
        segments.append(M3u8Segment(url=line, key_url=key_url, iv=iv))
        seq += 1
    return segments


def decrypt_segment(raw: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-128-CBC 解密一段并去掉 PKCS#7 填充。返回明文（完整独立 mp4）。"""
    from Crypto.Cipher import AES

    if not raw or len(raw) < 16:
        raise CloudError("录像分片过短", "media")
    if len(key) not in (16, 24, 32):
        raise CloudError("录像密钥长度不对", "media")
    block = raw[: len(raw) // 16 * 16]
    plain = AES.new(key[:16], AES.MODE_CBC, iv[:16]).decrypt(block)
    if not plain:
        raise CloudError("录像分片解密失败", "media")
    pad = plain[-1]
    if 1 <= pad <= 16 and plain[-pad:] == bytes([pad]) * pad:
        plain = plain[:-pad]
    return plain


class CloudEvents:
    """云端事件录像客户端（一个实例可给同一登录态的多台设备用）。"""

    def __init__(self, api: Any) -> None:
        self._api = api
        self._lock = threading.Lock()
        #: requests.Session 不保证线程安全；列表刷新与下载分片可能并发，串行发。
        self._net_lock = threading.Lock()
        self._ticket: tuple[str, str, str, float] | None = None
        self._http = requests.Session()
        self._http.headers.update({"User-Agent": UA})

    # -- 票据 -------------------------------------------------------------
    def _auth_data(self) -> dict[str, Any]:
        data = getattr(self._api, "auth_data", None)
        return dict(data) if isinstance(data, dict) else {}

    def _exchange_io(self, auth: dict[str, Any]) -> tuple[str, str, str]:
        """用现有登录凭据换 xiaomiio 的 ``ssecurity`` + 新 ``serviceToken``。"""
        user_id = str(auth.get("userId") or "")
        pass_token = str(auth.get("passToken") or "")
        c_user_id = str(auth.get("cUserId") or "")
        old_token = str(auth.get("serviceToken") or "")
        if not user_id or not pass_token or not old_token:
            raise CloudError("登录凭据不完整，请重新扫码登录", "auth")
        session = requests.Session()
        session.headers.update({"User-Agent": UA})
        cookies = {
            "userId": user_id,
            "passToken": pass_token,
            "cUserId": c_user_id,
            "serviceToken": old_token,
        }
        try:
            resp = session.get(LOGIN_URL, cookies=cookies, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            raise CloudError(f"云端登录态换取失败：{exc}", "network") from exc
        text = (resp.text or "").strip()
        if text.startswith("&&&START&&&"):
            text = text[len("&&&START&&&") :]
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise CloudError("云端登录态返回格式异常", "cloud") from exc
        if not isinstance(data, dict):
            raise CloudError("云端登录态返回格式异常", "cloud")
        ssecurity = str(data.get("ssecurity") or "")
        location = str(data.get("location") or "")
        if not ssecurity or not location:
            raise CloudError("云端登录态已失效，请重新扫码登录", "auth")
        try:
            session.get(location, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            raise CloudError(f"云端登录态换取失败：{exc}", "network") from exc
        new_token = ""
        for cookie in session.cookies:
            if cookie.name == "serviceToken":
                new_token = cookie.value
        if not new_token:
            for cookie in session.cookies:
                if cookie.name.lower().startswith("yetanother"):
                    new_token = cookie.value
        if not new_token:
            raise CloudError("云端没有返回服务票据，请重新扫码登录", "auth")
        return ssecurity, new_token, old_token

    def _ticket_get(self, *, force: bool = False) -> tuple[str, str, str]:
        with self._lock:
            now = time.time()
            if not force and self._ticket is not None and self._ticket[3] > now:
                return self._ticket[0], self._ticket[1], self._ticket[2]
            auth = self._auth_data()
            if not auth:
                raise CloudError("登录凭据不完整，请重新扫码登录", "auth")
            ssecurity, new_token, old_token = self._exchange_io(auth)
            self._ticket = (ssecurity, new_token, old_token, now + TICKET_TTL)
            return ssecurity, new_token, old_token

    # -- 请求 -------------------------------------------------------------
    def _fetch_text(
        self,
        path: str,
        data: dict[str, Any],
        *,
        add_token_param: bool = False,
        force: bool = False,
    ) -> tuple[str, str, str]:
        from mijiaAPI.miutils import gen_nonce, generate_enc_params, get_signed_nonce

        ssecurity, new_token, old_token = self._ticket_get(force=force)
        nonce = gen_nonce()
        signed = get_signed_nonce(ssecurity, nonce)
        payload = {"data": json.dumps(data, separators=(",", ":"))}
        params = generate_enc_params(path, "GET", signed, nonce, payload, ssecurity)
        headers = {
            "MIOT-ENCRYPT-ALGORITHM": "ENCRYPT-RC4",
            "Accept-Encoding": "identity",
            "User-Agent": UA,
        }
        cookies: dict[str, str] | None = None
        if add_token_param:
            params["yetAnotherServiceToken"] = new_token
        else:
            cookies = {"serviceToken": old_token, "yetAnotherServiceToken": new_token}
        try:
            with self._net_lock:
                resp = self._http.get(
                    f"https://{HOST}{path}",
                    params=params,
                    headers=headers,
                    cookies=cookies,
                    timeout=REQUEST_TIMEOUT,
                )
        except requests.RequestException as exc:
            raise CloudError(f"连不上云端录像服务：{exc}", "network") from exc
        if resp.status_code in (401, 403):
            if not force:
                return self._fetch_text(
                    path, data, add_token_param=add_token_param, force=True
                )
            raise CloudError("云端拒绝了录像请求，请重新扫码登录", "auth")
        if resp.status_code != 200:
            raise CloudError(f"云端录像服务返回 HTTP {resp.status_code}", "cloud")
        return resp.text, ssecurity, nonce

    def _get_json(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        from mijiaAPI.miutils import decrypt

        text, ssecurity, nonce = self._fetch_text(path, data)
        body: Any
        try:
            body = json.loads(text)
        except ValueError:
            try:
                body = json.loads(decrypt(ssecurity, nonce, text))
            except Exception as exc:  # noqa: BLE001 - 解密库可能抛各种异常
                raise CloudError("云端录像返回内容无法解析", "cloud") from exc
        if not isinstance(body, dict):
            raise CloudError("云端录像返回格式异常", "cloud")
        code = body.get("code", 0)
        if code not in (0, None, "0"):
            detail = str(body.get("message") or body.get("desc") or "")
            suffix = f"，{detail}" if detail else ""
            raise CloudError(f"云端拒绝录像请求（code={code}{suffix}）", "cloud")
        return body

    def _get_text(self, path: str, data: dict[str, Any]) -> str:
        text, _sec, _nonce = self._fetch_text(path, data, add_token_param=True)
        if "#EXTM3U" in text:
            return text
        # 失败时服务端偶尔回 JSON：尽量把 code 提出来，不把整段原文甩给用户
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("code") not in (0, None, "0"):
            raise CloudError(f"云端没有返回录像清单（code={body.get('code')}）", "cloud")
        raise CloudError("云端没有返回录像清单（可能已过期）", "cloud")

    # -- 对外 -------------------------------------------------------------
    def list_events(
        self,
        did: str,
        model: str,
        *,
        days: int = LIST_DAYS,
        max_events: int = MAX_EVENTS,
        now_ms: int | None = None,
    ) -> list[CloudEvent]:
        """拉最近 ``days`` 天的云事件列表（新→旧），用 ``nextTime`` 翻页。"""
        did = str(did or "")
        model = str(model or "")
        if not did or not model:
            raise CloudError("设备信息不完整，无法查询录像", "cloud")
        end_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        begin_ms = end_ms - int(days * 86400 * 1000)
        cursor = end_ms + 999
        events: list[CloudEvent] = []
        seen: set[str] = set()
        while len(events) < max_events:
            request = {
                "did": did,
                "model": model,
                "doorBell": True,
                "eventType": "Default",
                "needMerge": True,
                "sortType": "DESC",
                "region": "CN",
                "language": "zh_CN",
                "beginTime": begin_ms,
                "endTime": cursor,
                "limit": PAGE_LIMIT,
            }
            body = self._get_json("/common/app/get/eventlist", request)
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            units = data.get("thirdPartPlayUnits") or []
            if not isinstance(units, list):
                units = []
            added = 0
            for row in units:
                event = parse_event(row)
                if event is None or event.file_id in seen:
                    continue
                seen.add(event.file_id)
                events.append(event)
                added += 1
            next_time = data.get("nextTime")
            more = bool(data.get("isContinue"))
            if (
                not units
                or not more
                or added == 0
                or not isinstance(next_time, (int, float))
                or next_time <= begin_ms
                or next_time >= cursor
            ):
                break
            cursor = int(next_time)
        events.sort(key=lambda e: e.create_time, reverse=True)
        return events[:max_events]

    def _download(self, url: str, what: str) -> bytes:
        try:
            with self._net_lock:
                resp = self._http.get(url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            raise CloudError(f"下载{what}失败：{exc}", "network") from exc
        if resp.status_code != 200 or not resp.content:
            raise CloudError(f"下载{what}失败（HTTP {resp.status_code}）", "cloud")
        return resp.content

    def fetch_clip(
        self,
        did: str,
        model: str,
        event: CloudEvent,
        out_dir: Path,
        *,
        progress: Callable[[int, int], None] | None = None,
        cancel: Callable[[], bool] | None = None,
    ) -> list[Path]:
        """下载一条事件的全部分片、解密，按段存成 ``seg_00.mp4``… 返回路径表。"""
        did = str(did or "")
        model = str(model or "")
        if not did or not model or not event.file_id:
            raise CloudError("设备信息不完整，无法获取录像", "cloud")
        text = self._get_text(
            "/common/app/m3u8",
            {
                "did": did,
                "model": model,
                "fileId": event.file_id,
                "isAlarm": bool(event.is_alarm),
                "videoCodec": "H265",
            },
        )
        segments = parse_m3u8(text)
        if not segments:
            raise CloudError("录像清单里没有分片", "cloud")
        if any(not seg.key_url for seg in segments):
            raise CloudError("这条录像的加密方式暂不支持", "media")
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        key_cache: dict[str, bytes] = {}
        files: list[Path] = []
        total = len(segments)
        for index, seg in enumerate(segments):
            if cancel is not None and cancel():
                raise CloudError("已取消", "cancelled")
            key = key_cache.get(seg.key_url)
            if key is None:
                key = self._download(seg.key_url, "密钥")
                if len(key) < 16:
                    raise CloudError("录像密钥长度不对", "media")
                key_cache[seg.key_url] = key
            raw = self._download(seg.url, f"第 {index + 1} 段")
            plain = decrypt_segment(raw, key, seg.iv)
            if len(plain) < 8:
                raise CloudError(f"第 {index + 1} 段解密失败", "media")
            path = out / f"seg_{index:02d}.mp4"
            path.write_bytes(plain)
            files.append(path)
            if progress is not None:
                try:
                    progress(index + 1, total)
                except Exception:  # noqa: BLE001 - 进度回调失败不该影响下载
                    pass
        return files


__all__ = [
    "CloudError",
    "CloudEvent",
    "CloudEvents",
    "EVENT_LABELS",
    "M3u8Segment",
    "decrypt_segment",
    "event_label",
    "parse_event",
    "parse_m3u8",
]
