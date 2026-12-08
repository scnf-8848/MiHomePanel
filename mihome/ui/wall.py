"""房间墙：首页。

结构照原版米家：**按房间分组的卡片墙**。不是"顶部一排房间标签 + 一个混合网格"
——那种做法会让人失去空间感。

房间标题只在**造物**上，右侧不挂任何批量按钮。以前挂过常驻的「全开 / 全关」，
但一个房间里的品类太杂：客厅一刀切会把摄像头、路由器、净化器一起关掉，
传感器房间更是没有"开关"这个概念。真要一键，用顶部的场景栏——场景是用户自己
定义过语义的，点错的风险由用户自己控制。

工程上有两条约束：

* 卡片对象必须复用。轮询每 3 秒回来一次，如果每次重建 QWidget，滚动位置和
  鼠标悬停都会被打断，长跑还会内存抖动。
* 房间分组只在**拓扑变化**时重建。设备状态变化走 ``update_cards(dids)``。

侧栏点某个房间 = **只显示那一间**（``set_room_filter``，2026-12-08 用户改的；
之前是"把墙滚过去"）。筛选靠收起其它分区的可见性实现，不重建——重建会停掉
正在播的摄像头、丢掉卡片上的悬停与拖动状态。

（顶栏那口搜索框 2026-11-23 撤掉了，连同这里的按名过滤一起删——找设备靠
侧栏的房间筛选就够。要找回旧实现看 11-23 之前的提交。）
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPixmap,
    QRegion,
)
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.camera import is_camera
from ..core.geek import Entry
from ..core.store import RoomView, Store
from ..core.tree import UNASSIGNED_ROOM_LABEL
from . import theme, tooltip
from .camera_card import CameraCard
from .camera_view import CameraView, playbacks
from .camera_wall import WallCameraController
from .card_grid import CardGridLayout
from .card_templates import GEEK_STYLES, available_styles, resolve_card_style
from .device_card import DeviceCard
from .dnd import DragGesture, DragGuard
from .menu import Menu, add_choice, submenu
from .scene_bar import SceneBar
from .widgets import IconProvider, draw_text, paint_disclosure


def rounded_shot(widget: QWidget) -> QPixmap:
    """把部件画进一张**四角透明**的位图里，给拖动排序时的浮动快照用。

    不能走"先 ``grab()`` 再抠角"那条路（11-13 试过两版都不成）：

    * ``grab()`` 得到的是**不透明**位图。卡片自绘只铺一个圆角矩形，四角那几像素
      从没被画过，在不透明位图里就是黑的 → 拖动时四块黑角；
    * 事后用 mask + ``DestinationIn`` 抠掉也不行：卡片自己的圆角**已经在黑底上
      混过一次色**了，弧线那几像素是 ``卡片色×α + 黑×(1-α)``，再抠一次只会得到
      一圈更暗的描边 + 明显的阶梯（用户 11-13 二次反馈"边缘不光滑、有锯齿"）。

    所以这里换个顺序：**先备一张透明画布，用圆角路径裁好，再让卡片往上画**。
    卡片自绘时宁可"画满一个直角"，多出来的部分会被裁掉；弧线上的像素只和
    透明混一次色，颜色干净、边缘就是 Qt 自己的抗锯齿。

    两个必须一起做的细节：

    * ``RenderFlags(DrawChildren)``——**不带** ``DrawWindowBackground``。默认那面
      旗子会先按调色板把控件矩形铺一遍（离屏是 ``#EFEFEF``，深色主题下近黑），
      卡片自己有 0.5px 内缩，那圈铺底色就从弧线边缘透出来，成了一圈浅/深毛边
      ——正是用户说的"锯齿"。
    * ``devicePixelRatio`` 通过 ``painter.scale`` 折算：位图是物理像素、控件坐标是
      逻辑像素，不折的话高 DPI 上会被放大一圈。
    """
    dpr = widget.devicePixelRatioF() or 1.0
    w, h = widget.width(), widget.height()
    img = QImage(max(1, round(w * dpr)), max(1, round(h * dpr)),
                 QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    painter.scale(dpr, dpr)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, w, h), theme.RADIUS_CARD, theme.RADIUS_CARD)
    painter.setClipPath(clip)
    widget.render(painter, QPoint(0, 0), QRegion(),
                  QWidget.RenderFlags(QWidget.DrawChildren))
    painter.end()
    out = QPixmap.fromImage(img)
    out.setDevicePixelRatio(dpr)
    return out


class DragGhost(QWidget):
    """拖动时的浮动快照：只画那张透明位图，**不铺任何底色**。

    用 ``QLabel`` 装 pixmap 会踩一个很隐蔽的坑：``QLabel`` 是普通子控件，绘制前
    Qt 会先按调色板把它的矩形铺一遍（离屏默认是浅灰 ``#EFEFEF``，深色主题下接近
    纯黑）。位图抠掉的那四个角就露出这层底色 —— 看起来"黑块还在"，而且弧线上的
    半透明像素还要跟这层底色再混一次，边上一圈浅色/深色毛边，像锯齿（用户 11-13
    二次反馈"只改了左上角、其他角还是黑块、边也不光滑"）。

    ``WA_TranslucentBackground`` 让它不铺底，四角露出的是**下面已经画好的墙**。
    """

    def __init__(self, parent: QWidget, shot: QPixmap) -> None:
        super().__init__(parent)
        self._shot = shot
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)
        # 逻辑尺寸（= 控件尺寸）：pixmap 自己带 dpr，resize 按逻辑像素算
        dpr = shot.devicePixelRatio() or 1.0
        self.resize(round(shot.width() / dpr), round(shot.height() / dpr))

    def pixmap(self) -> QPixmap:
        """给验证脚本读四角 alpha 用（别按 QLabel 的接口想它）。"""
        return self._shot

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 回调
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(0, 0, self._shot)


class _RoomHeader(QWidget):
    """房间标题行：房间名（已隐藏设备分组后面再跟台数）。

    高度 38 是给它自己和卡片流之间留出的呼吸位——卡片墙密，分区之间必须
    有一行"不说话"的标题，否则整面墙会读成一张网格。

    ``collapsible`` 只有首页末尾的「已隐藏设备」分区用：那一组是"留个后路"的
    东西，平时不想看，收起后只留这一行。整行可点，disclosure 三角（收起 ▶ /
    展开 ▼）**紧跟在标题后面**——放最右边离标题隔着一整行空白，没人会想到
    那一行能点，也就谈不上"发现得了"。
    """

    H = 38
    #: 三角的半边长 / 厚度 / 与标题之间 / 与台数之间
    _CHEV_HALF = 4.5
    _CHEV_DEPTH = 2.6
    _CHEV_GAP = 8
    _NOTE_GAP = 8

    toggled = Signal()

    def __init__(
        self,
        view: RoomView,
        palette: theme.Palette,
        note: str = "",
        *,
        collapsible: bool = False,
        collapsed: bool = False,
    ) -> None:
        super().__init__()
        self._p = palette
        self._room = view.room_label
        self._note = note
        self._subtle = view.kind == "hidden"
        self._collapsible = collapsible
        self._collapsed = collapsed
        self._hover = False
        self.setFixedHeight(self.H)
        # 可点的行得自己接鼠标；不可点的照旧透传，别去挡下面卡片的事件
        self.setAttribute(Qt.WA_TransparentForMouseEvents, not collapsible)
        if collapsible:
            self.setCursor(Qt.PointingHandCursor)

    def set_collapsed(self, collapsed: bool) -> None:
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        self.update()

    def set_palette(self, palette: theme.Palette) -> None:
        self._p = palette
        self.update()

    def set_note(self, note: str) -> None:
        if self._note == note:
            return
        self._note = note
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        # 用 release 而不是 press：按下后拖开再松手不该触发折叠
        if self._collapsible and event.button() == Qt.LeftButton \
                and self.rect().contains(event.position().toPoint()):
            self.toggled.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        if self._collapsible:
            self._hover = True
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._collapsible:
            self._hover = False
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self._p
        size = theme.FS_TAB if self._subtle else theme.FS_SECTION
        color = pal.text_mute if self._subtle else pal.text
        if self._hover:
            color = pal.text_soft  # 悬停提亮一档，暗示整行可点

        # 三角和台数都跟着标题走：先量出标题宽度，再依次排下去
        font = QFont(p.font())
        font.setPixelSize(size)
        font.setWeight(QFont.DemiBold)
        title_w = QFontMetrics(font).horizontalAdvance(self._room)
        title_rect = QRect(2, 0, max(0, self.width() - 4), self.height())
        x = 2 + title_w
        if self._collapsible:
            title_rect.setWidth(max(0, min(title_rect.width(), title_w + 2)))
            x += self._CHEV_GAP
            self._paint_chevron(p, pal, x)
            x += 2 * self._CHEV_HALF
        draw_text(p, title_rect, self._room, size=size, color=color,
                  weight=QFont.DemiBold)
        if self._note:
            note_x = x + (self._NOTE_GAP if self._collapsible else 6)
            draw_text(p, QRect(note_x, 0, max(0, self.width() - note_x - 8),
                               self.height()),
                      self._note, size=11, color=pal.text_mute)
        p.end()

    def _paint_chevron(self, p: QPainter, pal: theme.Palette, x: float) -> None:
        """紧跟标题的 disclosure 三角：收起 ▶ / 展开 ▼（画法在 widgets）。"""
        color = pal.text_soft if self._hover else pal.text_mute
        paint_disclosure(
            p, QPointF(x + self._CHEV_HALF, self.height() / 2),
            collapsed=self._collapsed, half=self._CHEV_HALF, depth=self._CHEV_DEPTH,
            color=color,
        )


class _GroupLabel(QWidget):
    """「已隐藏设备」分区内部的房间小标题（如「客厅 · 3 台」）。

    隐藏设备常常来自好几个房间，而智能开关 / 音箱这类设备在不同房间里名字
    完全一样，混在一张流里根本认不出哪个是哪个。这行只做定位，不交互。
    """

    H = 20

    def __init__(self, text: str, palette: theme.Palette) -> None:
        super().__init__()
        self._text = text
        self._p = palette
        self.setFixedHeight(self.H)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_palette(self, palette: theme.Palette) -> None:
        self._p = palette
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        draw_text(p, self.rect().adjusted(2, 0, -8, 0), self._text, size=12,
                  color=self._p.text_soft, weight=QFont.DemiBold)
        p.end()


def _rooms_in_order(devices) -> list[tuple[str, str]]:
    """按首次出现顺序列出这批设备所属的 (房间 id, 显示名)。

    隐藏分组的顺序来自 ``prefs.order_hidden``（用户拖过的在前），用首现顺序
    分组就自然沿用了那个顺序，不用再单独排一次房间。
    """
    seen: list[tuple[str, str]] = []
    for d in devices:
        room_id = d.room_id
        if all(room_id != key for key, _ in seen):
            seen.append((room_id, d.node.room or UNASSIGNED_ROOM_LABEL))
    return seen


class RoomSection(QWidget):
    """一个房间：标题行 + 卡片流。

    「已隐藏设备」分区会**再按房间分一层**：隐藏设备往往来自好几个房间，
    智能开关 / 音箱这类名字在不同房间里一模一样，平铺在一张流里认不出来。
    只有一个房间时不分组——多一行标题纯属噪音。
    """

    #: 用户点了标题行（只有可折叠的「已隐藏设备」分区会发）
    collapse_changed = Signal(bool)

    def __init__(
        self,
        view: RoomView,
        *,
        palette: theme.Palette,
        note: str = "",
        collapsed: bool = False,
    ) -> None:
        super().__init__()
        self._p = palette
        self.view = view
        self.cards: dict[str, DeviceCard] = {}
        self._note = note
        self._collapsible = view.kind == "hidden"
        self._collapsed = bool(collapsed) and self._collapsible
        #: 每张卡片流；非分组分区只有一条
        self.flows: list[CardGridLayout] = []
        #: 房间 → (小标题, 卡片流宿主, 卡片流)，只有分组时才有
        self._groups: dict[str, tuple[_GroupLabel, QWidget, CardGridLayout]] = {}

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        self.header = _RoomHeader(view, palette, note,
                                  collapsible=self._collapsible,
                                  collapsed=self._collapsed)
        self.header.toggled.connect(self._on_header_clicked)
        col.addWidget(self.header)

        body = QWidget()
        self._body = body
        rooms = _rooms_in_order(view.devices) if self._collapsible else []
        if len(rooms) > 1:
            outer = QVBoxLayout(body)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(4)
            for room_id, room_name in rooms:
                count = sum(1 for d in view.devices if d.room_id == room_id)
                label = _GroupLabel(f"{room_name} · {count} 台", palette)
                host = QWidget()
                # 卡片流要能把 heightForWidth 传给父布局，否则分组后高度算不出来
                policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
                policy.setHeightForWidth(True)
                host.setSizePolicy(policy)
                # 卡片间距 8dp：米家首页网格的实测值（见风格参考 3.2）
                flow = CardGridLayout(host, margin=0, h_gap=8, v_gap=8)
                outer.addWidget(label)
                outer.addWidget(host)
                self._groups[room_id] = (label, host, flow)
                self.flows.append(flow)
            outer.addStretch(1)
        else:
            # 卡片间距 8dp：米家首页网格的实测值（见风格参考 3.2）
            self.flows.append(CardGridLayout(body, margin=0, h_gap=8, v_gap=8))
        col.addWidget(body)
        self._body.setVisible(not self._collapsed)

    @property
    def flow(self) -> CardGridLayout:
        """主卡片流（非分组分区就是唯一那一条）。"""
        return self.flows[0]

    @property
    def draggable(self) -> bool:
        """只有普通房间的单一卡片流支持拖动排序。

        分组（已隐藏设备）分区里一条 flow 只装一个房间的一部分，跨组拖动
        会让"顺序"和"房间归属"两件事混在一起；等隐藏列表也有独立排序入口
        再放开。
        """
        return not self._groups and self.view.kind != "hidden"

    # -- 折叠 ------------------------------------------------------------
    @property
    def collapsible(self) -> bool:
        return self._collapsible

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        """只改界面，**不落盘**。

        写偏好是 ``WallView`` 的事：切主题 / 切家庭重建墙时要按偏好恢复，
        用户在标题行上的点击才落盘。
        """
        collapsed = bool(collapsed) and self._collapsible
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        self._body.setVisible(not collapsed)
        self.header.set_collapsed(collapsed)
        self.sync_note()

    def sync_note(self) -> None:
        """标题后面常驻台数（展开 / 收起都一样）。

        收起时它就是"里面还有几台"的唯一线索；展开时也能一眼看出这一组有多
        少东西。原来收起态才显示、且附带一句「可在设置里恢复」——现在这组里
        右键就能取消隐藏，那句话只会把人往设置页支，删掉。
        """
        if self._collapsible:
            self.header.set_note(f"{len(self.cards)} 台")

    def _on_header_clicked(self) -> None:
        self.set_collapsed(not self._collapsed)
        self.collapse_changed.emit(self._collapsed)

    def add_card(self, card: DeviceCard) -> None:
        self.cards[card.state.did] = card
        room_id = card.state.room_id
        group = self._groups.get(room_id)
        (group[2] if group is not None else self.flow).addWidget(card)

    def invalidate_flows(self) -> None:
        """所有卡片流重排（改样式后都要走这一下）。"""
        for flow in self.flows:
            flow.invalidate()
        self._body.updateGeometry()

    def set_palette(self, palette: theme.Palette) -> None:
        self._p = palette
        self.header.set_palette(palette)
        for label, _host, _flow in self._groups.values():
            label.set_palette(palette)


class WallView(QScrollArea):
    """可滚动的房间墙。"""

    card_clicked = Signal(str)
    card_toggled = Signal(str, int, int)
    scene_run = Signal(str)
    hide_requested = Signal(str, bool)  # did, 是否隐藏
    scene_hide_requested = Signal(str, bool)  # scene_id, 是否隐藏
    scene_shortcut_requested = Signal(str)  # scene_id：在桌面建一个执行它的快捷方式
    card_value_committed = Signal(str, int, int, object)  # did, siid, piid, value
    card_style_requested = Signal(str, str)  # did, 样式 id（宽度由样式自带）
    capability_refresh_requested = Signal(str)  # did：清能力缓存并立刻重查
    device_reset_requested = Signal(str)  # did：清掉这台设备的全部本地配置

    def __init__(self, store: Store, icons: IconProvider, palette: theme.Palette) -> None:
        super().__init__()
        self._store = store
        self._icons = icons
        self._p = palette
        self._sections: list[RoomSection] = []
        self._cards: dict[str, DeviceCard] = {}
        self._home = ""
        #: 房间筛选：``"*"`` = 全部设备，其余是 ``RoomView.room``（普通房间 / 未分组 /
        #: 已隐藏那组的合成 id 都在内）。侧栏点某一间时把墙收成那一间，
        #: 见 ``set_room_filter``（2026-12-08 用户改的交互，原来是滚过去）。
        self._room_filter = "*"

        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self.scene_bar: SceneBar | None = None

        self._root = QWidget()
        self._root.setObjectName("Root")
        self._col = QVBoxLayout(self._root)
        self._col.setContentsMargins(28, 4, 28, 28)
        self._col.setSpacing(24)
        self.setWidget(self._root)

        # 摄像头：同一时刻只允许一张卡播放，取址在工作线程里
        self._camera_ctl = WallCameraController(store, self)
        # 某台设备的极客版能力探出来了：如果用户早先选过这个样式，那时可能因为
        # "还没探到"被兜底成标准卡，现在按偏好重新解析一次（只刷那一张）。
        store.on_geek_ability = self._on_geek_ability
        # 滚出可视区域就停播（滚动条动一下就检查，成本只是一次矩形相交）
        self.verticalScrollBar().valueChanged.connect(self._check_active_visible)
        # 会话结束（详情页 / 独立窗口关掉、设备离线）时叫醒停在 MOVED 的卡片
        playbacks().on_finish(self._on_session_finished)

        # 拖动排序的状态。事件在每张卡片上过滤，真正移动的是布局里的项顺序。
        self._drag_gesture = DragGesture()
        self._drag_card: DeviceCard | None = None
        self._drag_section: RoomSection | None = None
        self._drag_origin = -1
        self._drag_started = False
        self._drag_ghost: DragGhost | None = None
        self._drag_grab = QPoint()
        # 拖动途中的外部中断（Alt+Tab / 截图快捷键 / 在窗口外松手）：事件断了也不能
        # 把幽灵和占位框留在画面上，见 dnd.DragGuard
        self._drag_guard = DragGuard(self)
        self._drag_guard.aborted.connect(self._on_drag_aborted)

    # -- 构建 ------------------------------------------------------------
    def _clear(self) -> None:
        self._cancel_drag()
        # 卡片马上要被 deleteLater，先把墙上的取流会话和播放器收掉
        self._camera_ctl.stop_active("重建卡片墙")
        while self._col.count():
            item = self._col.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._sections.clear()
        self._cards.clear()
        self.scene_bar = None

    def refresh_scenes(self, scenes: list[dict[str, Any]]) -> None:
        """场景数据重拉后只换这一条，不重建整面墙。

        低频刷新（5 分钟一轮 + F5）会顺带把场景拉回来，但那轮设备集通常没变，
        ``MainWindow._on_loaded`` 走的是 ``update_cards``（只刷卡片）——场景条不会
        重画，结果手机里新建 / 改名 / 删掉的场景得重启程序才看得到。这里补上，
        顺带保住滚动位置、卡片状态和正在播的画面（整墙重建会把这些全丢）。

        全部场景被删或停用时条自己 ``setVisible(False)`` 并把高度设成 0，控件留着
        复用——下次又有场景时不必重新插布局。
        """
        if self.scene_bar is None:
            if not any(s.get("enable", True) for s in scenes):
                return
            bar = SceneBar(self._p)
            bar.scene_run.connect(self.scene_run)
            bar.scene_menu.connect(self._on_scene_menu)
            bar.collapse_changed.connect(self._on_scene_collapsed)
            # 先入布局再加内容，理由同 build()：否则会先当顶层窗口闪一下
            self._col.insertWidget(0, bar)
            self.scene_bar = bar
            # 收起态要按**当前视图**（家庭 + 房间筛选）灌进去，不能沿用上一次的
            bar.set_collapsed(self._scene_collapsed())
            bar.set_scenes(scenes)
            return
        self.scene_bar.set_scenes(scenes)

    def build(self) -> None:
        """拓扑 / 家庭 / 排序变化后重建整个墙。"""
        self._clear()

        scenes = self._store.scenes_for(self._home) if self._home else self._store.scenes
        if scenes:
            self.scene_bar = SceneBar(self._p)
            self.scene_bar.scene_run.connect(self.scene_run)
            self.scene_bar.scene_menu.connect(self._on_scene_menu)
            self.scene_bar.collapse_changed.connect(self._on_scene_collapsed)
            # 先入布局再加内容：set_scenes 末尾会 setVisible(True)，此时若还没有父控件，
            # Qt 会把它当成独立顶层窗口先 show 一次——切主题重建时就是那一闪的小窗。
            self._col.addWidget(self.scene_bar)
            self.scene_bar.set_collapsed(self._scene_collapsed())
            self.scene_bar.set_scenes(scenes)

        for view in self._store.rooms(self._home or None):
            # 只有「已隐藏设备」分区可折叠；其它房间的标题行照旧是一行静字
            collapsed = view.kind == "hidden" and self._store.prefs.hidden_collapsed
            section = RoomSection(view, palette=self._p, collapsed=collapsed)
            section.collapse_changed.connect(self._on_section_collapsed)
            for st in view.devices:
                # 只分两种卡：摄像头卡自己铺视频控件，其余一律 ``DeviceCard``。
                # 「极客版入口」不是另一种卡，是内容带的一种 body（``BODY_GEEK``），
                # 和滑条 / 读数同级——所以这里不需要按能力挑类。
                # 曾经有过 ``GeekCard``（2026-11-11 ～ 11-16），因为"墙上非摄像头
                # 全是它"，它内部的极客几何被误用到标准卡上，整面墙的产品图消失过。
                # 而按能力挑类也走不通：能力是型号白名单 + 探测来的，卡片类却不随
                # 样式切换重建（``apply_card_style`` 只 ``set_style``），换类就得
                # 重造整面墙，滚动位置和悬停全丢。
                cls = (
                    CameraCard
                    if is_camera(st.node.model, st.card.category)
                    else DeviceCard
                )
                card = cls(
                    st,
                    self._icons,
                    self._p,
                    resolve_card_style(self._store.prefs, st.did, st.card),
                )
                if isinstance(card, CameraCard):
                    card.play_requested.connect(
                        lambda c=card: self._camera_ctl.request_play(c)
                    )
                    card.view_state_changed.connect(
                        lambda state, c=card: self._camera_ctl.on_view_state(c, state)
                    )
                # 中枢网关：卡片右半那个大按钮（只在「极客版入口」样式下存在，
                # 没有按钮时下面的 set_busy / set_result 都是空操作）
                card.geek_requested.connect(self._on_geek_requested)
                card.clicked.connect(self.card_clicked)
                card.toggled.connect(self.card_toggled)
                card.menu_requested.connect(self._on_card_menu)
                card.value_committed.connect(self.card_value_committed)
                card.installEventFilter(self)
                section.add_card(card)
                self._cards[st.did] = card
            # 卡片装完才知道台数，标题后面的「N 台」要在这里补一次
            section.sync_note()
            self._col.addWidget(section)
            self._sections.append(section)

        if not self._sections:
            self._col.addWidget(self._placeholder("没有找到设备"))
        else:
            self._col.addStretch(1)

        # 重建也得守住当前筛选：隐藏设备 / 改排序 / 切主题都会走到这里，
        # 用户明明停在某一间房，重建后突然把别的房间放出来等于把他的选择弄丢了。
        self._apply_room_filter()

    def _relayout(self) -> None:
        """让根布局重新分配各分区的高度。

        ``_body`` 是 ``CardGridLayout``（带 ``heightForWidth``）的宿主，收起时把它
        hide 掉会切断那条链；父 ``QVBoxLayout`` 不会自己重算——实测收起后分区
        仍然保持展开时的高度，只是卡片不画了，下面多出一大片空白。必须显式
        ``activate()``。
        """
        self._col.invalidate()
        self._col.activate()

    def _on_section_collapsed(self, collapsed: bool) -> None:
        """「已隐藏设备」分区收起 / 展开：只落盘，**不重建墙**。

        变化只发生在这一个 section 内部，重建整墙会把滚动位置、鼠标悬停和
        别的分区状态一起丢掉。
        """
        self._store.prefs.set_hidden_collapsed(collapsed)
        self._relayout()
        self._check_active_visible()

    # -- 极客版入口 ------------------------------------------------------
    def _on_geek_requested(self, did: str) -> None:
        """点了中枢网关卡片右半的大按钮：取码 → 复制 → 打开浏览器。

        取码是一次云端往返（几百毫秒），走 ``store`` 的工作线程，界面不等它。
        **一次点击 = 消耗一枚码**（取新码会让旧码立即失效），所以往返期间按钮
        置忙、不接受第二次点击——否则连点三下就白烧三枚。
        """
        card = self._cards.get(did)
        if card is not None:
            card.set_busy(True)
        self._store.fetch_geek_passcode(
            did, lambda entry, error, url: self._on_geek_done(did, entry, error, url)
        )

    def _on_geek_done(self, did: str, entry: Entry | None, error: str, url: str) -> None:
        """取码回来了：复制 → 开浏览器 → 在按钮上留下结论。

        提示条的位置是**屏幕中央偏上**（``tooltip.toast_top``）而不是锚在卡片上：
        点完按钮浏览器立刻抢走焦点，锚在卡片上的提示只活在那 0.2 秒里，等于没有。
        这条因此不随失焦收起，用户切到浏览器时正好能在屏幕上半部看到那串码。

        按钮上同时留下结论——提示几秒后自己收，按钮是回到程序时唯一还记得
        「刚才成了没成」的地方；失败时它同时就是重试入口。
        """
        card = self._cards.get(did)
        anchor: QWidget = card if card is not None else self
        if card is not None:
            card.set_busy(False)

        if entry is not None:
            # 先复制再开浏览器：打开网页会抢焦点，剪贴板不受影响；
            # 用户切过去正好按 Ctrl+V，不用再回来找这串数字。
            QGuiApplication.clipboard().setText(entry.code)
            if card is not None:
                card.set_result(entry.code)
            if QDesktopServices.openUrl(QUrl(entry.url)):
                tooltip.toast_top(
                    anchor,
                    f"登录码 {entry.code} 已复制，已打开极客版",
                    self._p,
                    kind=tooltip.TOAST_OK,
                )
            else:
                tooltip.toast_top(
                    anchor,
                    f"登录码 {entry.code} 已复制；没能打开浏览器，地址 {entry.url}",
                    self._p,
                    kind=tooltip.TOAST_FAIL,
                    ms=5200,
                )
            return

        # 失败：地址拿到过就先打开网页，码让用户手输——比什么都不做有用
        if card is not None:
            card.set_error()
        if url and QDesktopServices.openUrl(QUrl(url)):
            tooltip.toast_top(
                anchor,
                f"{error}；网页已打开，登录码请手动输入",
                self._p,
                kind=tooltip.TOAST_FAIL,
                ms=5200,
            )
            return
        tooltip.toast_top(
            anchor, error or "取码失败", self._p, kind=tooltip.TOAST_FAIL, ms=5200
        )

    def _on_card_menu(self, did: str, pos: QPoint) -> None:
        """打开详情 / 卡片样式 / 强制刷新 / 重置设备配置 / 隐藏设备。

        「强制刷新」只清能力账本里这台设备「已确认不支持」的记录并立刻重查，
        **不是**刷新读数；「重置设备配置」清的是本机偏好（样式 / 隐藏 / 排序），
        两项都要二次确认或明确提示，所以只发信号、不在墙面里直接动手。
        隐藏分组里的卡片走同一个 ``_on_card_menu``，右键一样能到这两项。
        """
        hidden = self._store.prefs.is_hidden(did)
        st = self._store.devices.get(did)
        menu = Menu(self, self._p)
        act_open = menu.addAction("打开详情")
        menu.addSeparator()

        if st is not None:
            current = resolve_card_style(self._store.prefs, did, st.card)
            style_menu = submenu(menu, "卡片样式", self._p)
            choices = available_styles(st.card)
            for preset in choices:
                add_choice(style_menu, preset.menu_label, ("style", preset.id),
                           ("style", current.id), self._p)
            if len(choices) <= 1:
                hint = style_menu.addAction("该品类暂无其它样式")
                hint.setEnabled(False)
        menu.addSeparator()
        act_refresh = menu.addAction("强制刷新")
        act_reset = menu.addAction("重置设备配置")
        menu.addSeparator()
        act_hide = menu.addAction("取消隐藏" if hidden else "隐藏设备")

        chosen = menu.exec(pos)  # 子菜单里被点的 action 也会作为返回值
        if chosen is None:
            return
        if chosen is act_open:
            self.card_clicked.emit(did)
        elif chosen is act_refresh:
            self.capability_refresh_requested.emit(did)
        elif chosen is act_reset:
            self.device_reset_requested.emit(did)
        elif chosen is act_hide:
            self.hide_requested.emit(did, not hidden)
        else:
            data = chosen.data()
            if isinstance(data, tuple) and len(data) == 2 and data[0] == "style":
                self.card_style_requested.emit(did, str(data[1]))

    def _on_scene_menu(self, scene_id: str, pos: QPoint) -> None:
        """场景胶囊右键：执行 / 建桌面快捷方式 / 隐藏。

        「创建桌面快捷方式」是**幂等**的：同一个场景再点一次就是覆盖，不做
        "删除"入口——快捷方式是桌面上的一个普通文件，用户自己删最快；
        程序也不记"哪个场景建过"，那份账一旦用户改名/挪走就必然对不上。
        """
        hidden = self._store.prefs.is_scene_hidden(scene_id)
        menu = Menu(self, self._p)
        act_run = menu.addAction("执行场景")
        act_shortcut = menu.addAction("创建桌面快捷方式")
        menu.addSeparator()
        act_hide = menu.addAction("恢复显示" if hidden else "隐藏场景")
        chosen = menu.exec(pos)
        if chosen is act_run:
            self.scene_run.emit(scene_id)
        elif chosen is act_shortcut:
            self.scene_shortcut_requested.emit(scene_id)
        elif chosen is act_hide:
            self.scene_hide_requested.emit(scene_id, not hidden)

    def _placeholder(self, text: str) -> QWidget:
        lab = QLabel(text)
        lab.setAlignment(Qt.AlignCenter)
        lab.setFixedHeight(180)
        lab.setStyleSheet(f"color:{self._p.text_mute}; font-size:14px;")
        return lab

    def show_placeholder(self, text: str) -> None:
        """数据还没回来时的空状态。"""
        self._clear()
        self._col.addWidget(self._placeholder(text))
        self._col.addStretch(1)

    # -- 增量刷新 --------------------------------------------------------
    def update_cards(self, dids: set[str]) -> None:
        for did in dids:
            card = self._cards.get(did)
            st = self._store.devices.get(did)
            if card is not None and st is not None:
                if not st.online:
                    # 离线卡片不能继续占着观看位；先让控制器把会话和播放器收掉
                    self._camera_ctl.stop_if_card(card, "设备离线")
                card.refresh(st)

    def _on_geek_ability(self, did: str) -> None:
        """探测出结论后只做一件事：若这张卡**应该**用极客版样式，按新结论重解析一次。

        判据有两条，都必须管：

        * 用户显式选了某个极客版样式（偏好里存着 id）；
        * 用户没选过，但**品类默认**就是极客版小卡（网关 2026-11-16 起的默认）——
          对**没登记白名单**的型号，探测前 ``available()`` 不成立，卡片先按标准
          产品图显示，结论回来时必须重新解析，否则要等到重启才变成小卡；
          登记过白名单的型号在建卡时就已经是小卡，走不到这里。

        正常路径上（偏好为空、默认也不是极客版的设备）什么都不会发生。
        """
        st = self._store.devices.get(did)
        if st is None or self._cards.get(did) is None:
            return
        want = self._store.prefs.card_style(did)
        if want in GEEK_STYLES or (want is None and st.card.default_style in GEEK_STYLES):
            self.apply_card_style(did)

    def apply_card_style(self, did: str) -> None:
        """右键改完样式后**只**刷新这一张卡。

        设备集合和顺序都没变，重建整面墙会把滚动位置、其它卡上的悬停、
        甚至正在拖动的滑条一起丢掉；这里只换样式再让 CardGridLayout 重排一次。
        """
        card = self._cards.get(did)
        st = self._store.devices.get(did)
        if card is None or st is None:
            return
        # 2×2 实时画面的卡片换样式时，正在播的那一路要先停掉
        self._camera_ctl.stop_if_card(card, "改卡片样式")
        card.set_style(resolve_card_style(self._store.prefs, did, st.card))
        for section in self._sections:
            if did in section.cards:
                section.invalidate_flows()
                break
        # 这里只标记失效、不强制 activate：卡片自己的 CardGridLayout 会重排，
        # 立刻重算根布局反而会把正在拖动的滑条/滚动位置带着抖一下。
        self._col.invalidate()

    # -- 摄像头生命周期 ---------------------------------------------------
    def stop_playback(self, reason: str = "") -> None:
        """墙面上任何"看不见了"的动作都走这里：停播 + 放播放器 + 归还观看位。"""
        self._camera_ctl.stop_active(reason)

    def hand_off_active_to(self, target: CameraView | None, did: str) -> bool:
        """把墙上正在播的这一路交给详情页（同一个播放器，不重连）。

        返回 False 表示没交出去（没在播 / 播的是别的设备 / 目标控件不可用），
        调用方应退回"先停再重开"。逻辑在 ``WallCameraController`` 里，这里只是
        和 ``stop_playback`` 一样开个门——主窗口拿的是 ``WallView``，不持有 controller。
        """
        return self._camera_ctl.hand_off_active_to(target, did)

    def adopt_back(self, did: str) -> bool:
        """把会话从详情页 / 独立窗口收回到墙上那张卡（同一个播放器，不重连）。

        只在卡片**还看得见**时收回：滚出视野时收回来等于留下一条看不见的会话，
        既占观看位又让"滚出去就停"的规矩失效，这时宁可结束它。
        """
        owner = playbacks()
        if not owner.active or owner.did != did:
            return False
        for card in self._cards.values():
            view = getattr(card, "view", None)
            if view is None or view.state != CameraView.MOVED:
                continue
            if card.state.did != did or not self._card_on_screen(card):
                continue
            if owner.move(view, "wall"):
                self._camera_ctl.take_back(card)
                return True
        return False

    def _on_session_finished(self) -> None:
        """会话真的结束之后，把还停在 MOVED 的卡片放回空闲态。

        ``MOVED`` 的卡片已经不是"活动卡"，会话搬走时也没人通知它；它自己的
        ``refresh`` 只在 store 推新状态时才跑。少了这一步，关掉详情页后卡片会
        永远停在"画面已在其他窗口中播放"（2026-11-10 实测的 bug）。
        """
        if playbacks().active:
            return  # 还在别处播（独立窗口），提示是对的
        for card in tuple(self._cards.values()):
            # 墙上不只是摄像头卡：只有 CameraCard 才有画面控件
            view = getattr(card, "view", None)
            if view is None:
                continue
            try:
                if view.state == CameraView.MOVED:
                    view.show_idle()
            except RuntimeError:
                # 卡片已经被 deleteLater：忽略即可
                continue

    def _card_on_screen(self, card: DeviceCard) -> bool:
        """卡片现在是不是真在可视区域里（隐藏算不在）。"""
        try:
            if not card.isVisible():
                return False
            top_left = card.mapTo(self.viewport(), QPoint(0, 0))
            return self.viewport().rect().intersects(QRect(top_left, card.size()))
        except RuntimeError:
            return False

    def _check_active_visible(self) -> None:
        card = self._camera_ctl.active_card
        if card is None:
            return
        if not card.isVisible():
            self._camera_ctl.stop_active("卡片不可见")
            return
        vp = self.viewport().rect()
        top_left = card.mapTo(self.viewport(), QPoint(0, 0))
        if not vp.intersects(QRect(top_left, card.size())):
            self._camera_ctl.stop_active("滚出可视区域")

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # 窗口变窄可能触发 2×2 → 1×1 的降级；播放中的卡片若因此不可见也要收
        self._check_active_visible()

    # -- 拖动排序 ---------------------------------------------------------
    def _section_of(self, card: DeviceCard) -> RoomSection | None:
        for section in self._sections:
            if card.state.did in section.cards:
                return section
        return None

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if not isinstance(obj, DeviceCard):
            return super().eventFilter(obj, event)
        et = event.type()
        if et == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self._on_drag_press(obj, event)
        elif et == QEvent.MouseMove and self._drag_card is obj:
            if self._on_drag_move(obj, event):
                return True
        elif et == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            if self._drag_card is obj:
                if self._drag_started:
                    self._finish_drag(commit=True)
                    return True
                self._cancel_drag()
        return super().eventFilter(obj, event)

    def _on_drag_press(self, card: DeviceCard, event) -> None:
        section = self._section_of(card)
        usable = (
            section is not None
            and section.draggable
            and not self._drag_started
            and not card.interactive_at(event.position().toPoint())
        )
        if not usable:
            self._cancel_drag()
            return
        self._drag_card = card
        self._drag_section = section
        self._drag_origin = section.flow.index_of(card)
        self._drag_started = False
        self._drag_gesture.press(event.globalPosition().toPoint())

    def _on_drag_move(self, card: DeviceCard, event) -> bool:
        global_pos = event.globalPosition().toPoint()
        if not self._drag_started:
            if not self._drag_gesture.move(global_pos):
                return False
            self._begin_drag(card, global_pos)
            return True
        self._update_drag(global_pos)
        return True

    def _begin_drag(self, card: DeviceCard, global_pos: QPoint) -> None:
        self._drag_started = True
        # 拖动时画面没有意义，而且会一直占着观看位
        self._camera_ctl.stop_active("拖动排序")
        pix = rounded_shot(card)
        card_pos = card.mapTo(self.viewport(), QPoint(0, 0))
        vp_pos = self.viewport().mapFromGlobal(global_pos)
        self._drag_grab = vp_pos - card_pos
        ghost = DragGhost(self.viewport(), pix)
        ghost.setGeometry(card_pos.x(), card_pos.y(), card.width(), card.height())
        ghost.show()
        ghost.raise_()
        self._drag_ghost = ghost
        # 被拖的卡片自己变成占位框：继续占 span×rows 个格子，网格不会塌
        card.set_drag_placeholder(True)
        card.setCursor(Qt.ClosedHandCursor)
        self._drag_guard.start()

    def _update_drag(self, global_pos: QPoint) -> None:
        if self._drag_card is None or self._drag_section is None:
            return
        vp = self.viewport()
        vp_pos = vp.mapFromGlobal(global_pos)
        if self._drag_ghost is not None:
            self._drag_ghost.move(vp_pos - self._drag_grab)
        # 靠近上下边缘时自动滚，长房间也能把卡拖到屏外
        bar = self.verticalScrollBar()
        if vp_pos.y() < 28:
            bar.setValue(bar.value() - 24)
        elif vp_pos.y() > vp.height() - 28:
            bar.setValue(bar.value() + 24)
        flow = self._drag_section.flow
        host = flow.parentWidget()
        if host is None:
            return
        # 落点看**被拖卡片的中心**，不是鼠标点：抓取点落在卡片哪儿是随机的，
        # 用鼠标判定会让"同一位置、换个抓法"得出不同落点（用户 11-18 报的错位）。
        ghost = self._drag_ghost
        probe = ghost.geometry().center() if ghost is not None else vp_pos
        flow_pos = host.mapFrom(vp, probe)
        source = self._drag_card
        target = flow.drop_index(flow_pos, source)
        current = flow.index_of(source)
        if target != current and flow.move_item(current, target):
            flow.invalidate()
            flow.activate()
            self._relayout()

    def _finish_drag(self, *, commit: bool) -> None:
        self._drag_guard.stop()
        card, section = self._drag_card, self._drag_section
        origin = self._drag_origin
        if card is None:
            self._cancel_drag()
            return
        card.set_drag_placeholder(False)
        card.unsetCursor()
        if self._drag_ghost is not None:
            self._drag_ghost.hide()
            self._drag_ghost.deleteLater()
            self._drag_ghost = None
        if section is not None:
            flow = section.flow
            if not commit:
                # 取消：把布局项挪回按下时的位置，偏好一点都不写
                current = flow.index_of(card)
                if 0 <= origin < len(flow.widgets()) and current != origin:
                    flow.move_item(current, origin)
            else:
                dids = [
                    w.state.did
                    for w in flow.widgets()
                    if isinstance(w, DeviceCard)
                ]
                if dids:
                    self._store.set_device_order(
                        section.view.home,
                        section.view.room,
                        dids,
                        notify=False,
                    )
            flow.invalidate()
            flow.activate()
        self._drag_gesture.reset()
        self._drag_card = None
        self._drag_section = None
        self._drag_origin = -1
        self._drag_started = False
        self._relayout()

    def _cancel_drag(self) -> None:
        self._drag_guard.stop()
        if self._drag_started:
            self._finish_drag(commit=False)
            return
        self._drag_gesture.reset()
        self._drag_card = None
        self._drag_section = None
        self._drag_origin = -1
        self._drag_started = False

    def _on_drag_aborted(self, reason: str) -> None:
        """拖动被外部打断（切程序 / 漏了松手事件）：按**取消**收尾。

        选取消而不是"按当前落点提交"：中断发生时幽灵可能已经停在画面外，
        那一下的位置不可信；同一条路径也服务于 ESC，行为保持一致。
        """
        if self._drag_started:
            self._finish_drag(commit=False)
        else:
            self._cancel_drag()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape and self._drag_started:
            self._finish_drag(commit=False)
            event.accept()
            return
        super().keyPressEvent(event)

    # -- 房间筛选 ---------------------------------------------------------
    def set_room_filter(self, home: str, room: str) -> None:
        """墙上**只留**一个房间（``room == "*"`` 回全部设备），并回到顶部。

        2026-12-08 用户改的交互：侧栏点房间原来是"把墙滚到那一间"，现在改
        "只显示那一间的设备"。所以这里收的是可见性，别再改回滚动定位——
        那会让"点房间"和"滚下去"变成同一件事，用户又回到几十台里找卡的状态。

        ``home`` 只做校验：墙只画当前家庭的分区，点的是别的家庭时什么都不做
        （切家庭由主窗口负责重建，重建后筛选自己回到 ``"*"``）。
        """
        room = room or "*"
        if home and self._home and home != self._home:
            return
        self._room_filter = room
        self._apply_room_filter()
        self.verticalScrollBar().setValue(0)

    def room_filter(self) -> str:
        """当前筛选的房间 id；``"*"`` = 全部设备。"""
        return self._room_filter

    # -- 快捷场景条的收起态（按家庭 + 房间各记一份） ----------------------
    def _scene_collapsed(self) -> bool:
        """当前视图对应的收起态。判据就是"哪个家庭 + 哪个房间筛选"。"""
        return self._store.prefs.is_scene_bar_collapsed(self._home, self._room_filter)

    def _apply_scene_collapsed(self) -> None:
        """把当前视图的收起态套到场景条上（换房间 / 重建后都要调）。"""
        if self.scene_bar is not None:
            self.scene_bar.set_collapsed(self._scene_collapsed())

    def _on_scene_collapsed(self, collapsed: bool) -> None:
        """用户点了场景条标题行：条自己已经改好状态，这里只落盘。"""
        self._store.prefs.set_scene_bar_collapsed(
            self._home, self._room_filter, collapsed,
        )

    def _apply_room_filter(self) -> None:
        """按 ``_room_filter`` 收起 / 放出各分区——**隐藏，不重建**。

        不重建的理由和"只刷一张卡"一样：整墙重建会停掉正在播的摄像头、丢掉
        每张卡的悬停与拖动状态，而切房间只是"看不看得见"。收起的分区里若有
        卡片在播，``_check_active_visible`` 会按"卡片不可见"把它收掉。
        """
        room = self._room_filter
        show_all = room in ("", "*")
        matched = 0
        for section in self._sections:
            keep = show_all or section.view.room == room
            if keep:
                matched += 1
            section.setVisible(keep)
        if not show_all and not matched:
            # 目标房间已经不在了（房间被删 / id 对不上）：退回全部，别留一屏空白
            self._room_filter = "*"
            for section in self._sections:
                section.setVisible(True)
        # 场景条不跟着分区收起：它是全屋的入口，每个视图各记一份收起态，
        # 换房间时按新房间的记录重套（"全部设备"点开的那次，收在客厅也要开着）
        self._apply_scene_collapsed()
        self._relayout()
        self._check_active_visible()

    def set_home(self, home: str) -> None:
        changed = home != self._home
        self._home = home
        if changed:
            # 换家庭 = 换一批房间：旧筛选 id 在这里毫无意义（主窗口随后也会把
            # 侧栏高亮回"全部设备"），继续用只会筛出一面空墙。
            self._room_filter = "*"
        self.build()
        if changed:
            self.verticalScrollBar().setValue(0)

    def home(self) -> str:
        return self._home

    def set_palette(self, palette: theme.Palette) -> None:
        self._p = palette
        if self.scene_bar is not None:
            self.scene_bar.set_palette(palette)
        # body 里的滑条是真实子控件，不会跟着外壳的重绘换色
        for card in self._cards.values():
            card.set_palette(palette)
        # 分区标题 / 房间小标题同样是自绘的
        for section in self._sections:
            section.set_palette(palette)

    def rebuild_palette(self, palette: theme.Palette) -> None:
        """切主题：卡片是自绘的，换色最省事的方式是整墙重建一次。"""
        self.set_palette(palette)
        if self._cards:
            self.build()


__all__ = ["DragGhost", "WallView", "rounded_shot"]
