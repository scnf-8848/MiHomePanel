# SPDX-License-Identifier: GPL-3.0-or-later
"""门锁详情页视频组件 / 云事件录像（2026-12-16）。

离线门禁：不碰真设备、不联网、不读真实数据目录。
覆盖：
  1. 判据 ``has_video_services`` / ``is_camera`` 不变（监控页仍不把锁当摄像头）；
  2. ``CameraService._open``：门锁放行；-106 翻成「门锁当前获取不到画面」；
     离线文案；摄像头 / 非视频设备原样；
  3. ``core/cloud_events.py``：事件解析、标签、m3u8 解析、AES 解密、翻页去重、
     分片下载、凭据缺失；
  4. ``core/fmp4_merge.py``：fMP4 分片改 box 合并（序号 / tfdt / base 偏移 / 回退）；
  5. ``CameraView`` 本地文件适配：file URL 不加 ``?video``、不建旁路、可关闲置释放；
  5. ``DetailDialog``：带视频服务的门锁出画面区块 + 不建云台 + 录像回放入口分流；
     灯不出；摄像头仍走原路；
  6. ``CloudPlaybackWindow``：列表分组、点击映射、分片连播、进度文案、关窗清临时目录；
  7. ``close_all_cloud_playbacks``。

用法：``PYTHONPATH=. .venv/Scripts/python.exe scripts/verify_lock_camera.py``
"""

from __future__ import annotations

import os
import shutil
import struct
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MIHOME_NO_TRAY", "1")
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="mihome-verify-lock-camera-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP_ROOT / "data")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core import camera as cam  # noqa: E402
from mihome.core.camera import (  # noqa: E402
    LOCK_OFFLINE_MESSAGE,
    LOCK_STANDBY_MESSAGE,
    VIDEO_SERVICES,
    CameraError,
    CameraService,
    has_video_services,
    is_camera,
    is_video_capable,
)
from mihome.core.cloud_events import (  # noqa: E402
    CloudError,
    CloudEvent,
    CloudEvents,
    decrypt_segment,
    event_label,
    parse_event,
    parse_m3u8,
)
from mihome.core.fmp4_merge import merge_fragments  # noqa: E402
from mihome.core.tree import DeviceNode  # noqa: E402
from mihome.ui import theme  # noqa: E402
from mihome.ui.camera_popout import CameraPopoutWindow  # noqa: E402
from mihome.ui.camera_view import CameraView  # noqa: E402
from mihome.ui.cloud_playback_window import (  # noqa: E402
    CloudPlaybackWindow,
    _prepare_clip_files,
    close_all_cloud_playbacks,
)
from mihome.ui.detail import DetailDialog  # noqa: E402

FAILS: list[str] = []
N = 0


def check(name: str, got, want) -> None:
    global N
    N += 1
    ok = got == want
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {got!r}")
    if not ok:
        FAILS.append(f"{name} → 期望 {want!r}，实际 {got!r}")


def check_true(name: str, ok: object, detail: str = "") -> None:
    global N
    N += 1
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}{('  ' + detail) if detail else ''}")
    if not ok:
        FAILS.append(f"{name} {detail}")


class _Spec:
    """只实现 ``service(name)`` 的假规格。"""

    def __init__(self, names: tuple[str, ...] = ()) -> None:
        self.names = set(names)

    def service(self, name: str):
        return SimpleNamespace(name=name) if name in self.names else None


def _node(
    did: str,
    model: str,
    *,
    video: bool = False,
    online: bool = True,
    name: str = "示例设备",
) -> DeviceNode:
    return DeviceNode(
        did=did,
        name=name,
        model=model,
        spec_type="lock:0000A038:test:1",
        online=online,
        video_capable=video,
    )


def _client() -> SimpleNamespace:
    return SimpleNamespace(
        raw=lambda: SimpleNamespace(
            auth_data={"userId": "100000000", "passToken": "placeholder-token"}
        )
    )


def test_service_predicate() -> None:
    print("\n1) 判据：服务在规格里，不在品类里")
    for name in VIDEO_SERVICES:
        check(f"规格带 {name} → 有视频服务", has_video_services(_Spec((name,))), True)
    check("无视频服务 → False", has_video_services(_Spec()), False)
    check("None 规格 → False", has_video_services(None), False)
    check("锁不是摄像头品类", is_camera("xiaomi.lock.s1", "lock"), False)
    check("锁 model 不含 camera", is_camera("loock.lock.401", "lock"), False)
    check("摄像头仍是摄像头", is_camera("chuangmi.camera.069a01", "camera"), True)
    lock = _node("1000000001", "xiaomi.lock.s1", video=True)
    check(
        "video_capable 节点算可播",
        is_video_capable(lock, "lock", _Spec()),
        True,
    )
    check(
        "规格带服务即便节点未标也算可播",
        is_video_capable(_node("1000000002", "xiaomi.lock.s1"), "lock", _Spec(("p2p-stream",))),
        True,
    )
    check("灯不算可播", is_video_capable(_node("1000000003", "yeelink.light.lamp22"), "light", None), False)


