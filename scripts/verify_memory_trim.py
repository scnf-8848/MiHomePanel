# SPDX-License-Identifier: GPL-3.0-or-later
"""验证「收进托盘时把用不到的内存放掉」这条链。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_memory_trim.py``

2026-12-08 实测（``scripts/out/probe_mem_tray.py``，真账号 56 台设备、真平台）：

    设备加载完      ws 182.2 MB / pv 115.8 MB
    收进托盘 4 秒后  ws  17.0 MB / pv 102.0 MB   ← 背景图 + 图标真释放，其余换出
    还原第一帧      88 ms                        ← 换出去的页要缺页换回来

所以这里钉四件事：

1. ``core/memtrim.py`` 的两个读数与 ``EmptyWorkingSet``（真 Windows 调用）。
2. 三个缓存**真放掉**：整窗背景图、图标 provider、缩略图/封面（磁盘那份不能动）。
3. 主窗口的接线：收进托盘要放 + 延后换出；最小化只放不换；看得见时 / 在播时 /
   正在退出时一概不动；回到前台把定时器停掉。
4. 监控页回来时封面要按盘上那份贴回来（否则用户看到一片空封面）。

**为什么用假数据而不是真机**：这里验的是"该放的是否放了、该不该压的有没有压"，
和画面无关；真机数字只在探针里量一次，结论写进 ``docs/dev/ui.md``。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = Path(tempfile.mkdtemp(prefix="mihome-mem-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP / "data")
os.environ.pop("MIHOME_NO_TRAY", None)

from PySide6.QtGui import QColor, QImage, QPixmap, QPixmapCache  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core import memtrim  # noqa: E402
from mihome.core.api import HomeNode, RoomNode, Topology  # noqa: E402
from mihome.core.prefs import Prefs  # noqa: E402
from mihome.core.store import DeviceState, Store, build_card_empty  # noqa: E402
from mihome.core.tree import DeviceNode  # noqa: E402
from mihome.ui import chrome, theme  # noqa: E402
from mihome.ui import main_window as mw  # noqa: E402
from mihome.ui import camera_view  # noqa: E402
from mihome.ui.monitor_page import MonitorPage  # noqa: E402
from mihome.ui.thumbs import ThumbCache  # noqa: E402
from mihome.ui.widgets import IconProvider  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}", flush=True)
    if not ok:
        FAILS.append(f"{name} {detail}".rstrip())


def flush(app: QApplication, rounds: int = 3) -> None:
    for _ in range(rounds):
        app.processEvents()


def pix(w: int = 8, h: int = 8) -> QPixmap:
    img = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#3d7eff"))
    return QPixmap.fromImage(img)


# -- 1. memtrim ------------------------------------------------------------
def _memtrim_checks() -> None:
    print("\n1) memtrim：读数与换出")
    ws, pv = memtrim.working_set_mb(), memtrim.private_mb()
    check("工作集读得到", ws > 0, f"{ws:.1f} MB")
    check("私有提交读得到", pv > 0, f"{pv:.1f} MB")
    check("私有提交不小于工作集的一半（量级自洽）", pv > ws * 0.5, f"ws={ws:.1f} pv={pv:.1f}")
    # 真调一次：把本进程的冷页换出去，工作集应当明显下降
    before = memtrim.working_set_mb()
    ok = memtrim.empty_working_set()
    after = memtrim.working_set_mb()
    check("EmptyWorkingSet 成功", ok is True)
    check("换出之后工作集下降", after < before, f"{before:.1f} → {after:.1f} MB")
    check("换出不改私有提交（只是把页挪走）",
          abs(memtrim.private_mb() - pv) < 30, f"{pv:.1f} → {memtrim.private_mb():.1f} MB")


# -- 2. 三个缓存 -----------------------------------------------------------
def _cache_checks(tmp: Path) -> None:
    print("\n2) 缓存真放掉（磁盘那份不动）")

    # 背景图
    chrome._backdrop_cache.clear()  # noqa: SLF001
    chrome._backdrop_cache[(100, 100, 1.0, "x")] = pix(100, 100)  # noqa: SLF001
    n = chrome.drop_backdrop_cache()
    check("背景缓存清空并返回张数", n == 1 and not chrome._backdrop_cache, f"n={n}")
    # 清完还能再算出来（纯缓存，画面不变）
    again = chrome._backdrop_pixmap(64, 48, 1.0, theme.LIGHT.surface)  # noqa: SLF001
    check("清掉之后按同一套参数重算得出", again is not None and not again.isNull())

    # 缩略图
    cache = ThumbCache(tmp / "th")
    img = QImage(64, 36, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#19c886"))
    cache.put("1000000001", img)
    path = cache.path("1000000001")
    check("缩略图进内存也落盘", len(cache._mem) == 1 and path.exists())  # noqa: SLF001
    m = cache.clear_memory()
    check("clear_memory 只清内存", m == 1 and not cache._mem)  # noqa: SLF001
    check("盘上那张还在", path.exists())
    check("再 get 会从盘读回来", cache.get("1000000001") is not None)

    # 图标 provider
    icon_file = tmp / "model.png"
    pix(32, 32).save(str(icon_file), "PNG")

    class _Icons:
        def path_for(self, _model: str) -> Path:
            return icon_file

        def request(self, *_a) -> None:
            pass

    provider = IconProvider(_Icons())  # type: ignore[arg-type]
    check("图标能解码", provider.scaled("m1", 24) is not None)
    provider.scaled("m1", 40)
    check("provider 里有原图与缩放结果",
          len(provider._pix) == 1 and len(provider._scaled) == 2)  # noqa: SLF001
    k = provider.release()
    check("release 清掉两份缓存", k == 1 and not provider._pix and not provider._scaled)  # noqa: SLF001
    check("release 之后还能从盘读回来", provider.scaled("m1", 24) is not None)


# -- 3. 监控页封面 ---------------------------------------------------------
def _store(tmp: Path) -> Store:
    store = Store(SimpleNamespace(capabilities=SimpleNamespace(save=lambda: None),
                                  raw=lambda: SimpleNamespace(
                                      auth_data={"userId": "u", "passToken": "p"})),
                  None)  # type: ignore[arg-type]
    store.prefs = Prefs(tmp / "prefs.json")
    store.active_home = "h1"
    homes = [HomeNode("h1", "示例家庭", [RoomNode("r1", "示例-客厅")])]
    nodes = [
        DeviceNode("1000000001", "示例-摄像头", "chuangmi.camera.069a01", "camera.x",
                   home="示例家庭", room="示例-客厅", home_id="h1", room_id="r1",
                   localip="192.168.1.10"),
    ]
    store.topology = Topology(homes, nodes)
    for node in nodes:
        store.devices[node.did] = DeviceState(
            node=node,
            spec=SimpleNamespace(properties=[]),
            card=build_card_empty(node),
            values={},
            keys={},
        )
    return store


def _monitor_checks(app: QApplication, tmp: Path) -> None:
    print("\n3) 监控页：封面放得掉，回来贴得上")
    store = _store(tmp)
    thumbs = ThumbCache(tmp / "thumbs")
    img = QImage(64, 36, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#19c886"))
    thumbs.put("1000000001", img)  # 盘上先有一张

    page = MonitorPage(store, theme.LIGHT, thumbs=thumbs)
    page._start = lambda cell: None  # type: ignore[method-assign]
    page.resize(920, 560)
    page.show()
    flush(app)
    cell = page._cells[0]
    cell.set_device(store.devices["1000000001"])
    cell.set_poster(thumbs.get("1000000001"))
    check("格子里先有封面", cell.poster is not None)

    n = page.release_posters()
    check("release_posters 放掉内存里的缩略图", n == 1 and not thumbs._mem)  # noqa: SLF001
    check("格子封面也被放掉（引用不一起放等于没放）", cell.poster is None)
    check("立了「回来要贴」的标记", page._posters_released is True)  # noqa: SLF001
    check("盘上那张还在", thumbs.path("1000000001").exists())

    page.hide()
    page.show()
    flush(app)
    check("重新显示时按盘上那份贴回来", cell.poster is not None)
    check("贴完把标记放下", page._posters_released is False)  # noqa: SLF001
    page.close()


# -- 4. 主窗口接线 ---------------------------------------------------------
def _window_checks(app: QApplication) -> None:
    print("\n4) 主窗口：收进托盘放缓存并延后换出")
    win = mw.MainWindow(theme.LIGHT, tray_available=True)
    try:
        # 灌一堆假缓存进去，看 release 能不能全收走
        def fill() -> None:
            chrome._backdrop_cache[(7, 7, 1.0, "y")] = pix(7, 7)  # noqa: SLF001
            win.icon_provider._pix["m"] = pix()  # noqa: SLF001
            win.icon_provider._scaled[("m", 8)] = pix()  # noqa: SLF001
            win.monitor_page._thumbs._mem["1000000001"] = pix()  # noqa: SLF001
            win.monitor_page._cells[0]._poster = pix()  # noqa: SLF001
            QPixmapCache.insert("mem-test", pix())

        fill()
        win.release_background_memory("测试")
        check("背景缓存被清", not chrome._backdrop_cache)  # noqa: SLF001
        check("图标缓存被清", not win.icon_provider._pix)  # noqa: SLF001
        check("缩略图内存表被清", not win.monitor_page._thumbs._mem)  # noqa: SLF001
        check("格子封面被清", win.monitor_page._cells[0].poster is None)
        check("QPixmapCache 被清", QPixmapCache.find("mem-test") is None)
        check("延后换出的定时器已武装", win._trim_delay.isActive() is True)  # noqa: SLF001
        check("后台复查的定时器也开着", win._trim_loop.isActive() is True)  # noqa: SLF001

        # 最小化：只放缓存，不换出
        win._trim_delay.stop()  # noqa: SLF001
        win._trim_loop.stop()  # noqa: SLF001
        fill()
        win.release_background_memory("测试", page_out=False)
        check("page_out=False 时只放缓存", not chrome._backdrop_cache)  # noqa: SLF001
        check("page_out=False 时不武装换出", win._trim_delay.isActive() is False)  # noqa: SLF001

        # 看得见的时候不许换出
        calls: list[int] = []
        real_empty = memtrim.empty_working_set
        memtrim.empty_working_set = lambda: (calls.append(1), True)[1]  # type: ignore[assignment]
        real_floor = mw.BACKGROUND_TRIM_FLOOR_MB
        mw.BACKGROUND_TRIM_FLOOR_MB = 0.0  # 让门槛不挡路，单测"看得见"这一条
        try:
            win.show()
            flush(app)
            check("显示后两个定时器都停了",
                  win._trim_delay.isActive() is False and win._trim_loop.isActive() is False)
            win._page_out_if_needed()  # noqa: SLF001
            check("窗口可见时不换出", calls == [], str(calls))

            win.hide()
            flush(app)
            win._page_out_if_needed()  # noqa: SLF001
            check("窗口隐藏后换出一次", len(calls) == 1, str(calls))

            # 在播画面时不换出（挂件上没有，但别把这条路堵死）
            calls.clear()
            fake = SimpleNamespace(count=lambda *_a: 1)
            real_pb = camera_view.playbacks
            camera_view.playbacks = lambda: fake  # type: ignore[assignment]
            try:
                win._page_out_if_needed()  # noqa: SLF001
            finally:
                camera_view.playbacks = real_pb  # type: ignore[assignment]
            check("有画面在播时不换出", calls == [], str(calls))

            # 门槛：工作集低于它就不压
            calls.clear()
            mw.BACKGROUND_TRIM_FLOOR_MB = 1e9
            win._page_out_if_needed()  # noqa: SLF001
            check("工作集没超门槛就不压", calls == [], str(calls))
        finally:
            memtrim.empty_working_set = real_empty  # type: ignore[assignment]
            mw.BACKGROUND_TRIM_FLOOR_MB = real_floor

        # hide() 走的是 hideEvent → 自动放缓存；退出流程里不碰
        seen: list[str] = []
        real_release = win.release_background_memory

        def spy(reason: str, **kw) -> None:
            seen.append(reason)
            real_release(reason, **kw)

        win.release_background_memory = spy  # type: ignore[method-assign]
        try:
            win.show()
            flush(app)
            win.hide()
            flush(app)
            check("hide() 会触发释放", seen == ["窗口隐藏"], str(seen))
            # 已经隐藏的窗口再 hide() 不会再来一次 hideEvent，必须先显示出来
            # （不然这条用例永远通过——第一版就是这样，反向验证时没抓到）
            seen.clear()
            win.show()
            flush(app)
            win._quitting = True  # noqa: SLF001
            win.hide()
            flush(app)
            check("退出流程里不再释放", seen == [], str(seen))
            win._quitting = False  # noqa: SLF001
            # 退出流程里也不许武装换出
            win._trim_delay.stop()  # noqa: SLF001
            win._trim_loop.stop()  # noqa: SLF001
            win._quitting = True  # noqa: SLF001
            win.release_background_memory("退出")
            check("退出时调用直接返回（不武装定时器）",
                  win._trim_delay.isActive() is False and win._trim_loop.isActive() is False)
        finally:
            win.release_background_memory = real_release  # type: ignore[method-assign]
            win._quitting = False  # noqa: SLF001
    finally:
        win.close()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    tmp = Path(tempfile.mkdtemp(prefix="mihome-mem-case-"))
    _memtrim_checks()
    _cache_checks(tmp)
    _monitor_checks(app, tmp)
    _window_checks(app)
    print(f"\n{'全部通过' if not FAILS else f'{len(FAILS)} 项失败'}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
