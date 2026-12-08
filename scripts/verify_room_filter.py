# SPDX-License-Identifier: GPL-3.0-or-later
"""验证侧栏点房间 = 卡片墙**只显示那一间**（2026-12-08 起的交互）。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_room_filter.py``

这一组盯的是"改回滚动 / 重建就悄悄退化"的几条：

1. **筛选靠收起分区，不重建**：切房间不能停掉正在播的摄像头，也不能把卡片
   对象换掉（这里按对象 id 断言，重建会全变）；
2. **只留一间**：其余分区不可见，且不占高度（``_root`` 的 sizeHint 变矮）；
3. **"全部设备"放全部**；回到全屋时滚动位置归零；
4. **筛选活过重建**：隐藏设备 / 改排序 / 切主题都会重建整面墙，重建后筛选
   必须还在（否则用户停在客厅，一隐藏设备就冒出十几个房间）；
5. **切家庭清筛选**：旧家庭的房间 id 在新家庭毫无意义，不清就是一面空墙；
6. **房间没了退全部**：留一屏空白不如把全部放出来；
7. **未分组 / 已隐藏那两组也能筛**（侧栏本来就把它们列成行）；
8. **侧栏重建不重置高亮**：否则侧栏说"全部设备"、墙上只剩客厅，两边矛盾；
   只有那一行真的消失（切家庭 / 房间被删）才回"全部设备"；
9. **启动落点**：恢复开关关掉时停在"全部设备"，不再默认落到第一个房间。

中文在 offscreen 平台渲染成豆腐块，这里只量状态与几何，不读文字。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# MainWindow 一 import 就会碰 Prefs，别落到真实用户目录
_TMP = Path(tempfile.mkdtemp(prefix="mihome-room-filter-"))
os.environ["MIHOME_DATA_DIR"] = str(_TMP / "data")

from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core.prefs import HIDDEN_ROOM, HIDDEN_ROOM_ID, Prefs  # noqa: E402
from mihome.core.store import DeviceState, RoomView  # noqa: E402
from mihome.core.tree import (  # noqa: E402
    UNASSIGNED_ROOM_ID,
    UNASSIGNED_ROOM_LABEL,
    DeviceNode,
)
from mihome.ui import theme  # noqa: E402
from mihome.ui.main_window import MainWindow  # noqa: E402
from mihome.ui.side_nav import SideNav  # noqa: E402
from mihome.ui.wall import WallView  # noqa: E402

FAILS: list[str] = []


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {got!r}")
    if not ok:
        FAILS.append(f"{name} → 期望 {want!r}，实际 {got!r}")


def check_true(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
    if not ok:
        FAILS.append(f"{name}{('  ' + detail) if detail else ''}")


class Icons:
    def ensure(self, model: str) -> None:
        pass

    def scaled(self, model: str, size: int):
        return None


def make_state(did: str, name: str, room: str, home: str = "h",
               room_id: str | None = None) -> DeviceState:
    card = SimpleNamespace(
        category="light", span=1, gangs=[], controls=[], metrics=[],
        layout="light", power_actions=None, default_style="",
        profile=SimpleNamespace(label="灯"),
        control=lambda slot: None, bound=lambda slot: None,
    )
    node = DeviceNode(
        did, name, "m", "light.x", home="示例家庭", room=room,
        home_id=home, room_id=room_id or room or UNASSIGNED_ROOM_ID, online=True,
    )
    return DeviceState(node=node, spec=None, card=card, values={})


class FakeStore:
    """WallView / SideNav 用到的那几个接口。"""

    def __init__(self, prefs: Prefs, views: list[RoomView]) -> None:
        self.prefs = prefs
        self.scenes: list = []
        self.views = views
        self.devices = {s.did: s for v in views for s in v.devices}

    def rooms(self, home: str | None = None):
        if not home:
            return self.views
        return [v for v in self.views if v.home == home]

    def room_entries(self, home: str):
        return [(v.room, v.room_label) for v in self.rooms(home)]

    def scenes_for(self, home: str):
        return []


def make_views() -> list[RoomView]:
    """两个家庭各有房间 + 未分组 + 已隐藏那组（线上就是四类 ``kind`` 齐活）。"""
    views = [
        RoomView("h", "示例家庭", "living", [make_state("d1", "灯1", "living")],
                 room_label="示例-客厅"),
        RoomView("h", "示例家庭", "dining", [make_state("d2", "灯2", "dining")],
                 room_label="示例-餐厅"),
        RoomView("h", "示例家庭", "bed", [make_state("d3", "灯3", "bed")],
                 room_label="示例-次卧"),
        RoomView("h", "示例家庭", UNASSIGNED_ROOM_ID,
                 [make_state("d4", "灯4", "", room_id=UNASSIGNED_ROOM_ID)],
                 "lost", UNASSIGNED_ROOM_LABEL),
        RoomView("h", "示例家庭", HIDDEN_ROOM_ID,
                 [make_state("d5", "灯5", "living")], "hidden", HIDDEN_ROOM),
        RoomView("h2", "示例家庭2", "r1", [make_state("e1", "灯A", "r1", home="h2")],
                 room_label="示例-主卧"),
    ]
    views[-1].home = "h2"
    return views


def make_wall(prefs: Prefs, name: str = "wall.json") -> tuple[WallView, FakeStore]:
    store = FakeStore(prefs, make_views())
    wall = WallView(store, Icons(), theme.LIGHT)
    wall.resize(900, 600)
    wall.set_home("h")
    wall.show()
    QApplication.processEvents()
    return wall, store


def visible_rooms(wall: WallView) -> list[str]:
    return [s.view.room for s in wall._sections if s.isVisible()]


def main() -> int:
    app = QApplication(sys.argv[:1])  # noqa: F841
    tmp = Path(tempfile.mkdtemp(prefix="mihome-room-filter-prefs-"))

    print("\n1) 收成一间：其它分区不可见、不占高度、卡片对象不换")
    prefs = Prefs(tmp / "wall.json")
    wall, store = make_wall(prefs)
    check("默认是全部设备", wall.room_filter(), "*")
    check("四个分区都在（客厅/餐厅/次卧/未分组/已隐藏 → 5）",
          len(wall._sections), 5)
    check("默认全部可见", len(visible_rooms(wall)), 5)
    full_h = wall._root.sizeHint().height()
    full_cards = {s.view.room: [id(c) for c in s.cards.values()] for s in wall._sections}

    wall.set_room_filter("h", "living")
    QApplication.processEvents()
    check("筛选记下来了", wall.room_filter(), "living")
    check("只留客厅", visible_rooms(wall), ["living"])
    check_true("别的分区确实不可见", not wall._sections[1].isVisible())
    narrowed_h = wall._root.sizeHint().height()
    check_true("收起的分区不占高度", narrowed_h < full_h,
               f"（全部 {full_h} → 客厅 {narrowed_h}）")
    after_cards = {s.view.room: [id(c) for c in s.cards.values()] for s in wall._sections}
    check("卡片对象没被重建", after_cards, full_cards)
    check("回到顶部", wall.verticalScrollBar().value(), 0)

    print("\n2) 全部设备：全放出来")
    wall.set_room_filter("", "*")
    QApplication.processEvents()
    check("筛选回到全部", wall.room_filter(), "*")
    check("全部分区可见", len(visible_rooms(wall)), 5)
    check("高度回到全部", wall._root.sizeHint().height(), full_h)

    print("\n3) 未分组 / 已隐藏那两组也能筛（侧栏本来就列成行）")
    wall.set_room_filter("h", UNASSIGNED_ROOM_ID)
    QApplication.processEvents()
    check("只看未分组", visible_rooms(wall), [UNASSIGNED_ROOM_ID])
    wall.set_room_filter("h", HIDDEN_ROOM_ID)
    QApplication.processEvents()
    check("只看已隐藏设备", visible_rooms(wall), [HIDDEN_ROOM_ID])

    print("\n4) 筛选活过整墙重建（隐藏设备 / 改排序 / 切主题都走 build）")
    wall.set_room_filter("h", "dining")
    ids_before = [id(s) for s in wall._sections]
    wall.build()
    QApplication.processEvents()
    check("重建后仍在餐厅", wall.room_filter(), "dining")
    check("重建后只留餐厅", visible_rooms(wall), ["dining"])
    check_true("确实重建了（分区是新对象）", [id(s) for s in wall._sections] != ids_before)
    wall.rebuild_palette(theme.DARK)
    QApplication.processEvents()
    check("切主题重建后仍在餐厅", visible_rooms(wall), ["dining"])

    print("\n5) 目标房间不在了 → 退回全部（别留一屏空白）")
    wall.set_room_filter("h", "no-such-room")
    QApplication.processEvents()
    check("筛选自动回全部", wall.room_filter(), "*")
    check("全部放出来", len(visible_rooms(wall)), 5)

    print("\n6) 切家庭清筛选（旧房间 id 在新家毫无意义）")
    wall.set_room_filter("h", "living")
    check("先在客厅", visible_rooms(wall), ["living"])
    wall.set_home("h2")
    QApplication.processEvents()
    check("切家庭后筛选归零", wall.room_filter(), "*")
    check("新家庭的分区全可见", visible_rooms(wall), ["r1"])
    wall.set_home("h")
    QApplication.processEvents()

    print("\n7) 别的家庭的房间不动当前筛选")
    wall.set_room_filter("h", "bed")
    wall.set_room_filter("h2", "r1")
    check("跨家庭请求被忽略", wall.room_filter(), "bed")

    print("\n8) 侧栏重建不重置房间高亮，切家庭才回「全部设备」")
    nav = SideNav(theme.LIGHT)
    nav.build(store, "h")
    nav.set_active("h", "living")
    nav.build(store, "h")
    check("重建后高亮还在", nav._active, ("h", "living"))
    nav.build(store, "h2")
    check("切家庭回全部设备", nav._active, ("", "*"))
    nav.build(store, "h")
    nav.set_active("h", "dining")
    check("重建仍然保住", (nav.set_active("h", "dining"), nav.build(store, "h"),
                          nav._active)[-1], ("h", "dining"))

    print("\n9) 启动落点：不再默认落到第一个房间")
    class Stub:
        pass

    stub = Stub()
    stub.prefs = Prefs(tmp / "start.json")
    stub.store = store
    p = stub.prefs
    check("恢复开关关掉 → 全部设备", MainWindow._start_room(stub, "h"), None)
    check_true("恢复开关默认是关的", not p.restore_last_page)
    p.set_restore_last_page(True)
    check("开关开着但没记录 → 全部设备", MainWindow._start_room(stub, "h"), None)
    p.set_last_room("h", "dining")
    check("记录在自己家 → 落回餐厅", MainWindow._start_room(stub, "h"), "dining")
    p.set_last_room("h", "*")
    check("记录是全部设备 → 全部", MainWindow._start_room(stub, "h"), None)
    p.set_last_room("h", "no-such-room")
    check("记录的房间已没了 → 全部（不再退第一个房间）",
          MainWindow._start_room(stub, "h"), None)
    p.set_last_room("h", HIDDEN_ROOM_ID)
    check("记录在已隐藏那组 → 照样能落", MainWindow._start_room(stub, "h"),
          HIDDEN_ROOM_ID)
    p.set_last_room("h", "dining")
    check("记录的家不是当前家 → 全部", MainWindow._start_room(stub, "h2"), None)
    p.set_last_room("h", "dining")
    p.set_restore_last_page(False)
    check("开关关掉后记录不算数", MainWindow._start_room(stub, "h"), None)
    check("记录本身没被抹掉", p.last_room, "dining")

    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