def test_camera_open_errors() -> None:
    print("\n2) CameraService._open：门锁放行与 -106 文案")
    svc = CameraService()
    svc._cleaned_stale = True  # 不扫描数据目录里的残留进程
    orig_find = cam.find_binary
    cam.find_binary = lambda explicit=None: Path("go2rtc.exe")  # type: ignore[assignment]

    def reject(client, did, bind_port=0):
        raise CameraError("远程取流授权被拒绝（code=-106）", "relay_auth")

    svc._ensure_relay = reject  # type: ignore[method-assign]
    client = _client()
    try:
        # 门锁（非实时档）：放行到 relay 申请，-106 翻成能照着做的话
        try:
            svc.open(client, _node("1000000001", "xiaomi.lock.s1", video=True))
            check("门锁 -106 应抛错", False, True)
        except CameraError as exc:
            check("门锁 -106 kind", exc.kind, "lock_standby")
            check("门锁 -106 文案", str(exc), LOCK_STANDBY_MESSAGE)
            check("门锁 -106 不甩 code 给用户", "-106" in str(exc), False)
            check("门锁 -106 保留原始 cause", isinstance(exc.__cause__, CameraError), True)

        # 门锁离线：给门锁自己的文案，而不是通用「设备离线，无法取流」
        try:
            svc.open(client, _node("1000000002", "xiaomi.lock.s1", video=True, online=False))
            check("门锁离线应抛错", False, True)
        except CameraError as exc:
            check("门锁离线 kind", exc.kind, "offline")
            check("门锁离线文案", str(exc), LOCK_OFFLINE_MESSAGE)

        # 摄像头：-106 原样保留（不套门锁文案）
        try:
            svc.open(client, _node("1000000003", "chuangmi.camera.069a01"))
            check("摄像头 -106 应抛错", False, True)
        except CameraError as exc:
            check("摄像头 -106 kind 不变", exc.kind, "relay_auth")
            check("摄像头 -106 文案含原 code", "-106" in str(exc), True)

        # 非视频设备：依然直接拒绝
        try:
            svc.open(client, _node("1000000004", "yeelink.light.lamp22"))
            check("灯应抛错", False, True)
        except CameraError as exc:
            check("非视频设备 kind", exc.kind, "not_camera")

        # 门锁在线（模拟 relay 成功之后走到 go2rtc 启动前）：不因 not_camera 被拒
        # —— 通过让 _ensure_relay 抛一个别的错来看是否已经过校验
        def other(client_, did, bind_port=0):
            raise CameraError("中继握手超时", "relay_timeout")

        svc._ensure_relay = other  # type: ignore[method-assign]
        try:
            svc.open(client, _node("1000000005", "loock.lock.401", video=True))
            check("门锁其它错误应抛", False, True)
        except CameraError as exc:
            check("门锁其它错误 kind 原样", exc.kind, "relay_timeout")
            check("门锁其它错误文案原样", str(exc), "中继握手超时")
    finally:
        cam.find_binary = orig_find  # type: ignore[assignment]


def test_cloud_events_parsing() -> None:
    print("\n3) 云事件解析 / m3u8 / AES 解密")
    row = {
        "fileId": "placeholder-file-1",
        "createTime": 1797300000000,
        "expireTime": 1797559200000,
        "duration": 9.023,
        "eventType": "FaceUnlock",
        "isAlarm": True,
        "channel": "0",
    }
    ev = parse_event(row)
    check_true("有效行解析成功", ev is not None)
    assert ev is not None
    check("事件时长保留 float", ev.duration, 9.023)
    check("事件类型", ev.event_type, "FaceUnlock")
    check("事件标签", ev.label, "人脸解锁")
    check("时长文案", ev.duration_text, "9 秒")
    check("缺 fileId 丢弃", parse_event({"createTime": 1}), None)
    check("createTime 非正丢弃", parse_event({**row, "createTime": 0}), None)
    check("非 dict 丢弃", parse_event("x"), None)
    check("Pass 标签", event_label("Pass"), "有人经过")
    check("复合标签", event_label("FaceUnlock:Pass"), "人脸解锁 · 有人经过")
    check("空类型兜底", event_label(""), "门锁事件")
    check("未知类型保留原文", event_label("SomeoneKnocks"), "SomeoneKnocks")

    m3u8 = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-VERSION:7",
            "#EXT-X-MEDIA-SEQUENCE:3",
            '#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/key",IV=0x000102030405060708090A0B0C0D0E0F',
            "#EXTINF:3.002,",
            "https://example.invalid/a.mp4",
            "#EXT-X-DISCONTINUITY",
            "#EXTINF:2.15,",
            "https://example.invalid/b.mp4",
            "#EXT-X-ENDLIST",
        ]
    )
    segs = parse_m3u8(m3u8)
    check("m3u8 两段", len(segs), 2)
    check("首段 URL", segs[0].url, "https://example.invalid/a.mp4")
    check("密钥地址", segs[0].key_url, "https://example.invalid/key")
    check("显式 IV", segs[0].iv.hex(), "000102030405060708090a0b0c0d0e0f")
    check("两段共用 IV", segs[1].iv, segs[0].iv)
    no_iv = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-MEDIA-SEQUENCE:2",
            '#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/key"',
            "https://example.invalid/c.mp4",
        ]
    )
    seg_no_iv = parse_m3u8(no_iv)
    check("缺 IV 按序号补", seg_no_iv[0].iv, (2).to_bytes(16, "big"))

    from Crypto.Cipher import AES

    key = bytes(range(16))
    iv = bytes(reversed(range(16)))
    plain = b"\x00\x00\x00\x18ftypisom" + bytes(range(96))
    pad = 16 - len(plain) % 16
    enc = AES.new(key, AES.MODE_CBC, iv).encrypt(plain + bytes([pad]) * pad)
    check("AES 解密 + 去填充", decrypt_segment(enc, key, iv), plain)
    try:
        decrypt_segment(b"\x00", key, iv)
        check("过短分片应抛错", False, True)
    except CloudError as exc:
        check("过短分片 kind", exc.kind, "media")


