"""生成指向固定路径的 Windows 快捷方式（.lnk），并关掉目标跟踪。

背景：Windows 的 .lnk 除了存目标路径，还会记录目标的文件 ID（卷序列号 + 文件索引）
等跟踪信息。目标文件被 mv 到别处后，资源管理器 / Shell 的链接跟踪会在原路径找不到
文件时按文件 ID 搜到移动后的那份，并把 .lnk 自动改写过去——`dist` 被挪到
`build/dist-prev-*` 后，桌面快捷方式就会跟着跑到旧包上。

这里手写最小 .lnk 二进制（不依赖 COM / pywin32），要点：
- 只写 LinkInfo（卷序列号 + 本地路径）与工作目录，**不写 LinkTargetIDList**
  （没有文件 ID 可跟踪）；
- LinkFlags 置 `ForceNoLinkTrack`（0x8000）与 `DisableLinkPathTracking`（0x20000），
  让 Shell 不要自动改写快捷方式。

用法：
    python scripts/make_shortcut.py                 # 刷新默认桌面快捷方式
    python scripts/make_shortcut.py --print         # 只打印目标，不写
    python scripts/make_shortcut.py --lnk <路径> --target <exe>
"""
from __future__ import annotations

import argparse
import ctypes
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TARGET = ROOT / "dist" / "MiHomePanel" / "MiHomePanel.exe"
DEFAULT_LNK_NAME = "MiHomePanel.exe - 快捷方式.lnk"

# SHELL_LINK_HEADER.LinkFlags
_HAS_LINK_TARGET_ID_LIST = 0x00000001
_HAS_LINK_INFO = 0x00000002
_HAS_WORKING_DIR = 0x00000010
_IS_UNICODE = 0x00000080
_FORCE_NO_LINK_TRACK = 0x00008000
_DISABLE_LINK_PATH_TRACKING = 0x00020000
_LINK_FLAGS = (
    _HAS_LINK_TARGET_ID_LIST | _HAS_LINK_INFO | _HAS_WORKING_DIR | _IS_UNICODE
    | _FORCE_NO_LINK_TRACK | _DISABLE_LINK_PATH_TRACKING
)

# {00021401-0000-0000-C000-000000000046}
_LINK_CLSID = bytes.fromhex("0114020000000000C000000000000046")


def desktop_dir() -> Path:
    """当前用户的桌面目录（尊重 OneDrive 等重定向）。"""
    buf = ctypes.create_unicode_buffer(260)
    # CSIDL_DESKTOPDIRECTORY = 0x10
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0:
        p = Path(buf.value)
        if p.is_dir():
            return p
    return Path.home() / "Desktop"


def _volume_serial(root: str) -> int:
    serial = ctypes.c_uint32(0)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial), None, None, None, 0
    )
    return serial.value if ok else 0


def _pidl_for_path(path: str) -> bytes:
    """用 SHParseDisplayName 取目标的 PIDL（LinkTargetIDList 的内容）。"""
    pidl = ctypes.c_void_p()
    attrs = ctypes.c_uint32(0)
    hr = ctypes.windll.shell32.SHParseDisplayName(
        ctypes.c_wchar_p(path), None, ctypes.byref(pidl), 0, ctypes.byref(attrs)
    )
    if hr != 0 or not pidl.value:
        return b""
    out = bytearray()
    addr = pidl.value
    while True:
        cb = ctypes.c_uint16.from_address(addr).value
        out += ctypes.string_at(addr, 2)
        if cb == 0:
            break
        out += ctypes.string_at(addr + 2, cb - 2)
        addr += cb
    ctypes.windll.ole32.CoTaskMemFree(pidl)
    return bytes(out)


def _ansi(s: str) -> bytes:
    try:
        return s.encode("mbcs")
    except UnicodeEncodeError:
        return s.encode("gbk", "replace")


