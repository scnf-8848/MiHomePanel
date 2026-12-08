# SPDX-License-Identifier: GPL-3.0-or-later
"""把后台用不到的内存还回去（Windows 专属，其它平台一律 no-op）。

## 为什么不是"把页面删掉"

2026-12-08 实测（``scripts/out/probe_mem_tray.py``，真账号 56 台设备）：把监控页 /
耗材页 / 自动化页三页整页 ``deleteLater`` 之后，工作集**一 MB 都没掉**——三页加起来
不到 1 MB。真正的开销在 Qt 与 Python 的共享库、字体引擎、以及几张整窗大小的位图。

所以只做两层：

1. **真释放**（私有提交跟着掉）：抖动背景图缓存、缩略图 / 格子封面的 ``QPixmap``、
   图标 provider 的缩放结果、``QPixmapCache``。实测一张 2380×1575 的背景图就是
   14.3 MB，清掉它 ws 与 pv 同步 -14.3 MB。
2. **换出去**（只掉工作集）：``EmptyWorkingSet`` 把已提交但暂时不用的页换到后备
   队列。实测 158.6 → 1.0 MB，之后后台 30 秒回涨到 21 MB（轮询重绘摸回来一部分）。
   **私有提交不变**——这不是"内存泄漏修好了"，只是把物理内存让给别人；重新打开
   窗口要再缺页换回来，所以只在窗口真的看不见时做，且延后几秒等隐藏那阵子收完尾。

不做的：

* ``malloc_trim``：Windows 没有这东西。
* 删页面 / 重建界面：实测省不到 1 MB，却要把三页的选中态、滚动位置、拖动状态全
  重建一遍。
* 给进程降优先级：那会让轮询和自动化动作变慢。用户要的是"后台别占那么多"，
  不是"后台变卡"。

## 一个必须记住的坑

``psapi.GetProcessMemoryInfo`` **不声明 argtypes** 时，64 位下结构体指针会被截成
int，函数返回 0 而**不抛异常**，量出来全是 0（探针第一版就这样，白量了一轮）。
下面统一走 ``K32GetProcessMemoryInfo`` 并显式声明类型。
"""

from __future__ import annotations

import ctypes
import sys

#: 只有 Windows 有这两件事；其它平台保持 no-op，别让调用方到处 if
WINDOWS = sys.platform == "win32"


class _PMC2(ctypes.Structure):
    """``PROCESS_MEMORY_COUNTERS_EX``（只用得到后两个字段，但布局必须完整）。"""

    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


_k32 = ctypes.windll.kernel32 if WINDOWS else None
_psapi = ctypes.windll.psapi if WINDOWS else None
if WINDOWS:
    _k32.K32GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_PMC2),
        ctypes.c_ulong,
    ]
    _k32.K32GetProcessMemoryInfo.restype = ctypes.c_int
    _psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
    _psapi.EmptyWorkingSet.restype = ctypes.c_int


def _counters() -> _PMC2 | None:
    if not WINDOWS:
        return None
    pmc = _PMC2()
    pmc.cb = ctypes.sizeof(pmc)
    ok = _k32.K32GetProcessMemoryInfo(
        _k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
    )
    return pmc if ok else None


def working_set_mb() -> float:
    """工作集（任务管理器「内存」那一列）。取不到返回 ``-1.0``。"""
    pmc = _counters()
    return pmc.WorkingSetSize / 2**20 if pmc is not None else -1.0


def private_mb() -> float:
    """私有提交（≈任务管理器「提交大小」）。取不到返回 ``-1.0``。"""
    pmc = _counters()
    return pmc.PrivateUsage / 2**20 if pmc is not None else -1.0


def empty_working_set() -> bool:
    """把已提交但暂时不用的页换到后备队列。成功返回 True。

    **只掉工作集，不动私有提交**：物理内存让出去了，重新用到时靠缺页换回来
    （一次几毫秒到几十毫秒，取决于被换出去多少）。所以调用方要保证窗口看不见，
    并且别在取流 / 动画进行中调。
    """
    if not WINDOWS:
        return False
    try:
        return bool(_psapi.EmptyWorkingSet(_k32.GetCurrentProcess()))
    except OSError:
        return False


__all__ = [
    "WINDOWS",
    "empty_working_set",
    "private_mb",
    "working_set_mb",
]