def test_cloud_events_network() -> None:
    print("\n4) 云事件列表翻页 / 分片下载（假 HTTP）")
    now = 1_800_000_000_000
    pages = [
        {
            "code": 0,
            "data": {
                "isContinue": True,
                "nextTime": now - 2000,
                "thirdPartPlayUnits": [
                    {"fileId": "f1", "createTime": now - 1000, "duration": 9.0, "eventType": "Pass"},
                    {"fileId": "f2", "createTime": now - 2000, "duration": 6.2, "eventType": "FaceUnlock"},
                ],
            },
        },
        {
            "code": 0,
            "data": {
                "isContinue": False,
                "nextTime": now - 5000,
                "thirdPartPlayUnits": [
                    {"fileId": "f2", "createTime": now - 2000, "duration": 6.2, "eventType": "FaceUnlock"},
                    {"fileId": "f3", "createTime": now - 3000, "duration": 3.5, "eventType": "Pass"},
                ],
            },
        },
    ]
    calls: list[dict] = []

    def fake_get_json(path: str, data: dict) -> dict:
        calls.append({"path": path, **data})
        return pages.pop(0)

    ce = CloudEvents(SimpleNamespace(auth_data={}))
    ce._get_json = fake_get_json  # type: ignore[method-assign]
    events = ce.list_events("1000000001", "xiaomi.lock.s1", now_ms=now)
    check("列表条数（去重）", len(events), 3)
    check("新→旧排序", [e.file_id for e in events], ["f1", "f2", "f3"])
    check("翻页 2 次", len(calls), 2)
    check("走 eventlist 端点", calls[0]["path"], "/common/app/get/eventlist")
    check("limit=20", calls[0]["limit"], 20)
    check("首请求 endTime=now+999", calls[0]["endTime"], now + 999)
    check("beginTime=7 天前", calls[0]["beginTime"], now - 7 * 86400 * 1000)
    check("第二页 endTime=nextTime", calls[1]["endTime"], now - 2000)
    check("第二页漏出 beginTime 不变", calls[1]["beginTime"], now - 7 * 86400 * 1000)

    # 凭据缺失：不发网络直接报 auth
    bare = CloudEvents(SimpleNamespace(auth_data={}))
    try:
        bare.list_events("1000000001", "xiaomi.lock.s1")
        check("凭据缺失应抛错", False, True)
    except CloudError as exc:
        check("凭据缺失 kind", exc.kind, "auth")

    # 分片下载 → 解密 → 落盘
    from Crypto.Cipher import AES

    key = b"0123456789abcdef"
    iv = bytes(16)
    iv_hex = "00" * 16

    def make_seg(prefix: bytes) -> bytes:
        body = b"\x00\x00\x00\x18ftypisom" + prefix + b"\x00" * 40
        pad = 16 - len(body) % 16
        return AES.new(key, AES.MODE_CBC, iv).encrypt(body + bytes([pad]) * pad)

    m3u8 = "\n".join(
        [
            "#EXTM3U",
            f'#EXT-X-KEY:METHOD=AES-128,URI="https://example.invalid/key",IV=0x{iv_hex}',
            "#EXTINF:3.0,",
            "https://example.invalid/s0.mp4",
            "#EXTINF:3.0,",
            "https://example.invalid/s1.mp4",
            "#EXT-X-ENDLIST",
        ]
    )
    seg_blobs = {
        "https://example.invalid/key": key,
        "https://example.invalid/s0.mp4": make_seg(b"seg0"),
        "https://example.invalid/s1.mp4": make_seg(b"seg1"),
    }
    download_log: list[str] = []

    def fake_text(path: str, data: dict) -> str:
        check_true("m3u8 请求带 fileId", bool(data.get("fileId")))
        return m3u8

    def fake_download(url: str, what: str) -> bytes:
        download_log.append(url)
        return seg_blobs[url]

    ce2 = CloudEvents(SimpleNamespace(auth_data={}))
    ce2._get_text = fake_text  # type: ignore[method-assign]
    ce2._download = fake_download  # type: ignore[method-assign]
    out_dir = _TMP_ROOT / "clip-ok"
    progress: list[tuple[int, int]] = []
    files = ce2.fetch_clip(
        "1000000001",
        "xiaomi.lock.s1",
        CloudEvent("f1", now, 6.0, "Pass"),
        out_dir,
        progress=lambda done, total: progress.append((done, total)),
    )
    check("产出 2 个分片", len(files), 2)
    check("分片文件名", [f.name for f in files], ["seg_00.mp4", "seg_01.mp4"])
    check("首片已解密", files[0].read_bytes().startswith(b"\x00\x00\x00\x18ftypisomseg0"), True)
    check("末片已解密", files[1].read_bytes().startswith(b"\x00\x00\x00\x18ftypisomseg1"), True)
    check("进度回调", progress, [(1, 2), (2, 2)])
    check("密钥只下一次", download_log.count("https://example.invalid/key"), 1)

    # 取消：在下载前就停
    ce2.fetch_clip = ce2.fetch_clip  # 保持同一实例
    try:
        ce2.fetch_clip(
            "1000000001",
            "xiaomi.lock.s1",
            CloudEvent("f1", now, 6.0, "Pass"),
            _TMP_ROOT / "clip-cancel",
            cancel=lambda: True,
        )
        check("取消应抛错", False, True)
    except CloudError as exc:
        check("取消 kind", exc.kind, "cancelled")
    check("取消后不落文件", list((_TMP_ROOT / "clip-cancel").glob("*")), [])


