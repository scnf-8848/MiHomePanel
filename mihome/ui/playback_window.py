"""存储卡回放的独立窗口。

左侧「天 → 小时 → 分钟段」三级列表，右侧画面；点一段播一段，**不连播**。
相邻段看完就停，因为最常见的用法是「按小时跳 + 二分逼近」找事件，不是连续看。

三个关键取舍：

* 列表**懒加载**：一天约 1470 段、整张卡 8500+ 段，一次全建会卡几百毫秒。
  只建天节点，展开哪层才建哪层。
* 播放**复用同一个观看位**：回放源和直播源是同一路流（``cam_<did>``），只是
  scheme 换成 ``xiaomipvr``。所以打开回放会掐掉正在看的直播，这是有意的。
* 跳段**走热跳**：已经在播的时候点另一段，直接让 go2rtc 换段（实测 0.46–0.53 秒），
  不重连、不黑屏；只有第一段（还没起流）才走完整取流。
"""

from __future__ import annotations

import threading
import weakref
from datetime import date, datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.camera import CameraError, RecordSegment, shared as camera_service
from . import theme
from .camera_view import CameraView
from .chrome import TitleBar, WindowFrame

#: 节点 payload 的类型标记
SEG_ROLE = int(Qt.ItemDataRole.UserRole)

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_OPEN: list[weakref.ReferenceType[PlaybackWindow]] = []


def close_all_playbacks() -> None:
    """主窗口退出时把所有回放窗口一起收掉。"""
    alive = [w for ref in list(_OPEN) if (w := ref()) is not None]
    _OPEN[:] = [weakref.ref(w) for w in alive]
    for window in alive:
        window.close()


