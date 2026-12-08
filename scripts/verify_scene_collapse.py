# SPDX-License-Identifier: GPL-3.0-or-later
"""验证「快捷场景」条的收起 / 展开，以及**按房间**分别持久化（2026-12-08）。

跑法：``.venv/Scripts/python.exe -X utf8 scripts/verify_scene_collapse.py``

这一组盯的是"改回去也不会有人立刻发现"的几条：

1. **默认展开**：偏好里没记录 = 看得到场景；坏数据（"yes" / 1 / 列表）也不许
   把整排场景藏起来——看不到场景比"没记住"糟得多；
2. **只存收起的**：展开就把键删掉，文件不随点过的房间数长；空家庭的桶也一并删；
3. **点击语义**：点标题行 = 收起 / 展开（整行可点，与「已隐藏设备」标题行同口径），
   点标题行**以外**（胶囊那块区域）不触发，用 release 而不是 press；
4. **收起只剩标题行**：高度 = ``TITLE_H``，胶囊只是隐藏（对象留着，展开时原地回来）；
5. **三角紧跟标题**：渲染出来量墨迹，三角不许飘到条的最右边；
6. **按房间各记一份**：客厅收起不影响「全部设备」和餐厅；换回来仍是收起；
7. **重建 / 刷新不丢**：整墙重建、``refresh_scenes()`` 换胶囊都守住收起态
   （后者踩过：换胶囊会重新 ``show()`` 每一颗，不重套就全冒出来）；
8. **换家庭互不影响**，新家庭没记录就是展开；
9. **没有场景时整条隐藏且不占高度**（收起态也照样如此）。

中文在 offscreen 平台渲染成豆腐块，这里只量状态、几何与墨迹分布，不读文字。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from mihome.core.prefs import PREFS_VERSION, Prefs  # noqa: E402
from mihome.core.store import DeviceState, RoomView  # noqa: E402
from mihome.core.tree import DeviceNode  # noqa: E402
from mihome.ui import theme  # noqa: E402
from mihome.ui.scene_bar import PILL_H, TITLE_H, SceneBar  # noqa: E402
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


def make_state(did: str, name: str, room: str, home: str = "h") -> DeviceState:
    card = SimpleNamespace(
        category="light", span=1, gangs=[], controls=[], metrics=[],
        layout="light", power_actions=None, default_style="",
        profile=SimpleNamespace(label="灯"),
        control=lambda slot: None, bound=lambda slot: None,
    )
    node = DeviceNode(
        did, name, "m", "light.x", home="示例家庭", room=room,
        home_id=home, room_id=room, online=True,
    )
    return DeviceState(node=node, spec=None, card=card, values={})


SCENES = [
    {"scene_id": "s1", "name": "示例场景一", "enable": True},
    {"scene_id": "s2", "name": "示例场景二", "enable": True},
    {"scene_id": "s3", "name": "示例场景三", "enable": True},
]


class FakeStore:
    def __init__(self, prefs: Prefs) -> None:
        self.prefs = prefs
        self.scenes = list(SCENES)
        self.views = [
            RoomView("h", "示例家庭", "living", [make_state("d1", "灯1", "living")],
                     room_label="示例-客厅"),
            RoomView("h", "示例家庭", "dining", [make_state("d2", "灯2", "dining")],
                     room_label="示例-餐厅"),
            RoomView("h2", "示例家庭2", "r1", [make_state("e1", "灯A", "r1", home="h2")],
                     room_label="示例-主卧"),
        ]
        self.devices = {s.did: s for v in self.views for s in v.devices}

    def rooms(self, home: str | None = None):
        if not home:
            return self.views
        return [v for v in self.views if v.home == home]

    def scenes_for(self, home: str):
        return list(self.scenes)


def click(widget, *, y: int | None = None) -> None:
    """真的送一个左键 release（按下的位置可指定，默认标题行中间）。"""
    yy = TITLE_H / 2 if y is None else y
    pos = QPointF(widget.width() / 2, yy)
    ev = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, pos, pos,
                     Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
    widget.mouseReleaseEvent(ev)


def ink_runs(widget: SceneBar) -> list[tuple[int, int]]:
    """按列扫标题行的墨迹区段（顺序即从左到右）。三角是独立的一小段。"""
    img = widget.grab().toImage()
    counter: dict[str, int] = {}
    for x in range(0, widget.width(), 3):
        for y in range(0, TITLE_H, 2):
            name = img.pixelColor(x, y).name()
            counter[name] = counter.get(name, 0) + 1
    bg = max(counter.items(), key=lambda kv: kv[1])[0]
    runs: list[tuple[int, int]] = []
    start = prev = None
    for x in range(widget.width()):
        inked = any(img.pixelColor(x, y).name() != bg for y in range(TITLE_H))
        if inked:
            if prev is None or x != prev + 1:
                if start is not None:
                    runs.append((start, prev))
                start = x
            prev = x
    if start is not None:
        runs.append((start, prev))
    return runs


def make_wall(prefs: Prefs) -> WallView:
    wall = WallView(FakeStore(prefs), Icons(), theme.LIGHT)
    wall.resize(900, 600)
    wall.set_home("h")
    wall.show()
    QApplication.processEvents()
    return wall


def main() -> int:
    app = QApplication(sys.argv[:1])  # noqa: F841
    tmp = Path(tempfile.mkdtemp(prefix="mihome-scene-collapse-"))

    print("\n1) 偏好：默认展开 / 只存收起 / 往返 / 坏数据")
    p = Prefs(tmp / "p.json")
    check("版本号", PREFS_VERSION, 24)
    check("默认展开（全部设备）", p.is_scene_bar_collapsed("h", "*"), False)
    check("默认展开（某个房间）", p.is_scene_bar_collapsed("h", "living"), False)
    check("收起一次返回 True", p.set_scene_bar_collapsed("h", "living", True), True)
    check("再设一次不写盘（返回 False）",
          p.set_scene_bar_collapsed("h", "living", True), False)
    check("读得回来", p.is_scene_bar_collapsed("h", "living"), True)
    check("别的房间不受影响", p.is_scene_bar_collapsed("h", "dining"), False)
    check("别的家庭不受影响", p.is_scene_bar_collapsed("h2", "living"), False)
    check("重读仍是收起", Prefs(tmp / "p.json").is_scene_bar_collapsed("h", "living"), True)
    saved = json.loads((tmp / "p.json").read_text(encoding="utf-8"))
    check("文件里只写收起的那个房间", saved["scene_collapsed"], {"h": {"living": True}})
    p.set_scene_bar_collapsed("h", "living", False)
    saved = json.loads((tmp / "p.json").read_text(encoding="utf-8"))
    check("展开 = 键被删掉，空桶也不留", saved["scene_collapsed"], {})
    p.set_scene_bar_collapsed("h", "*", True)
    p.set_scene_bar_collapsed("", "living", True)
    saved = json.loads((tmp / "p.json").read_text(encoding="utf-8"))
    check("「全部设备」与空家庭各记一份", saved["scene_collapsed"],
          {"h": {"*": True}, "": {"living": True}})
    for bad in ("yes", 1, [], {}, {"h": {"living": "yes"}}, {"h": ["living"]}):
        (tmp / "bad.json").write_text(json.dumps({"scene_collapsed": bad}), encoding="utf-8")
        check(f"坏值 {bad!r} 当展开",
              Prefs(tmp / "bad.json").is_scene_bar_collapsed("h", "living"), False)

    print("\n2) 点标题行 = 收起 / 展开（整行可点，胶囊那块不触发）")
    p = Prefs(tmp / "wall.json")
    wall = make_wall(p)
    bar = wall.scene_bar
    check_true("场景条建出来了", bar is not None)
    open_h = bar.height()
    check("展开时高度 = 标题 + 一排胶囊", open_h, TITLE_H + PILL_H)
    check("默认展开", bar.is_collapsed(), False)
    got: list[bool] = []
    bar.collapse_changed.connect(got.append)

    click(bar, y=TITLE_H + 10)  # 胶囊那块（真实点击由胶囊自己吃掉，这里验的是命中判定）
    QApplication.processEvents()
    check("点胶囊区域不收", bar.is_collapsed(), False)
    check("也不发信号", got, [])

    click(bar)
    QApplication.processEvents()
    check("点标题行 → 收起", bar.is_collapsed(), True)
    check("只发一次信号", got, [True])
    check("收起高度 = 标题行高", bar.height(), TITLE_H)
    check_true("胶囊不显示了", not any(pl.isVisible() for pl in bar._pills))
    check("胶囊对象留着（没销毁）", len(bar._pills), len(SCENES))
    check_true("落盘到当前视图（全部设备）",
               Prefs(tmp / "wall.json").is_scene_bar_collapsed("h", "*"))

    click(bar)
    QApplication.processEvents()
    check("再点 → 展开", bar.is_collapsed(), False)
    check("信号两次", got, [True, False])
    check("高度回到展开态", bar.height(), open_h)
    check_true("胶囊都回来了", all(pl.isVisible() for pl in bar._pills))

    print("\n3) 三角紧跟标题，不飘到最右边")
    runs = ink_runs(bar)
    check_true("标题行有墨迹", len(runs) >= 2, f"（{runs}）")
    chev = runs[-1]
    check_true("三角紧跟标题", chev[0] - runs[-2][1] <= 20,
               f"（标题到 {runs[-2][1]}，三角 {chev[0]}–{chev[1]}）")
    check_true("三角远离条右边缘", bar.width() - chev[1] > 60,
               f"（条宽 {bar.width()}，三角到 {chev[1]}）")
    check_true("三角是细长一小段", chev[1] - chev[0] <= 14,
               f"（宽 {chev[1] - chev[0] + 1}px）")

    print("\n4) 按房间各记一份")
    wall.set_room_filter("h", "living")
    QApplication.processEvents()
    check("进客厅默认展开（没记录）", bar.is_collapsed(), False)
    check("高度是展开的", bar.height(), open_h)
    click(bar)
    QApplication.processEvents()
    check("客厅收起", bar.is_collapsed(), True)
    check_true("客厅落了盘",
               Prefs(tmp / "wall.json").is_scene_bar_collapsed("h", "living"))
    check("「全部设备」仍是展开（第 2 节最后点开过）",
          Prefs(tmp / "wall.json").is_scene_bar_collapsed("h", "*"), False)

    wall.set_room_filter("h", "dining")
    QApplication.processEvents()
    check("换到餐厅 → 展开（各记各的）", bar.is_collapsed(), False)
    check("高度跟着回来", bar.height(), open_h)
    wall.set_room_filter("h", "living")
    QApplication.processEvents()
    check("回到客厅 → 仍收起", bar.is_collapsed(), True)
    check("高度 = 标题行", bar.height(), TITLE_H)
    wall.set_room_filter("", "*")
    QApplication.processEvents()
    check("回「全部设备」→ 展开", bar.is_collapsed(), False)

    print("\n5) 重建 / 刷新都不丢收起态")
    wall.set_room_filter("h", "living")
    QApplication.processEvents()
    old_bar = wall.scene_bar
    wall.build()
    QApplication.processEvents()
    check_true("整墙重建换了新条", wall.scene_bar is not old_bar)
    check("重建后客厅仍收起", wall.scene_bar.is_collapsed(), True)
    check("重建后高度仍是标题行", wall.scene_bar.height(), TITLE_H)
    check_true("重建后胶囊仍然藏着",
               not any(pl.isVisible() for pl in wall.scene_bar._pills))

    wall.refresh_scenes(SCENES + [
        {"scene_id": "s4", "name": "示例场景四", "enable": True},
    ])
    QApplication.processEvents()
    check("刷新后仍是收起", wall.scene_bar.is_collapsed(), True)
    check("刷新后仍是标题行高", wall.scene_bar.height(), TITLE_H)
    check("刷新确实换了胶囊（4 颗）", len(wall.scene_bar._pills), 4)
    check_true("刷新后新胶囊也不许自己冒出来",
               not any(pl.isVisible() for pl in wall.scene_bar._pills))

    print("\n6) 换家庭互不影响，新家庭默认展开")
    wall.set_home("h2")
    QApplication.processEvents()
    check("切家庭 → 筛选归零（全部设备）", wall.room_filter(), "*")
    check("新家庭默认展开", wall.scene_bar.is_collapsed(), False)
    click(wall.scene_bar)
    QApplication.processEvents()
    check("在 h2 收起", wall.scene_bar.is_collapsed(), True)
    saved = json.loads((tmp / "wall.json").read_text(encoding="utf-8"))
    check("两个家庭各记各的", sorted(saved["scene_collapsed"]), ["h", "h2"])
    check("h 的客厅那笔还在", saved["scene_collapsed"]["h"].get("living"), True)
    wall.set_home("h")
    wall.set_room_filter("h", "dining")
    QApplication.processEvents()
    check("回 h 的餐厅 → 没记录的仍展开", wall.scene_bar.is_collapsed(), False)

    print("\n7) 没有场景时整条隐藏、不占高度（收起态也一样）")
    wall.set_room_filter("h", "living")
    QApplication.processEvents()
    check("客厅是收起的", wall.scene_bar.is_collapsed(), True)
    wall.refresh_scenes([])
    QApplication.processEvents()
    check("条隐藏", wall.scene_bar.isVisible(), False)
    check("高度 0", wall.scene_bar.height(), 0)
    wall.refresh_scenes(SCENES)
    QApplication.processEvents()
    check("场景回来 → 又可见", wall.scene_bar.isVisible(), True)
    check("收起态还在（没有悄悄展开）", wall.scene_bar.is_collapsed(), True)
    check("高度仍是标题行", wall.scene_bar.height(), TITLE_H)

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
