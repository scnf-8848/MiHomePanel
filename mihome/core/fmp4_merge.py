# SPDX-License-Identifier: GPL-3.0-or-later
"""把门锁云录像的多个 fMP4 分片重封装为一个连续 fMP4（不转码）。

云端 ``m3u8`` 里每条事件被切成若干 3–4 秒的**独立完整 fMP4**（2026-12-15 实测）：
每段都是 ``ftyp + moov + (moof + mdat)×N + mfra``，``moov`` 逐字节相同，
所有分片的 ``tfdt`` 都从 0 开始。逐段换本地文件播放会在段间出现解码器重建 /
画面闪一下，所以下载解密后在这里做**纯 box 级拼接**：

* 只保留第一段的 ``ftyp + moov``，后续段只取 ``moof + mdat``；
* ``mfhd.sequence_number`` 全局递增；
* **同段音视频共用一个起点**：各分片的音、视频轨都从 0 开始计时且段内两轨时长
  略有差异（实测小几十毫秒到一百多毫秒），不能按轨道各自累加——那样声音会逐段
  漂移。改成每段按「该段最长轨」推进一个公共段起点，段内各轨保留原有相对时刻，
  ``tfdt.baseMediaDecodeTime`` = 段起点（按各自时间刻度）+ 段内偏移；
* 带 ``tfhd.base_data_offset`` 的改写成新 ``moof`` 在合并文件中的偏移
  （``trun.data_offset`` 相对它，原样不动）；
* 丢掉 ``mfra``（指向原文件绝对偏移，拼完即失效，播放器按 ``moof/tfdt`` 定位即可）。

任何一段结构不符（``moov`` 不一致、缺 ``tfdt`` / ``tfhd``、越界等）就返回
``None``，调用方退回逐段连播——不会因为一次合并失败让录像不能播。
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Sequence

#: 顶层允许丢弃的盒子（拼接后偏移失效，或本来就只是分段头）
_DROP_TOP = {b"ftyp", b"moov", b"mfra", b"styp", b"sidx"}


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    """遍历一段缓冲里的同级 box：产 ``(typ, box_start, payload_start, box_end)``。"""
    hi = len(data) if end is None else min(end, len(data))
    i = start
    while i + 8 <= hi:
        size, typ = struct.unpack(">I4s", data[i : i + 8])
        hdr = 8
        if size == 1:
            if i + 16 > hi:
                return
            size = struct.unpack(">Q", data[i + 8 : i + 16])[0]
            hdr = 16
        elif size == 0:
            size = hi - i
        if size < hdr or i + size > hi:
            return
        yield typ, i, i + hdr, i + size
        i += size


def _top_boxes(data: bytes) -> list[tuple[bytes, int, int]]:
    """顶层 box 列表：``(typ, start, end)``；覆盖不完整时返回空表。"""
    out: list[tuple[bytes, int, int]] = []
    pos = 0
    n = len(data)
    while pos + 8 <= n:
        size, typ = struct.unpack(">I4s", data[pos : pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > n:
                return []
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = n - pos
        if size < hdr or pos + size > n:
            return []
        out.append((typ, pos, pos + size))
        pos += size
    return out if pos == n and out else []


def _children(buf: bytes, box: bytes) -> list[tuple[bytes, int, int, int, int]]:
    """一个 box（含自身头）的子 box 列表。"""
    top = next(_boxes(buf, 0, len(buf)), None)
    if top is None or top[0] != box:
        return []
    return list(_boxes(buf, top[2], top[3]))


def _trex_defaults(moov: bytes) -> dict[int, int]:
    """从 ``moov/mvex/trex`` 取每条轨道的默认采样时长。"""
    defaults: dict[int, int] = {}
    for typ, _s, ps, pe in _children(moov, b"moov"):
        if typ != b"mvex":
            continue
        for ctyp, _cs, cps, cpe in _boxes(moov, ps, pe):
            if ctyp == b"trex" and cpe - cps >= 16:
                tid = struct.unpack(">I", moov[cps + 4 : cps + 8])[0]
                defaults[tid] = struct.unpack(">I", moov[cps + 12 : cps + 16])[0]
    return defaults


def _track_timescales(moov: bytes) -> dict[int, int] | None:
    """从 ``moov/trak`` 取轨道号 → 时间刻度（mdhd）。"""
    out: dict[int, int] = {}
    try:
        for typ, _s, ps, pe in _children(moov, b"moov"):
            if typ != b"trak":
                continue
            tid = ts = 0
            for ctyp, _cs, cps, cpe in _boxes(moov, ps, pe):
                if ctyp == b"tkhd" and cpe - cps >= 8:
                    ver = moov[cps]
                    tid = struct.unpack(">I", moov[cps + (20 if ver == 1 else 12) : cps + (24 if ver == 1 else 16)])[0]
                elif ctyp == b"mdia":
                    for mtyp, _ms, mps, mpe in _boxes(moov, cps, cpe):
                        if mtyp == b"mdhd" and mpe - mps >= 4:
                            ver = moov[mps]
                            ts = struct.unpack(">I", moov[mps + (20 if ver == 1 else 12) : mps + (24 if ver == 1 else 16)])[0]
            if tid and ts:
                out[tid] = ts
    except (IndexError, struct.error):
        return None
    return out


def _moov_signature(moov: bytes) -> tuple | None:
    """轨道骨架签名：轨道号 / 画面尺寸 / 时间刻度 / 处理器 / 编码格式。

    同一条事件各分片的 ``moov`` 偶有编码参数（hvcC 里的 SPS 若干位）不完全一致，
    不能要求逐字节相同；但轨道结构必须一致才能共用一个 ``moov``。
    """
    sig: list[tuple] = []
    try:
        for typ, _s, ps, pe in _children(moov, b"moov"):
            if typ != b"trak":
                continue
            tid = width = height = timescale = 0
            handler = b""
            codec = b""
            for ctyp, _cs, cps, cpe in _boxes(moov, ps, pe):
                if ctyp == b"tkhd" and cpe - cps >= 8:
                    ver = moov[cps]
                    tid = struct.unpack(">I", moov[cps + (20 if ver == 1 else 12) : cps + (24 if ver == 1 else 16)])[0]
                    width = struct.unpack(">I", moov[cpe - 8 : cpe - 4])[0]
                    height = struct.unpack(">I", moov[cpe - 4 : cpe])[0]
                elif ctyp == b"mdia":
                    for mtyp, _ms, mps, mpe in _boxes(moov, cps, cpe):
                        if mtyp == b"mdhd" and mpe - mps >= 4:
                            ver = moov[mps]
                            timescale = struct.unpack(">I", moov[mps + (20 if ver == 1 else 12) : mps + (24 if ver == 1 else 16)])[0]
                        elif mtyp == b"hdlr" and mpe - mps >= 12:
                            handler = moov[mps + 8 : mps + 12]
                        elif mtyp == b"minf":
                            for ntyp, _ns, nps, npe in _boxes(moov, mps, mpe):
                                if ntyp != b"stbl":
                                    continue
                                for styp, _ss, sps, spe in _boxes(moov, nps, npe):
                                    if styp == b"stsd" and spe - sps >= 16:
                                        codec = moov[sps + 12 : sps + 16]
            sig.append((tid, width, height, timescale, handler, codec))
    except (IndexError, struct.error):
        return None
    return tuple(sig) if sig else None


def _trun_duration(moof: bytes, ps: int, pe: int, default_duration: int) -> int | None:
    """一个 ``trun`` 的总时长（采样时长按条给则累加，否则用 tfhd/trex 默认值）。"""
    if pe - ps < 8:
        return None
    flags = struct.unpack(">I", moof[ps : ps + 4])[0] & 0xFFFFFF
    count = struct.unpack(">I", moof[ps + 4 : ps + 8])[0]
    pos = ps + 8
    if flags & 0x1:  # data_offset
        pos += 4
    if flags & 0x4:  # first_sample_flags
        pos += 4
    per = 0
    if flags & 0x100:
        per += 4
    if flags & 0x200:
        per += 4
    if flags & 0x400:
        per += 4
    if flags & 0x800:
        per += 4
    if flags & 0x100:
        if per <= 0 or pos + count * per > pe:
            return None
        total = 0
        for idx in range(count):
            total += struct.unpack(">I", moof[pos + idx * per : pos + idx * per + 4])[0]
        return total
    if pos + count * per > pe:
        return None
    return count * default_duration


def _patch_moof(
    moof: bytes,
    moof_offset: int,
    seq: int,
    seg_acc: dict[int, int],
    trex_dur: dict[int, int],
    seg_base: float,
    timescales: dict[int, int],
) -> bytes | None:
    """改写一个 ``moof`` 盒：序号、各轨 ``tfdt``、``tfhd.base_data_offset``。

    ``seg_acc`` 是**本段内**该轨已累计的时长；``seg_base`` 是本段公共起点（秒）。
    """
    buf = bytearray(moof)
    children = _children(moof, b"moof")
    if not children:
        return None
    saw_mfhd = False
    for typ, _s, ps, pe in children:
        if typ == b"mfhd":
            if pe - ps < 8:
                return None
            struct.pack_into(">I", buf, ps + 4, seq)
            saw_mfhd = True
        elif typ == b"traf":
            tid: int | None = None
            base_off_pos: int | None = None
            default_duration = 0
            tfdt_pos: int | None = None
            tfdt_version = 1
            truns: list[tuple[int, int]] = []
            for ctyp, _cs, cps, cpe in _boxes(moof, ps, pe):
                if ctyp == b"tfhd":
                    if cpe - cps < 8:
                        return None
                    flags = struct.unpack(">I", moof[cps : cps + 4])[0] & 0xFFFFFF
                    tid = struct.unpack(">I", moof[cps + 4 : cps + 8])[0]
                    pos = cps + 8
                    if flags & 0x1:
                        if pos + 8 > cpe:
                            return None
                        base_off_pos = pos
                        pos += 8
                    if flags & 0x2:
                        pos += 4
                    if flags & 0x8:
                        if pos + 4 > cpe:
                            return None
                        default_duration = struct.unpack(">I", moof[pos : pos + 4])[0]
                        pos += 4
                    else:
                        default_duration = trex_dur.get(tid, 0)
                elif ctyp == b"tfdt":
                    if cpe - cps < 8:
                        return None
                    tfdt_version = moof[cps]
                    if tfdt_pos is not None:
                        return None
                    tfdt_pos = cps + 4
                elif ctyp == b"trun":
                    truns.append((cps, cpe))
            if tid is None or tfdt_pos is None:
                return None
            duration = 0
            for cps, cpe in truns:
                part = _trun_duration(moof, cps, cpe, default_duration)
                if part is None:
                    return None
                duration += part
            scale = timescales.get(tid, 0)
            if scale <= 0:
                return None
            local = seg_acc.get(tid, 0)
            current = int(round(seg_base * scale)) + local
            if tfdt_version == 0:
                if current > 0xFFFFFFFF:
                    return None
                struct.pack_into(">I", buf, tfdt_pos, current)
            else:
                struct.pack_into(">Q", buf, tfdt_pos, current)
            if base_off_pos is not None:
                struct.pack_into(">q", buf, base_off_pos, moof_offset)
            seg_acc[tid] = local + duration
    return bytes(buf) if saw_mfhd else None


def merge_fragments(files: Sequence[Path], out_path: Path) -> Path | None:
    """把同一条事件的 fMP4 分片合并成一个连续 fMP4，成功返回 ``out_path``。

    结构不兼容时返回 ``None``（不抛异常、不留下半成品），调用方按原分段依次播。
    """
    try:
        paths = [Path(p) for p in files]
        if len(paths) < 2:
            return None
        raw_list = [p.read_bytes() for p in paths]
        tops = [_top_boxes(raw) for raw in raw_list]
        if any(not top for top in tops):
            return None
        first = raw_list[0]
        first_map = {typ: (s, e) for typ, s, e in tops[0]}
        if b"ftyp" not in first_map or b"moov" not in first_map:
            return None
        ftyp_s, ftyp_e = first_map[b"ftyp"]
        moov_s, moov_e = first_map[b"moov"]
        ftyp = first[ftyp_s:ftyp_e]
        moov = first[moov_s:moov_e]
        signature = _moov_signature(moov)
        if signature is None:
            return None
        for raw, top in zip(raw_list[1:], tops[1:]):
            tmap = {typ: (s, e) for typ, s, e in top}
            if b"moov" not in tmap:
                return None
            ms, me = tmap[b"moov"]
            if _moov_signature(raw[ms:me]) != signature:
                return None
        trex_dur = _trex_defaults(moov)
        timescales = _track_timescales(moov)
        if not timescales:
            return None
        out = bytearray()
        out += ftyp
        out += moov
        seg_start = 0.0
        seq = 0
        moof_count = 0
        for raw, top in zip(raw_list, tops):
            seg_acc: dict[int, int] = {}
            for typ, s, e in top:
                if typ in _DROP_TOP:
                    continue
                if typ == b"moof":
                    seq += 1
                    moof_count += 1
                    patched = _patch_moof(
                        raw[s:e], len(out), seq, seg_acc, trex_dur, seg_start, timescales
                    )
                    if patched is None:
                        return None
                    out += patched
                elif typ == b"mdat":
                    out += raw[s:e]
                else:
                    return None
            if seg_acc:
                seconds = [ticks / timescales[tid] for tid, ticks in seg_acc.items() if timescales.get(tid)]
                if not seconds:
                    return None
                seg_start += max(seconds)
        if moof_count == 0:
            return None
        out_path = Path(out_path)
        tmp = out_path.with_name(out_path.name + ".tmp")
        try:
            tmp.write_bytes(out)
            tmp.replace(out_path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return out_path
    except Exception:  # noqa: BLE001 - 合并失败退回逐段，不打断播放
        return None


__all__ = ["merge_fragments"]
