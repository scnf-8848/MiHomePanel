# SPDX-License-Identifier: GPL-3.0-or-later
"""门锁云事件录像的独立窗口（2026-12-16）。

左侧按天分组列云端事件（新→旧），右侧一个 :class:`CameraView` 播下载解密后的
本地 mp4 分片。和摄像头的存储卡回放（``PlaybackWindow``）完全不同：

* **不占观看位、不动 go2rtc / relay**：云录像走纯 HTTP（``core/cloud_events.py``），
  和实时取流是两条独立的路；打开这个窗口不会掐掉详情页正在看的实时画面。
* 一条事件在云端是若干**独立 fMP4 分片**（每段 3–4 秒，各自的 ``tfdt`` 从 0 开始），
  解密后先按 box 重新封装成一个连续 ``merged.mp4``（``core/fmp4_merge.py``）再播，
  不再逐段切文件、没有段间闪烁；结构不兼容时退回按段存文件自动连播。
* 临时文件放 ``<data>/cache/lock_clips/``，换事件 / 关窗即清（含门外画面，
  不长期留在盘上）。
"""

from __future__ import annotations

import shutil
import threading
import time
import weakref
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import paths
from ..core.cloud_events import CloudError, CloudEvent, CloudEvents
from ..core.fmp4_merge import merge_fragments
from . import theme
from .camera_view import CameraView
from .chrome import TitleBar, WindowFrame

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_PLACEHOLDER_TEXT = "在左侧选择一条事件录像播放"

try:  # 窗口的 parent 是详情页，详情页销毁会把它连坐；判活理由同 playback_window
    from shiboken6 import isValid as _cpp_alive
except ImportError:  # pragma: no cover - 正常安装一定有
    def _cpp_alive(obj: object) -> bool:
        return True


_OPEN: list[weakref.ReferenceType[CloudPlaybackWindow]] = []


def close_all_cloud_playbacks() -> None:
    """退出程序 / 最小化收会话时把所有云回放窗口一起关掉。"""
    alive = []
    for ref in list(_OPEN):
        window = ref()
        if window is None or not _cpp_alive(window):
            continue
        alive.append(window)
    _OPEN[:] = [weakref.ref(w) for w in alive]
    for window in alive:
        try:
            window.close()
        except RuntimeError:
            pass