def _hhmmss(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


class PlaybackWindow(QWidget):
    """一台摄像头的录像回放窗口。"""

    closed = Signal()
    #: 后台读索引回来：(token, 段列表 | None, 错误)
    _loaded = Signal(int, object, str)
    #: 后台取址回来：(token, rtsp 地址, 错误)
    _opened = Signal(int, str, str)

    def __init__(
        self,
        client: Any,
        node: Any,
        palette: theme.Palette,
        *,
        accent: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.Window)
        self._client = client
        self._node = node
        self._p = palette
        self._did = str(getattr(node, "did", "") or "")
        self._name = str(getattr(node, "name", "") or "摄像头")
        self._records: list[RecordSegment] = []
        self._by_day: dict[date, list[RecordSegment]] = {}
        self._current: RecordSegment | None = None
        self._load_token = 0
        self._token = 0
        self._closing = False
        _OPEN.append(weakref.ref(self))
        self._loaded.connect(self._on_loaded)
        self._opened.connect(self._on_opened)

        self.setWindowTitle(f"{self._name} · 录像回放")
        self.setMinimumSize(880, 540)
        screen = (parent.screen() if parent is not None else None) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = min(1180, max(880, int(avail.width() * 0.66)))
            height = min(int(avail.height() * 0.86), max(560, int(width * 9 / 16) + 96))
        else:
            width, height = 1080, 640
        self.resize(width, height)
        if parent is not None:
            fg = parent.frameGeometry()
            self.move(fg.center().x() - width // 2, fg.center().y() - height // 2)

        self._frame = WindowFrame(
            self, resizable=True, fill=lambda: palette.bg, border=lambda: palette.border
        )
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)

        self._title = TitleBar(
            f"{self._name} · 录像回放",
            palette,
            subtitle="点左侧任意一段播放",
            buttons=("close",),
            variant="dialog",
        )
        box.addWidget(self._title)

        body = QHBoxLayout()
        body.setContentsMargins(12, 10, 12, 12)
        body.setSpacing(12)

        self._tree = QTreeWidget(self)
        self._tree.setHeaderHidden(True)
        self._tree.setIndentation(14)
        self._tree.setUniformRowHeights(True)
        self._tree.setMinimumWidth(268)
        self._tree.setMaximumWidth(360)
        self._tree.setAnimated(True)
        self._tree.setStyleSheet(
            f"QTreeWidget{{background:{palette.card};border:1px solid {palette.border};"
            f"border-radius:10px;color:{palette.text};outline:0;padding:4px;}}"
            f"QTreeWidget::item{{padding:5px 6px;border-radius:6px;}}"
            f"QTreeWidget::item:hover{{background:{palette.card_hover};}}"
            f"QTreeWidget::item:selected{{background:{palette.accent_soft};color:{palette.text};}}"
        )
        self._tree.itemClicked.connect(self._on_item_clicked)
        self._tree.itemExpanded.connect(self._on_expanded)
        body.addWidget(self._tree, 0)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        self._status = QLabel("正在读取录像列表…", self)
        self._status.setStyleSheet(f"color:{palette.text_soft};font-size:12px;")
        right.addWidget(self._status)
        self._view = CameraView(palette, accent or palette.accent, self)
        # 详情页里这个控件是固定 220 高的（一屏要塞很多行）；独立窗口要它撑满，
        # 不然画面只占下半截、上面留一大片空白。
        self._view.set_stage_mode(True)
        self._view.set_contain_fit(True)
        self._view.setMinimumSize(540, 300)
        self._view.finished.connect(self._on_finished)
        right.addWidget(self._view, 1)
        body.addLayout(right, 1)

        box.addLayout(body, 1)
        self.reload()

    # -- 列表 ------------------------------------------------------------
    def reload(self) -> None:
        """重新读一次索引（整张卡 0.75 秒，不需要分页）。"""
        self._tree.clear()
        self._records = []
        self._by_day = {}
        self._status.setText("正在读取录像列表…")
        self._load_token += 1
        threading.Thread(target=self._load_worker, args=(self._load_token,), daemon=True).start()

    def _load_worker(self, token: int) -> None:
        service = camera_service()
        try:
            self._ensure_runtime(service)
            records = service.records(self._did)
        except CameraError as exc:
            self._loaded.emit(token, None, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 线程里不能把异常吞掉不报
            self._loaded.emit(token, None, f"{type(exc).__name__}: {exc}")
            return
        self._loaded.emit(token, records, "")

    def _ensure_runtime(self, service: Any) -> None:
        """go2rtc 可能还没起来（用户没看过画面就来开回放）。

        先按局域网登记一条源把进程拉起来；设备不在局域网时走远程取一次地址——
        这两步都**不取流**（go2rtc 的 producer 是按需拨号的）。
        """
        if service.epoch:
            return
        if service.prepare(self._client, [self._node]):
            return
        service.open(self._client, self._node, remote=True)

    def _on_loaded(self, token: int, records: object, error: str) -> None:
        if self._closing or token != self._load_token:
            return
        if error:
            self._status.setText(f"读取失败：{error}")
            return
        items = records if isinstance(records, list) else []
        self._records = items
        if not items:
            self._status.setText("没有找到录像（确认存储卡已插好、有录像）")
            return
        for seg in items:
            day = datetime.fromtimestamp(seg.start).date()
            self._by_day.setdefault(day, []).append(seg)

        for day in sorted(self._by_day, reverse=True):
            segs = self._by_day[day]
            top = QTreeWidgetItem([f"{day.month:02d}月{day.day:02d}日 {_WEEKDAYS[day.weekday()]}"
                                   f"   {len(segs)} 段"])
            top.setData(0, SEG_ROLE, self._make_payload("day", day))
            self._tree.addTopLevelItem(top)
        self._status.setText(f"{len(items)} 段录像 · 点任意一段开始播放")

    @staticmethod
    def _make_payload(kind: str, value: Any) -> dict[str, Any]:
        return {"kind": kind, "value": value}

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        if item.childCount():
            return
        payload = item.data(0, SEG_ROLE) or {}
        kind = payload.get("kind")
        if kind == "day":
            self._fill_hours(item, payload["value"])
        elif kind == "hour":
            self._fill_segments(item, payload["value"])

    def _fill_hours(self, item: QTreeWidgetItem, day: date) -> None:
        groups: dict[int, list[RecordSegment]] = {}
        for seg in self._by_day.get(day, []):
            groups.setdefault(datetime.fromtimestamp(seg.start).hour, []).append(seg)
        for hour in sorted(groups, reverse=True):
            segs = groups[hour]
            child = QTreeWidgetItem([f"{hour:02d} 时   {len(segs)} 段"])
            child.setData(0, SEG_ROLE, self._make_payload("hour", (day, hour)))
            item.addChild(child)

    def _fill_segments(self, item: QTreeWidgetItem, key: tuple[date, int]) -> None:
        day, hour = key
        for seg in self._by_day.get(day, []):
            if datetime.fromtimestamp(seg.start).hour != hour:
                continue
            text = f"{_hhmmss(seg.start)}   {seg.duration}s"
            if seg.event:
                text += "   ● 事件"
            child = QTreeWidgetItem([text])
            child.setData(0, SEG_ROLE, self._make_payload("seg", seg))
            item.addChild(child)

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        payload = item.data(0, SEG_ROLE) or {}
        if payload.get("kind") == "seg":
            self._play(payload["value"])

    # -- 播放 ------------------------------------------------------------
    def _play(self, seg: RecordSegment) -> None:
        if self._closing:
            return
        self._current = seg
        self._status.setText(f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒")
        # 已经在播：让它原地换段，不重连、不黑屏。
        if self._view.state in (CameraView.PLAYING, CameraView.LOADING, CameraView.PAUSED):
            if camera_service().jump_playback(self._did, seg.start, seg.duration):
                return
        self._token += 1
        token = self._token
        self._status.setText(f"{_hhmmss(seg.start)} 正在打开…")
        threading.Thread(target=self._open_worker, args=(token, seg), daemon=True).start()

    def _open_worker(self, token: int, seg: RecordSegment) -> None:
        try:
            url = camera_service().open(
                self._client, self._node, playback=(seg.start, seg.duration)
            )
        except CameraError as exc:
            self._opened.emit(token, "", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self._opened.emit(token, "", f"{type(exc).__name__}: {exc}")
            return
        self._opened.emit(token, url, "")

    def _on_opened(self, token: int, url: str, error: str) -> None:
        if self._closing or token != self._token:
            return
        if error:
            self._status.setText(f"打开失败：{error}")
            return
        self._view.play(url)

    def _on_finished(self) -> None:
        """段尾（设备按 autoswitchtolive=0 停推）——不自动播下一段。"""
        if self._closing:
            return
        seg = self._current
        if seg is not None:
            self._status.setText(f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · 已播完")
        else:
            self._status.setText("本段已播完")

    # -- 收尾 ------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._token += 1
        self._load_token += 1
        try:
            self._view.stop()
            self._view.release_player()
        except RuntimeError:
            pass
        if self._did:
            try:
                # 换回直播源：流名不变、观看位不变，下次进详情页直接能用。
                camera_service().set_live(self._did)
            except Exception:  # noqa: BLE001 - 关窗失败不该拦住退出
                pass
        super().closeEvent(event)
        self.closed.emit()