def _tbox(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _test_trak(tid: int, timescale: int, codec: bytes, handler: bytes = b"vide") -> bytes:
    tkhd = bytearray(84)
    struct.pack_into(">I", tkhd, 12, tid)
    struct.pack_into(">II", tkhd, 76, 1920 << 16, 1080 << 16)
    mdhd = bytearray(24)
    struct.pack_into(">I", mdhd, 12, timescale)
    hdlr = bytes(8) + handler + bytes(12)
    stsd = bytes(8) + struct.pack(">I4s", 16, codec)
    stbl = _tbox(b"stbl", _tbox(b"stsd", stsd))
    minf = _tbox(b"minf", stbl)
    mdia = _tbox(b"mdia", _tbox(b"mdhd", bytes(mdhd)) + _tbox(b"hdlr", hdlr) + minf)
    return _tbox(b"trak", _tbox(b"tkhd", bytes(tkhd)) + mdia)


def _test_moov(codec: bytes = b"hvc1", timescale: int = 90000) -> bytes:
    trak = _test_trak(1, timescale, codec)
    trex = _tbox(b"trex", bytes(4) + struct.pack(">IIIII", 1, 1, 0, 0, 0))
    return _tbox(b"moov", trak + _tbox(b"mvex", trex))


def _test_moov_two() -> bytes:
    traks = _test_trak(1, 1000, b"hvc1", b"vide") + _test_trak(2, 500, b"mp4a", b"soun")
    trex1 = _tbox(b"trex", bytes(4) + struct.pack(">IIIII", 1, 1, 0, 0, 0))
    trex2 = _tbox(b"trex", bytes(4) + struct.pack(">IIIII", 2, 1, 0, 0, 0))
    return _tbox(b"moov", traks + _tbox(b"mvex", trex1 + trex2))


def _test_moof(seq: int, bmdt: int, durations: list[int], base_off: int) -> tuple[bytes, bytes]:
    n = len(durations)
    entries = b"".join(struct.pack(">II", d, 4) for d in durations)

    def build(data_off: int) -> bytes:
        mfhd = _tbox(b"mfhd", bytes(4) + struct.pack(">I", seq))
        tfhd = _tbox(
            b"tfhd",
            struct.pack(">II", 0x39, 1) + struct.pack(">qIII", base_off, 0, 0, 0),
        )
        tfdt = _tbox(b"tfdt", b"\x01\x00\x00\x00" + struct.pack(">Q", bmdt))
        trun = _tbox(
            b"trun", struct.pack(">II", 0x301, n) + struct.pack(">i", data_off) + entries
        )
        traf = _tbox(b"traf", tfhd + tfdt + trun)
        return _tbox(b"moof", mfhd + traf)

    moof = build(0)
    moof = build(len(moof) + 8)
    return moof, _tbox(b"mdat", bytes([seq & 0xFF]) * (n * 4))


def _test_segment(specs: list[tuple[int, int, list[int]]], *, codec: bytes = b"hvc1") -> bytes:
    out = _tbox(b"ftyp", b"isom" + bytes(4) + b"isom") + _test_moov(codec)
    for seq, bmdt, durations in specs:
        moof, mdat = _test_moof(seq, bmdt, durations, 1290)
        out += moof + mdat
    return out + _tbox(b"mfra", bytes(16))


def _top_boxes(data: bytes) -> list[tuple[bytes, int, int]]:
    out: list[tuple[bytes, int, int]] = []
    pos = 0
    while pos + 8 <= len(data):
        size, typ = struct.unpack(">I4s", data[pos : pos + 8])
        if size < 8 or pos + size > len(data):
            break
        out.append((typ, pos, pos + size))
        pos += size
    return out


def _moof_fields(moof: bytes) -> tuple[int, int, int]:
    """取 moof 的 (mfhd seq, tfdt bmdt, tfhd base_data_offset)。"""
    seq = bmdt = base = 0
    pos = 8
    while pos + 8 <= len(moof):
        size, typ = struct.unpack(">I4s", moof[pos : pos + 8])
        ps = pos + 8
        if typ == b"traf":
            sub = ps
            while sub + 8 <= pos + size:
                ssize, styp = struct.unpack(">I4s", moof[sub : sub + 8])
                sps = sub + 8
                if styp == b"tfhd":
                    base = struct.unpack(">q", moof[sps + 8 : sps + 16])[0]
                elif styp == b"tfdt":
                    bmdt = struct.unpack(">Q", moof[sps + 4 : sps + 12])[0]
                sub += ssize
        elif typ == b"mfhd":
            seq = struct.unpack(">I", moof[ps + 4 : ps + 8])[0]
        pos += size
    return seq, bmdt, base


def test_fmp4_merge() -> None:
    print("\n4b) fMP4 分片重封装（合并连续播放）")
    work = _TMP_ROOT / "merge"
    work.mkdir(parents=True, exist_ok=True)
    seg0 = work / "s0.mp4"
    seg1 = work / "s1.mp4"
    seg0.write_bytes(
        _test_segment([(1, 9, [1000, 2000]), (7, 9, [500])])
    )  # 多 moof（鹿客形态）
    seg1.write_bytes(_test_segment([(4, 9, [1250, 1250])]))
    out = merge_fragments([seg0, seg1], work / "merged.mp4")
    check_true("合并成功", out is not None and out.exists())
    assert out is not None
    data = out.read_bytes()
    boxes = _top_boxes(data)
    check("顶层只剩一组 ftyp/moov + 3 组 moof/mdat", [t for t, _s, _e in boxes][:2],
          [b"ftyp", b"moov"])
    check("无 mfra", any(t == b"mfra" for t, _s, _e in boxes), False)
    check("防空行合并未丢包", [t for t, _s, _e in boxes][2:],
          [b"moof", b"mdat"] * 3)
    prefix = _tbox(b"ftyp", b"isom" + bytes(4) + b"isom") + _test_moov()
    check_true("输出以第一段 ftyp+moov 开头", data.startswith(prefix))
    moofs = [(s, e) for t, s, e in boxes if t == b"moof"]
    fields = [_moof_fields(data[s:e]) for s, e in moofs]
    check("moof 序号全局递增", [f[0] for f in fields], [1, 2, 3])
    check("tfdt 按轨道时长累加", [f[1] for f in fields], [0, 3000, 3500])
    check("base_data_offset 改写到新 moof 偏移", [f[2] for f in fields],
          [s for s, _e in moofs])
    mdats = [data[s + 8 : e] for t, s, e in boxes if t == b"mdat"]
    check("mdat 内容原样保留", mdats, [b"\x01" * 8, b"\x07" * 4, b"\x04" * 8])

    # 结构不兼容：moov 轨道签名不同 → 返回 None，不产出文件
    bad = work / "bad";
    bad.write_bytes(_test_segment([(1, 9, [1000])], codec=b"avc1"))
    fallback_out = work / "bad_merged.mp4"
    check("编码格式不一致回退", merge_fragments([seg0, bad], fallback_out), None)
    check("回退不留半成品", fallback_out.exists(), False)
    check("截断分片回退", merge_fragments([seg0], work / "none.mp4"), None)
    broken = work / "trunc.mp4"
    broken.write_bytes(seg1.read_bytes()[:20])
    check("损坏分片回退", merge_fragments([seg0, broken], work / "broken.mp4"), None)

    # 音视频同步：同段两轨共用一个段起点（否则短轨逐段累计会让声音越漂越远）
    def two_track_seg(seq: int, v_ticks: int, a_ticks: int) -> bytes:
        trafs = bytearray()
        for tid, ticks in ((1, v_ticks), (2, a_ticks)):
            tfhd = _tbox(
                b"tfhd",
                struct.pack(">II", 0x39, tid) + struct.pack(">qIII", 1294, 0, 0, 0),
            )
            tfdt = _tbox(b"tfdt", b"\x01\x00\x00\x00" + struct.pack(">Q", 999))
            trun = _tbox(
                b"trun",
                struct.pack(">II", 0x301, 1) + struct.pack(">i", 0)
                + struct.pack(">II", ticks, 4),
            )
            trafs += _tbox(b"traf", tfhd + tfdt + trun)
        moof = _tbox(b"moof", _tbox(b"mfhd", bytes(4) + struct.pack(">I", seq)) + bytes(trafs))
        return moof + _tbox(b"mdat", bytes(4 * seq))

    m0 = work / "m0.mp4"
    m1 = work / "m1.mp4"
    head = _tbox(b"ftyp", b"isom" + bytes(4) + b"isom") + _test_moov_two()
    m0.write_bytes(head + two_track_seg(1, 3000, 1200))  # 3.0s / 2.4s
    m1.write_bytes(head + two_track_seg(1, 2000, 800))  # 2.0s / 1.6s
    two_out = merge_fragments([m0, m1], work / "two.mp4")
    check_true("双轨合并成功", two_out is not None)
    assert two_out is not None
    tdata = two_out.read_bytes()
    tboxes = _top_boxes(tdata)
    tmoofs = [(s, e) for t, s, e in tboxes if t == b"moof"]
    vals = {1: [], 2: []}
    for s, e in tmoofs:
        pos = s + 8
        while pos < e:
            size, typ = struct.unpack(">I4s", tdata[pos : pos + 8])
            if typ == b"traf":
                sub = pos + 8
                while sub < pos + size:
                    ssize, styp = struct.unpack(">I4s", tdata[sub : sub + 8])
                    sps = sub + 8
                    if styp == b"tfhd":
                        tid = struct.unpack(">I", tdata[sps + 4 : sps + 8])[0]
                    elif styp == b"tfdt":
                        vals[tid].append(struct.unpack(">Q", tdata[sps + 4 : sps + 12])[0])
                    sub += ssize
            pos += size
    check("视频段起点按最长轨推进", vals[1], [0, 3000])
    check("音频第二段与视频同起点（不按自身 1200 累加）", vals[2], [0, 1500])

    # 窗口准备步骤：合并成功删分片；失败保留分片
    p0 = work / "p0.mp4"
    p1 = work / "p1.mp4"
    p0.write_bytes(seg0.read_bytes())
    p1.write_bytes(seg1.read_bytes())
    prepared = _prepare_clip_files([p0, p1], work / "prep-ok")
    check("准备步骤只留一个合并文件", len(prepared), 1)
    check("合并文件名", prepared[0].name, "merged.mp4")
    check("成功后清掉原始分片", [p0.exists(), p1.exists()], [False, False])
    q0 = work / "q0.mp4"
    q1 = work / "q1.mp4"
    q0.write_bytes(seg0.read_bytes())
    q1.write_bytes(bad.read_bytes())
    kept = _prepare_clip_files([q0, q1], work / "prep-fail")
    check("失败时保留原分片", kept, [q0, q1])
    single = [work / "only.mp4"]
    check("单分片不合并", _prepare_clip_files(single, work / "prep-single"), single)


def test_camera_view_local_file() -> None:
    print("\n5) CameraView 本地文件适配")
    check(
        "RTSP 仍加 ?video",
        CameraView._variant("rtsp://127.0.0.1:8554/cam_x", "video"),
        "rtsp://127.0.0.1:8554/cam_x?video",
    )
    check(
        "RTSP 已有 query 用 &",
        CameraView._variant("rtsp://127.0.0.1:8554/cam_x?channel=0", "audio"),
        "rtsp://127.0.0.1:8554/cam_x?channel=0&audio",
    )
    # 本地文件 URL（带编码字符，确认不会被拼上 ?video）
    file_url = "file:///C:/Temp/seg%2001.mp4"
    check("file URL 不加参数", CameraView._variant(file_url, "video"), file_url)
    view = CameraView(theme.DARK, theme.DARK.accent)
    view._url = file_url
    view._ensure_side_audio()
    check("本地文件不建旁路音频", view._side_player, None)
    view.set_idle_release(None)
    check("可关闲置释放", view._idle_ms, 0)
    view.set_idle_release(180)
    check("恢复闲置释放", view._idle_ms, 180000)
    view.release_player()


def _dialog_for(app: QApplication, kind: str):
    import verify_card_style as V

    prefs = V.fresh_prefs(_TMP_ROOT / f"prefs-{kind}")
    if kind == "lock":
        st = V.make_state(did="1000000001", category="lock", name="示例-门锁")
        st.node = _node("1000000001", "xiaomi.lock.s1", video=True, name="示例-门锁")
        st.spec = _Spec(("p2p-stream", "video-doorbell", "door-lock-camera"))
    elif kind == "camera":
        st = V.make_state(did="1000000002", category="camera", name="示例-摄像头")
        st.node = _node("1000000002", "chuangmi.camera.069a01", name="示例-摄像头")
        st.node.model = "chuangmi.camera.069a01"
        st.spec = None
    else:
        st = V.make_state(did="1000000003", category="light", name="示例-吸顶灯")
    store = V.LooseStore(prefs, [st])
    return DetailDialog(st, store, theme.DARK, None), store, st


def test_detail_dialog(app: QApplication) -> None:
    print("\n6) 详情页：门锁出画面区块、录像回放入口分流")
    lock_node = _node("1000000001", "xiaomi.lock.s1", video=True, name="示例-门锁")

    orig_reload = CloudPlaybackWindow.reload
    CloudPlaybackWindow.reload = lambda self: None  # type: ignore[method-assign]
    try:
        dlg, _store, st = _dialog_for(app, "lock")
        check_true("门锁详情页有画面控件", dlg.camera_view is not None)
        check_true("门锁详情页有录像回放按钮", getattr(dlg, "_playback_btn", None) is not None)
        check("门锁不建云台盘", dlg._ptz, None)
        check("门锁标记为非摄像头品类", dlg._device_is_camera, False)
        # 不论档位都出画面区块：这里状态里没写 mode / live-video-streaming 也照样建了
        check_true("门锁无档位属性也显示画面组件", dlg.camera_view is not None)

        # 录像回放走云事件窗口
        dlg._open_playback()
        check_true("点录像回放建云回放窗口", isinstance(dlg._cloud_win, CloudPlaybackWindow))
        win = dlg._cloud_win
        dlg._open_playback()
        check_true("重复点击不重建窗口", dlg._cloud_win is win)
        win.close()
        check("关窗后引用清空", dlg._cloud_win, None)
        dlg._open_playback()
        check_true("再次点击能重开", isinstance(dlg._cloud_win, CloudPlaybackWindow))
        dlg.close()
        check("详情页关闭一并收掉云回放窗口", dlg._cloud_win, None)

        # 独立窗口（画面右上角弹出）：门锁不建云台圆盘，也不探云台能力
        orig_probe = CameraPopoutWindow._probe_ptz
        CameraPopoutWindow._probe_ptz = lambda self: None  # type: ignore[method-assign]
        try:
            dlg._toggle_camera_popout()
            pop = dlg._cam_popout
            check_true("门锁弹到独立窗口", pop is not None)
            check("门锁独立窗口不建云台盘", getattr(pop, "_ptz", "x"), None)
            check("门锁独立窗口不探云台能力", getattr(pop, "_ptz_ok", "x"), None)
            pop.close()
        finally:
            CameraPopoutWindow._probe_ptz = orig_probe  # type: ignore[method-assign]

        # 灯：不出画面区块、没有录像回放按钮
        lamp, _s2, _st2 = _dialog_for(app, "light")
        check("灯没有画面控件", lamp.camera_view, None)
        check("灯没有录像回放按钮", getattr(lamp, "_playback_btn", None), None)
        lamp.close()

        # 摄像头：仍走原路（有云台盘、标记为摄像头）
        camdlg, _s3, _st3 = _dialog_for(app, "camera")
        check_true("摄像头有画面控件", camdlg.camera_view is not None)
        check("摄像头标记为摄像头品类", camdlg._device_is_camera, True)
        check_true("摄像头仍有云台盘", camdlg._ptz is not None)
        orig_probe2 = CameraPopoutWindow._probe_ptz
        CameraPopoutWindow._probe_ptz = lambda self: None  # type: ignore[method-assign]
        try:
            camdlg._toggle_camera_popout()
            cpop = camdlg._cam_popout
            check_true("摄像头弹到独立窗口", cpop is not None)
            check_true("摄像头独立窗口仍有云台盘", getattr(cpop, "_ptz", None) is not None)
            cpop.close()
        finally:
            CameraPopoutWindow._probe_ptz = orig_probe2  # type: ignore[method-assign]
        camdlg.close()
    finally:
        CloudPlaybackWindow.reload = orig_reload  # type: ignore[method-assign]
    del lock_node, st


def test_cloud_window(app: QApplication) -> None:
    print("\n7) CloudPlaybackWindow：列表 / 连播 / 清理")
    now = int(time.time() * 1000)
    node = _node("1000000001", "xiaomi.lock.s1", video=True, name="示例-门锁")
    orig_reload = CloudPlaybackWindow.reload
    CloudPlaybackWindow.reload = lambda self: None  # type: ignore[method-assign]
    closed: list[bool] = []
    try:
        win = CloudPlaybackWindow(SimpleNamespace(raw=lambda: None), node, theme.DARK)
        win.closed.connect(lambda: closed.append(True))
        check_true("初始占位页", win._stack.currentWidget() is win._placeholder)
        check("初始无事件", win._events, [])

        ev1 = CloudEvent("f1", now, 9.0, "Pass")
        ev2 = CloudEvent("f2", now - 86400 * 1000, 6.2, "FaceUnlock")
        win._on_listed(win._list_token, [ev1, ev2], "")
        check("两个日期分组", win._tree.topLevelItemCount(), 2)
        day0 = win._tree.topLevelItem(0)
        check_true("天节点默认展开", day0.isExpanded())
        check_true("事件行含中文标签", "有人经过" in day0.child(0).text(0), day0.child(0).text(0))
        check_true("事件行含时长", "9 秒" in day0.child(0).text(0))
        check_true("状态显示条数", "共 2 条" in win._status.text(), win._status.text())
        # 过期的 token 不算数
        win._on_listed(win._list_token - 1, [ev1], "")
        check("过期列表结果被忽略", win._tree.topLevelItemCount(), 2)

        # 点击事件行 → 按索引触发播放
        picked: list[CloudEvent] = []
        real_play_event = win._play_event
        win._play_event = lambda ev: picked.append(ev)  # type: ignore[method-assign]
        win._on_item_clicked(day0.child(0), 0)
        check("点击事件行触发播放", picked, [ev1])
        # 点击天节点 → 收起 / 展开（箭头跟着换）
        win._on_item_clicked(day0, 0)
        check("点天节点收起", day0.isExpanded(), False)
        check_true("收起后箭头朝右", day0.text(0).startswith("▸"), day0.text(0))
        win._on_item_clicked(day0, 0)
        check("再点展开", day0.isExpanded(), True)
        check_true("展开后箭头朝下", day0.text(0).startswith("▾"), day0.text(0))
        win._play_event = real_play_event  # type: ignore[method-assign]

        # 列表失败：左栏给出原因 + 重试
        win._on_listed(win._list_token, [], "连不上云端录像服务")
        check_true("列表失败切提示页", win._list_stack.currentWidget() is win._list_tip_page)
        check("列表失败文案", win._list_tip.text(), "连不上云端录像服务")
        check_true("重试按钮可见", win._list_retry.isVisible() or not win.isVisible())
        win._on_listed(win._list_token, [], "")
        check("空列表文案", win._list_tip.text(), "最近 3 天没有云端事件录像")

        # 下载进度文案
        win._last_event = ev1
        win._on_clip_progress(win._clip_token, 1, 2)
        check("进度文案", win._status.text(), "正在下载录像（1/2 段）…")

        # 分片连播：换假播放（不真起解码器）
        clip_dir = _TMP_ROOT / "clip-win"
        clip_dir.mkdir(parents=True, exist_ok=True)
        fakes = []
        for i in range(2):
            p = clip_dir / f"seg_{i:02d}.mp4"
            p.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(32))
            fakes.append(p)
        played: list[str] = []
        win._view.play = lambda url: played.append(url)  # type: ignore[method-assign]
        win._on_clipped(win._clip_token, fakes, "")
        check_true("切到播放器页", win._stack.currentWidget() is win._view)
        check("播第 1 段", played, [fakes[0].as_uri()])
        check("段序号 0", win._seg, 0)
        win._on_view_finished()
        check("播完自动接第 2 段", played, [fakes[0].as_uri(), fakes[1].as_uri()])
        check("段序号 1", win._seg, 1)
        win._on_view_finished()
        check_true("末段播完显示结束", "播放结束" in win._status.text(), win._status.text())
        check("末段后不再重播", len(played), 2)

        # 合并成单文件后：直接播一个文件，文案不再显示「第 1/1 段」
        single = clip_dir / "merged.mp4"
        single.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(32))
        played.clear()
        win._last_event = ev1
        win._on_clipped(win._clip_token, [single], "")
        check("单文件播放地址", played, [single.as_uri()])
        check("单文件不显示段号", win._playing_text(),
              f"{ev1.time_text} · 有人经过 · {ev1.duration_text}")
        win._on_view_finished()
        check_true("单文件播完显示结束", "播放结束" in win._status.text(), win._status.text())

        # 下载失败：占位页显示原因
        win._on_clipped(win._clip_token, [], "下载录像失败：超时")
        check("下载失败文案", win._placeholder.text(), "下载录像失败：超时")
        check_true("下载失败回占位页", win._stack.currentWidget() is win._placeholder)

        # 关窗：清临时目录、发 closed
        keep_dir = _TMP_ROOT / "clip-close"
        keep_dir.mkdir(parents=True, exist_ok=True)
        (keep_dir / "seg_00.mp4").write_bytes(b"x")
        win._clip_dir = keep_dir
        win.close()
        check("关窗发 closed", closed, [True])
        check("关窗清临时分片目录", keep_dir.exists(), False)

        # close_all_cloud_playbacks
        w1 = CloudPlaybackWindow(SimpleNamespace(raw=lambda: None), node, theme.DARK)
        w2 = CloudPlaybackWindow(SimpleNamespace(raw=lambda: None), node, theme.DARK)
        close_all_cloud_playbacks()
        check("批量关闭 w1", w1._closed, True)
        check("批量关闭 w2", w2._closed, True)
    finally:
        CloudPlaybackWindow.reload = orig_reload  # type: ignore[method-assign]
    del app


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    test_service_predicate()
    test_camera_open_errors()
    test_cloud_events_parsing()
    test_cloud_events_network()
    test_fmp4_merge()
    test_camera_view_local_file()
    test_detail_dialog(app)
    test_cloud_window(app)
    print(f"\n通过 {N - len(FAILS)} 项，失败 {len(FAILS)} 项")
    for line in FAILS:
        print("  FAIL:", line)
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