def build_lnk_bytes(target: Path, working_dir: Path | None = None) -> bytes:
    target = Path(target)
    working_dir = Path(working_dir) if working_dir is not None else target.parent
    target_s = str(target)
    wd_s = str(working_dir)

    header = struct.pack(
        "<I", 0x4C
    ) + _LINK_CLSID + struct.pack(
        "<II", _LINK_FLAGS, 0x20  # FILE_ATTRIBUTE_ARCHIVE
    ) + b"\x00" * 24 + struct.pack(
        "<IIIHHII", 0, 0, 1, 0, 0, 0, 0  # FileSize, IconIndex, ShowCommand=SW_SHOWNORMAL
    )

    # LinkTargetIDList（必须带：Shell 解析目标主要靠它）
    pidl = _pidl_for_path(target_s)
    id_list = struct.pack("<H", len(pidl)) + pidl

    # LinkInfo: VolumeIDAndLocalBasePath
    drive_root = target.drive + "\\" if target.drive else "C:\\"
    serial = _volume_serial(drive_root)
    volume_id = struct.pack("<IIII", 0x14, 3, serial, 0x10) + b"\x00\x00\x00\x00"
    local_base = _ansi(target_s) + b"\x00"
    suffix = b"\x00"
    header_size = 0x1C
    volume_off = header_size
    local_off = volume_off + len(volume_id)
    suffix_off = local_off + len(local_base)
    link_info_size = suffix_off + len(suffix)
    link_info = struct.pack(
        "<IIIIIII", link_info_size, header_size, 1, volume_off, local_off, 0, suffix_off
    ) + volume_id + local_base + suffix

    # StringData: WORKING_DIR（IsUnicode → UTF-16LE，CountCharacters 不含终止符）
    wd_data = wd_s.encode("utf-16le")
    string_data = struct.pack("<H", len(wd_s)) + wd_data

    return header + id_list + link_info + string_data + struct.pack("<I", 0)


def write_shortcut(lnk_path: Path, target: Path, working_dir: Path | None = None) -> Path:
    lnk_path = Path(lnk_path)
    target = Path(target)
    if not target.exists():
        raise FileNotFoundError(f"快捷方式目标不存在：{target}")
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    lnk_path.write_bytes(build_lnk_bytes(target, working_dir))
    return lnk_path


def ensure_desktop_shortcut(
    target: Path | None = None,
    name: str = DEFAULT_LNK_NAME,
    desktop: Path | None = None,
) -> Path:
    """把桌面快捷方式刷新为指向固定目标（幂等，每次打包后可调）。"""
    target = Path(target) if target is not None else DEFAULT_TARGET
    desktop = Path(desktop) if desktop is not None else desktop_dir()
    return write_shortcut(desktop / name, target)


def read_lnk_strings(lnk_path: Path) -> list[str]:
    """粗解析 .lnk 里的可读路径串，用于自检（不依赖 Shell）。"""
    import re

    b = Path(lnk_path).read_bytes()
    out: list[str] = []
    for m in re.findall(rb"[ -~]{6,}", b):
        s = m.decode("ascii", "ignore")
        if "\\" in s or ":" in s:
            out.append(s)
    for m in re.findall(rb"(?:[ -~]\x00){6,}", b):
        s = m.decode("utf-16le", "ignore")
        if "\\" in s or ":" in s:
            out.append(s)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="刷新指向固定 dist 路径的桌面快捷方式")
    ap.add_argument("--target", default="", help=f"exe 路径（默认 {DEFAULT_TARGET}）")
    ap.add_argument("--lnk", default="", help="快捷方式路径（默认桌面上的固定名字）")
    ap.add_argument("--print", action="store_true", help="只打印将写入的目标，不写文件")
    args = ap.parse_args()

    target = Path(args.target) if args.target else DEFAULT_TARGET
    lnk = Path(args.lnk) if args.lnk else desktop_dir() / DEFAULT_LNK_NAME
    if args.print:
        print(f"lnk   : {lnk}")
        print(f"target: {target}")
        print(f"exists: {target.exists()}")
        return 0
    try:
        p = write_shortcut(lnk, target)
    except FileNotFoundError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(f"[OK] {p} -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