def _mmss(ms: int) -> str:
    sec = max(0, int(ms) // 1000)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _day_label(day: str) -> str:
    try:
        date = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return day
    return f"{day[5:]} {_WEEKDAYS[date.weekday()]}"


def _prepare_clip_files(files: list[Path], clip_dir: Path) -> list[Path]:
    """多段分片合并成一个连续 mp4；合并失败 / 单段时原样返回分片列表。"""
    if len(files) <= 1:
        return files
    try:
        clip_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    merged = merge_fragments(files, clip_dir / "merged.mp4")
    if merged is None:
        return files
    for old in files:
        try:
            old.unlink()
        except OSError:
            pass
    return [merged]

class CloudPlaybackWindow(QWidget):
    """一台门锁的云端事件录像窗口。"""

    closed = Signal()
    #: 后台拉列表回来：(token, 事件表 | None, 错误)
    _listed = Signal(int, object, str)
    #: 后台下载分片回来：(token, 文件路径表 | None, 错误)
    _clipped = Signal(int, object, str)
    #: 下载进度：(token, 已完成段数, 总段数)
    _clip_progress = Signal(int, int, int)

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
        self._node = node
        self._p = palette
        self._did = str(getattr(node, "did", "") or "")
        self._model = str(getattr(node, "model", "") or "")
        self._name = str(getattr(node, "name", "") or "门锁")
        self._client = client
        self._events_client: CloudEvents | None = None
        self._events: list[CloudEvent] = []
        self._clip_files: list[Path] = []
        self._seg = 0
        self._last_event: CloudEvent | None = None
        self._clip_dir: Path | None = None
        self._list_token = 0
        self._clip_token = 0
        self._seeking = False
        self._closed = False
        self._listed.connect(self._on_listed)
        self._clipped.connect(self._on_clipped)
        self._clip_progress.connect(self._on_clip_progress)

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
            subtitle="云端事件录像 · 保留约 3 天",
            buttons=("close",),
            variant="dialog",
        )
        box.addWidget(self._title)

        body = QHBoxLayout()
        body.setContentsMargins(12, 10, 12, 12)
        body.setSpacing(12)

        # 左：天 → 事件 两级列表（数据少，一次建完；样式与存储卡回放窗口一致）
        self._tree = QTreeWidget(self)
        self._tree.setHeaderHidden(True)
        self._tree.setIndentation(14)
        self._tree.setUniformRowHeights(True)
        self._tree.setRootIsDecorated(False)
        self._tree.setExpandsOnDoubleClick(False)
        self._tree.setStyleSheet(
            f"QTreeWidget{{background:{palette.card};border:1px solid {palette.border};"
            f"border-radius:10px;color:{palette.text};outline:0;padding:4px;}}"
            f"QTreeWidget::item{{padding:5px 6px;border-radius:6px;}}"
            f"QTreeWidget::item:hover{{background:{palette.card_hover};}}"
            f"QTreeWidget::item:selected{{background:{palette.accent_soft};color:{palette.text};}}"
            "QTreeView::branch{background:transparent;border:none;image:none;}"
        )
        self._tree.itemClicked.connect(self._on_item_clicked)
        self._tree.itemExpanded.connect(lambda item: self._set_arrow(item, True))
        self._tree.itemCollapsed.connect(lambda item: self._set_arrow(item, False))

        self._list_tip_page = QWidget(self)
        tip_box = QVBoxLayout(self._list_tip_page)
        tip_box.setContentsMargins(12, 12, 12, 12)
        tip_box.setSpacing(10)
        tip_box.addStretch(1)
        self._list_tip = QLabel("正在读取云端录像列表…", self._list_tip_page)
        self._list_tip.setAlignment(Qt.AlignCenter)
        self._list_tip.setWordWrap(True)
        self._list_tip.setStyleSheet(f"color:{palette.text_soft};font-size:12px;")
        tip_box.addWidget(self._list_tip, 0)
        self._list_retry = QPushButton("重试", self._list_tip_page)
        self._list_retry.setCursor(Qt.PointingHandCursor)
        self._list_retry.setStyleSheet(
            f"QPushButton{{background:{palette.card_hover};color:{palette.text};"
            f"border:1px solid {palette.border};border-radius:6px;"
            "padding:2px 10px;font-size:12px;}"
            f"QPushButton:hover{{background:{palette.accent_soft};}}"
        )
        self._list_retry.clicked.connect(self.reload)
        self._list_retry.hide()
        tip_box.addWidget(self._list_retry, 0, Qt.AlignHCenter)
        tip_box.addStretch(2)

        self._list_stack = QStackedWidget(self)
        self._list_stack.setMinimumWidth(268)
        self._list_stack.setMaximumWidth(360)
        self._list_stack.addWidget(self._tree)
        self._list_stack.addWidget(self._list_tip_page)
        self._list_stack.setCurrentWidget(self._list_tip_page)
        body.addWidget(self._list_stack, 0)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self._status = QLabel("", self)
        self._status.setStyleSheet(f"color:{palette.text_soft};font-size:12px;")
        head.addWidget(self._status, 1)
        self._refresh_btn = QPushButton("刷新", self)
        self._refresh_btn.setCursor(Qt.PointingHandCursor)
        self._refresh_btn.setStyleSheet(
            f"QPushButton{{background:{palette.card_hover};color:{palette.text};"
            f"border:1px solid {palette.border};border-radius:6px;"
            "padding:2px 10px;font-size:12px;}"
            f"QPushButton:hover{{background:{palette.accent_soft};}}"
        )
        self._refresh_btn.clicked.connect(self.reload)
        head.addWidget(self._refresh_btn, 0)
        right.addLayout(head)

        self._view = CameraView(palette, accent or palette.accent, self, allow_popout=False)
        self._view.set_stage_mode(True)
        self._view.set_contain_fit(True)
        self._view.setMinimumSize(540, 300)
        # 本地文件不走 go2rtc 的重连逻辑；也没有"占观看位"这回事，暂停不释放
        self._view.set_auto_reconnect(0)
        self._view.set_idle_release(None)
        self._view.finished.connect(self._on_view_finished)
        self._view.progress.connect(self._on_view_progress)
        self._view.state_changed.connect(self._on_view_state)
        self._view.play_requested.connect(self._on_play_requested)

        self._placeholder = QLabel(_PLACEHOLDER_TEXT, self)
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._placeholder.setStyleSheet(
            f"QLabel{{background:{self._view.video_bg};color:#B9C0CC;"
            f"border:1px solid {palette.border};"
            f"border-radius:{theme.RADIUS_SMALL}px;font-size:13px;}}"
        )
        self._stack = QStackedWidget(self)
        self._stack.addWidget(self._placeholder)
        self._stack.addWidget(self._view)
        self._stack.setCurrentWidget(self._placeholder)
        right.addWidget(self._stack, 1)
        right.addWidget(self._make_progress_row(), 0)
        body.addLayout(right, 1)

        box.addLayout(body, 1)
        _OPEN.append(weakref.ref(self))
        self._set_status("正在读取云端录像…")
        self.reload()

    # -- 进度 ------------------------------------------------------------
    def _make_progress_row(self) -> QWidget:
        host = QWidget(self)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        p = self._p
        self._prog = QSlider(Qt.Horizontal, host)
        self._prog.setRange(0, 1000)
        self._prog.setValue(0)
        self._prog.setEnabled(False)
        self._prog.setCursor(Qt.PointingHandCursor)
        self._prog.setFixedHeight(18)
        self._prog.setStyleSheet(
            "QSlider::groove:horizontal{height:4px;border-radius:2px;"
            f"background:{p.border};}}"
            "QSlider::sub-page:horizontal{border-radius:2px;"
            f"background:{p.accent};}}"
            "QSlider::handle:horizontal{width:12px;height:12px;margin:-4px 0;"
            f"border-radius:6px;background:{p.accent};}}"
            "QSlider::handle:horizontal:disabled{"
            f"background:{p.text_soft};}}"
        )
        self._prog.sliderPressed.connect(self._on_slider_pressed)
        self._prog.sliderReleased.connect(self._on_slider_released)
        row.addWidget(self._prog, 1)
        self._time = QLabel("--:-- / --:--", host)
        self._time.setStyleSheet(f"color:{p.text_soft};font-size:12px;")
        self._time.setMinimumWidth(92)
        self._time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._time, 0)
        return host

    def _reset_progress(self) -> None:
        self._prog.setValue(0)
        self._prog.setEnabled(False)
        self._time.setText("--:-- / --:--")

    def _on_slider_pressed(self) -> None:
        self._seeking = True

    def _on_slider_released(self) -> None:
        self._seeking = False
        duration = self._view.duration()
        if duration > 0:
            self._view.seek(int(self._prog.value() * duration / 1000))

    def _on_view_progress(self, pos: int, dur: int) -> None:
        if self._seeking:
            return
        if dur <= 0:
            self._prog.setEnabled(False)
            self._time.setText("--:-- / --:--")
            return
        self._prog.setEnabled(True)
        self._prog.setValue(max(0, min(1000, int(pos * 1000 / dur))))
        self._time.setText(f"{_mmss(pos)} / {_mmss(dur)}")

    # -- 列表 ------------------------------------------------------------
    def _event_client(self) -> CloudEvents:
        if self._events_client is None:
            self._events_client = CloudEvents(self._client.raw())
        return self._events_client

    def reload(self) -> None:
        """重新拉云端事件列表（只读）。"""
        self._list_token += 1
        token = self._list_token
        self._list_tip.setText("正在读取云端录像列表…")
        self._list_retry.hide()
        self._list_stack.setCurrentWidget(self._list_tip_page)
        threading.Thread(
            target=self._list_worker,
            args=(token,),
            daemon=True,
            name="mihome-lock-list",
        ).start()

    def _list_worker(self, token: int) -> None:
        try:
            events = self._event_client().list_events(self._did, self._model)
        except CloudError as exc:
            self._listed.emit(token, [], str(exc))
        except Exception as exc:  # noqa: BLE001 - 外部 HTTP，兜底别让窗口崩掉
            self._listed.emit(token, [], f"读取云端录像失败：{exc}")
        else:
            self._listed.emit(token, events, "")

    def _on_listed(self, token: int, events: object, error: str) -> None:
        if self._closed or token != self._list_token:
            return
        if error:
            self._list_tip.setText(error)
            self._list_retry.show()
            self._list_stack.setCurrentWidget(self._list_tip_page)
            self._set_status("读取录像列表失败")
            return
        self._events = list(events) if isinstance(events, list) else []
        self._fill_tree()
        self._list_stack.setCurrentWidget(self._tree)
        if self._events:
            self._set_status(f"共 {len(self._events)} 条事件 · 点左侧任意一条播放")
        else:
            self._list_tip.setText("最近 3 天没有云端事件录像")
            self._list_retry.show()
            self._list_stack.setCurrentWidget(self._list_tip_page)
            self._set_status("最近 3 天没有云端事件录像")

    def _fill_tree(self) -> None:
        self._tree.clear()
        by_day: dict[str, list[tuple[int, CloudEvent]]] = {}
        for index, event in enumerate(self._events):
            by_day.setdefault(event.date_key, []).append((index, event))
        for day, rows in by_day.items():
            text = f"{_day_label(day)}（{len(rows)}）"
            node = QTreeWidgetItem([f"▾ {text}"])
            node.setData(0, Qt.ItemDataRole.UserRole, {"kind": "day", "text": text})
            for index, event in rows:
                label = f"{event.time_text} · {event.label} · {event.duration_text}"
                child = QTreeWidgetItem([label])
                child.setData(
                    0,
                    Qt.ItemDataRole.UserRole,
                    {"kind": "event", "index": index, "text": label},
                )
                node.addChild(child)
            self._tree.addTopLevelItem(node)
            node.setExpanded(True)

    def _set_arrow(self, item: QTreeWidgetItem, opened: bool) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return
        text = str(data.get("text") or "")
        if not text:
            return
        item.setText(0, f"{'▾' if opened else '▸'} {text}")

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return
        if data.get("kind") == "event":
            try:
                index = int(data.get("index", -1))
            except (TypeError, ValueError):
                return
            if 0 <= index < len(self._events):
                self._play_event(self._events[index])
        elif data.get("kind") == "day":
            opened = not item.isExpanded()
            item.setExpanded(opened)
            self._set_arrow(item, opened)

    # -- 下载与播放 -------------------------------------------------------
    def _play_event(self, event: CloudEvent) -> None:
        self._last_event = event
        self._clip_token += 1
        token = self._clip_token
        # 先停播放器再删旧临时目录：Windows 上正在读的文件删不掉
        self._view.stop()
        self._clear_clip()
        self._clip_files = []
        self._seg = 0
        self._reset_progress()
        self._placeholder.setText("正在下载事件录像…")
        self._stack.setCurrentWidget(self._placeholder)
        self._set_status(f"正在下载录像：{event.time_text} · {event.label}…")
        clip_dir = paths.cache_dir() / "lock_clips" / f"{time.time_ns()}-{token}"
        self._clip_dir = clip_dir
        threading.Thread(
            target=self._clip_worker,
            args=(token, event, clip_dir),
            daemon=True,
            name="mihome-lock-clip",
        ).start()

    def _clip_worker(self, token: int, event: CloudEvent, clip_dir: Path) -> None:
        def progress(done: int, total: int) -> None:
            if not self._closed and token == self._clip_token:
                self._clip_progress.emit(token, done, total)

        def cancel() -> bool:
            return self._closed or token != self._clip_token

        try:
            files = self._event_client().fetch_clip(
                self._did,
                self._model,
                event,
                clip_dir,
                progress=progress,
                cancel=cancel,
            )
            if cancel():
                raise CloudError("已取消", "cancelled")
            files = _prepare_clip_files(files, clip_dir)
        except CloudError as exc:
            self._clipped.emit(token, [], str(exc))
        except Exception as exc:  # noqa: BLE001 - 写盘 / 解密异常都给一句人话
            self._clipped.emit(token, [], f"下载录像失败：{exc}")
        else:
            self._clipped.emit(token, files, "")
        finally:
            if cancel():
                shutil.rmtree(clip_dir, ignore_errors=True)

    def _on_clip_progress(self, token: int, done: int, total: int) -> None:
        if self._closed or token != self._clip_token:
            return
        self._set_status(f"正在下载录像（{done}/{total} 段）…")

    def _on_clipped(self, token: int, files: object, error: str) -> None:
        if self._closed or token != self._clip_token:
            return
        if error:
            self._placeholder.setText(error)
            self._stack.setCurrentWidget(self._placeholder)
            self._set_status(error)
            return
        self._clip_files = [Path(p) for p in files] if isinstance(files, list) else []
        if not self._clip_files:
            self._placeholder.setText("没有可播放的录像分片")
            self._stack.setCurrentWidget(self._placeholder)
            self._set_status("没有可播放的录像分片")
            return
        self._seg = 0
        self._play_segment(0)

    def _play_segment(self, index: int) -> None:
        if not (0 <= index < len(self._clip_files)):
            return
        self._seg = index
        self._reset_progress()
        self._stack.setCurrentWidget(self._view)
        self._view.play(self._clip_files[index].as_uri())

    def _playing_text(self) -> str:
        event = self._last_event
        if event is None:
            return ""
        if len(self._clip_files) <= 1:
            # 合并后的整条文件（或本来就一段）：不显示没有意义的「第 1/1 段」
            return f"{event.time_text} · {event.label} · {event.duration_text}"
        total = len(self._clip_files)
        return f"{event.time_text} · {event.label} · 第 {self._seg + 1}/{total} 段"

    def _on_view_state(self, state: str) -> None:
        if self._closed:
            return
        if state == CameraView.LOADING:
            self._set_status("正在加载录像…")
        elif state == CameraView.PLAYING:
            self._set_status(self._playing_text())
        elif state == CameraView.PAUSED:
            self._set_status(f"{self._playing_text()}（已暂停）")
        elif state == CameraView.ERROR:
            self._set_status("播放失败 · 点左侧事件重试")

    def _on_view_finished(self) -> None:
        if self._closed:
            return
        if self._seg + 1 < len(self._clip_files):
            self._play_segment(self._seg + 1)
        else:
            self._set_status(f"{self._playing_text()} · 播放结束")

    def _on_play_requested(self) -> None:
        if self._clip_files:
            self._play_segment(0)
        elif self._last_event is not None:
            self._play_event(self._last_event)

    # -- 收尾 ------------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self._status.setText(text)

    def _clear_clip(self) -> None:
        if self._clip_dir is not None:
            shutil.rmtree(self._clip_dir, ignore_errors=True)
            self._clip_dir = None

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closed:
            self._closed = True
            self._list_token += 1
            self._clip_token += 1
            try:
                self._view.stop()
                self._view.release_player()
            except RuntimeError:
                pass
            self._clear_clip()
            try:
                self.closed.emit()
            except RuntimeError:
                pass
        super().closeEvent(event)


__all__ = ["CloudPlaybackWindow", "close_all_cloud_playbacks"]
