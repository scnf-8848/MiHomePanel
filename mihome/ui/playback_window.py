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
import time
import weakref
from datetime import date, datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import applog
from ..core.camera import CameraError, RecordSegment, retryable
from ..core.camera import shared as camera_service
from . import theme
from .camera_view import CameraView
from .chrome import TitleBar, WindowFrame
from .wheel_guard import SafeSlider

#: 节点 payload 的类型标记
SEG_ROLE = int(Qt.ItemDataRole.UserRole)

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

#: 可展开节点的箭头。不用 Qt 自带的 branch 指示器：它在这个样式表下画不出来
#: （`QTreeWidget::item` 设了 padding，分支区被挤到可视区外，看着有个空控件但
#: 点不到），所以自己用字符画一支、整行都能点（2026-12-02 真机反馈）。
_ARROW_OPEN = "▾"
_ARROW_SHUT = "▸"

_OPEN: list[weakref.ReferenceType[PlaybackWindow]] = []

try:  # 回放窗口的 parent 是详情页，详情页 deleteLater 会把它连坐销毁
    from shiboken6 import isValid as _cpp_alive
except ImportError:  # pragma: no cover - 正常安装一定有
    def _cpp_alive(obj: object) -> bool:
        return True


def close_all_playbacks() -> None:
    """主窗口退出时把所有回放窗口一起收掉。

    这里必须判 C++ 侧是否还活着：窗口的 parent 是详情页，关掉详情页时 Qt 会把
    子窗口一起销毁，而 Python 这边的 wrapper 和 ``_OPEN`` 里的 weakref 都还在
    （``ref()`` 不返回 None），直接 ``close()`` 会抛
    ``Internal C++ object (PlaybackWindow) already deleted``——它在
    ``MainWindow.closeEvent`` 里被调用，于是**点 X 关不掉程序**（2026-12-02 真机）。
    """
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
        except RuntimeError:  # 判活与关闭之间又被销毁了
            pass


def _hhmmss(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


class PlaybackWindow(QWidget):
    """一台摄像头的录像回放窗口。"""

    closed = Signal()
    #: 后台读索引回来：(token, 段列表 | None, 错误)
    _loaded = Signal(int, object, str)
    #: 后台读索引的进度（重试时说一句"正在重试"）：(token, 文案)
    _note = Signal(int, str)
    #: 后台取址回来：(token, rtsp 地址, 错误)
    _opened = Signal(int, str, str)

    #: 读一次索引最多试几次。远程中继的 UDP 握手和后面 MISS 的 32108 握手都会偶发
    #: 无响应（2026-12-02 真机：失败后手动点一次「重试」通常就过去了），所以这里
    #: 自动重试，而且**每次换一条新 relay**——在坏会话上重试是白等。
    _ATTEMPTS = 3
    #: 每次重试前等多久（秒），按次序取；次数多于表长就沿用最后一个。
    _RETRY_DELAYS = (1.0, 2.0)
    #: 起播失败后自动重铺源再试几次。和读索引同一个道理：go2rtc 在 RTSP 的
    #: DESCRIBE 里同步拨号，拨不通就直接回 404（0.5 秒），而这条路上的两段 UDP
    #: 握手都会偶发无应答。重试时**必须换隧道**（``reset_relay``）：半死的 relay
    #: 上重铺一万次也是同一个 404。
    _OPEN_ATTEMPTS = 2
    #: 起播重试前等多久（秒）。比读索引那档长：设备刚被读索引用过一条 MISS 会话，
    #: 侧释放要几秒，拨号太快会被当成"还有一条在推"直接拒绝。
    _OPEN_DELAYS = (1.5, 3.0)
    #: 读完索引到起回放之间至少隔多久（秒）。**收索引后必须换隧道**（见
    #: ``_load_worker``），换完设备侧那条会话就被 MSG_CLOSE 放掉了，所以这里
    #: 只需要给 go2rtc 的流 DELETE 留一点点时间，不再需要原来的 1.5 秒。
    _SESSION_SETTLE = 0.4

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
        #: 这一轮起播已经自动重铺源几次（``_play`` 里归零）
        self._open_tries = 0
        #: 这一轮有没有真的出过画面。区分"打不开"和"播着断了"：只有前者才自动重铺源
        self._played_ok = False
        #: 索引读完的时刻（``monotonic``）。见 ``_on_loaded``：设备侧会话还没释放
        self._loaded_at = 0.0
        #: 这一段到底能不能拖动（设备现推的流不一定支持，见 `_verify_seek`）
        self._seek_ok = True
        self._seek_target: int | None = None
        #: 本段在**播放器时间轴**上的起点。热跳不重连，播放器的 position 是从整条
        #: 会话开始算的，所以要减掉这个基线才是"本段播到第几秒"。
        self._seg_base = 0
        self._seek_check = QTimer(self)
        self._seek_check.setSingleShot(True)
        self._seek_check.timeout.connect(self._verify_seek)
        #: 首帧看门狗：点了一段之后到点还没画面，就明说"没出来"并给出重试，
        #: 而不是让加载圈一直转（go2rtc 拨号失败时 RTSP 不会报错）
        self._frame_watch = QTimer(self)
        self._frame_watch.setSingleShot(True)
        self._frame_watch.timeout.connect(self._on_frame_timeout)
        _OPEN.append(weakref.ref(self))
        self._loaded.connect(self._on_loaded)
        self._note.connect(self._on_note)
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
        # 自己画箭头、整行可点：Qt 自带的 branch 指示器在这套样式表下看不见也点
        # 不到（2026-12-02 用户报「最左侧似乎有个控件但看不到也交互不了」）。
        self._tree.setRootIsDecorated(False)
        self._tree.setExpandsOnDoubleClick(False)
        self._tree.setMinimumWidth(268)
        self._tree.setMaximumWidth(360)
        self._tree.setAnimated(True)
        self._tree.setStyleSheet(
            f"QTreeWidget{{background:{palette.card};border:1px solid {palette.border};"
            f"border-radius:10px;color:{palette.text};outline:0;padding:4px;}}"
            f"QTreeWidget::item{{padding:5px 6px;border-radius:6px;}}"
            f"QTreeWidget::item:hover{{background:{palette.card_hover};}}"
            f"QTreeWidget::item:selected{{background:{palette.accent_soft};color:{palette.text};}}"
            # 把 Qt 自带的 branch 指示器彻底关掉：`item` 上设了 padding 和背景，
            # 它会盖住分支区，箭头看不见、只剩一块能点但不响应的空档。层级用
            # 文字箭头表示、整行点击展开（见 `_on_item_clicked`）。
            "QTreeView::branch{background:transparent;border:none;image:none;}"
        )
        self._tree.itemClicked.connect(self._on_item_clicked)
        self._tree.itemExpanded.connect(self._on_expanded)
        self._tree.itemExpanded.connect(lambda item: self._set_arrow(item, True))
        self._tree.itemCollapsed.connect(lambda item: self._set_arrow(item, False))
        body.addWidget(self._tree, 0)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self._status = QLabel("正在读取录像列表…", self)
        self._status.setStyleSheet(f"color:{palette.text_soft};font-size:12px;")
        head.addWidget(self._status, 1)
        self._retry = QPushButton("重试", self)
        self._retry.setCursor(Qt.PointingHandCursor)
        self._retry.setStyleSheet(
            f"QPushButton{{background:{palette.card_hover};color:{palette.text};"
            f"border:1px solid {palette.border};border-radius:6px;"
            "padding:2px 10px;font-size:12px;}"
            f"QPushButton:hover{{background:{palette.accent_soft};}}"
        )
        self._retry.clicked.connect(self._on_retry)
        self._retry.hide()
        head.addWidget(self._retry, 0)
        right.addLayout(head)
        self._view = CameraView(palette, accent or palette.accent, self)
        # 详情页里这个控件是固定 220 高的（一屏要塞很多行）；独立窗口要它撑满，
        # 不然画面只占下半截、上面留一大片空白。
        self._view.set_stage_mode(True)
        self._view.set_contain_fit(True)
        self._view.setMinimumSize(540, 300)
        # 首帧前的自动重连交给本窗口（``_reopen``）：那边要换隧道重铺源，
        # 而 CameraView 的重连只是又 setSource 一次同一个网址——go2rtc 的
        # producer 已经死了，重连只会再吃一个 404。
        self._view.set_auto_reconnect(0)
        self._view.finished.connect(self._on_finished)
        self._view.progress.connect(self._on_progress)
        self._view.state_changed.connect(self._on_view_state)
        right.addWidget(self._view, 1)
        right.addWidget(self._make_progress_row(), 0)
        body.addLayout(right, 1)

        box.addLayout(body, 1)
        self.reload()

    # -- 进度 ------------------------------------------------------------
    def _make_progress_row(self) -> QWidget:
        """画面下方一行：进度条 + 「00:12 / 01:00」。

        只给回放用。直播那条时长为 -1（没有终点），这一行就整块藏着——不画一根
        永远满格的假进度条。
        """
        host = QWidget(self)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        p = self._p
        self._prog = SafeSlider(Qt.Horizontal, host)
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
        self._prog.sliderReleased.connect(self._on_seek_released)
        row.addWidget(self._prog, 1)
        self._time = QLabel("--:--", host)
        self._time.setStyleSheet(f"color:{p.text_soft};font-size:12px;")
        self._time.setMinimumWidth(92)
        self._time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._time, 0)
        self._prog_row = host
        host.hide()
        return host

    @staticmethod
    def _clock(ms: int) -> str:
        seconds = max(0, int(ms) // 1000)
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def _seg_total(self) -> int:
        """本段总长（毫秒）。用索引里的时长，不用播放器的 duration()——RTSP 直播
        流的 duration 是 -1，拿它画进度条只会永远不显示。"""
        seg = self._current
        return int(seg.duration * 1000) if seg is not None else 0

    def _elapsed(self) -> int:
        """本段已经播到第几毫秒（热跳后减去基线，钳在 0..总长）。"""
        total = self._seg_total()
        if total <= 0:
            return 0
        return max(0, min(total, self._view.position() - self._seg_base))

    def _on_progress(self, _pos: int, _dur: int) -> None:
        if self._closing:
            return
        total = self._seg_total()
        if total <= 0:
            self._prog_row.hide()
            return
        if not self._prog_row.isVisible():
            self._prog_row.show()
        self._prog.setMaximum(total)
        self._prog.setEnabled(self._seek_ok)
        if self._prog.isSliderDown():
            # 用户正按着：别把他的手指位置抢回去，只更新时间
            self._time.setText(f"{self._clock(self._prog.value())} / {self._clock(total)}")
            return
        elapsed = self._elapsed()
        self._prog.setValue(elapsed)
        self._time.setText(f"{self._clock(elapsed)} / {self._clock(total)}")

    def _on_seek_released(self) -> None:
        """松手：换算成播放器时间轴上的位置再 seek，1.2 秒后核对有没有跳过去。"""
        target = int(self._prog.value())
        self._seek_target = target
        self._view.seek(self._seg_base + target)
        self._status.setText(f"跳到 {self._clock(target)}…")
        self._seek_check.start(1200)

    def _verify_seek(self) -> None:
        """RTSP 回放是设备**现推**的流，不保证能 seek。

        没有"能不能 seek"的接口可问，只能看结果：松手后位置没到目标附近，就判定
        这一段不支持拖动，把进度条改成只读并说清怎么办——比留一根拖了没反应的条
        诚实。
        """
        target = self._seek_target
        self._seek_target = None
        if target is None or self._closing or not self._seek_ok:
            return
        if abs(self._elapsed() - target) <= 2500:
            return
        self._seek_ok = False
        self._prog.setEnabled(False)
        self._status.setText("这一段不支持拖动，用左侧列表换段更快")

    # -- 列表 ------------------------------------------------------------
    def reload(self) -> None:
        """重新读一次索引（整张卡 0.75 秒，不需要分页）。"""
        # 正在放的时候重读：读索引要求这一路是直播源，`prepare_index` 会把源换
        # 回去，播放器随即收到断流。与其让它自己报错，不如先停回空态。
        if self._view.state in (CameraView.PLAYING, CameraView.LOADING, CameraView.PAUSED):
            self._view.stop()
        self._tree.clear()
        self._records = []
        self._by_day = {}
        self._retry.hide()
        self._reset_progress()
        self._status.setText("正在读取录像列表…")
        self._load_token += 1
        threading.Thread(target=self._load_worker, args=(self._load_token,), daemon=True).start()

    def _load_worker(self, token: int) -> None:
        """后台读索引，**失败自动重试**。

        远程只此一条路，而这条路上的两段 UDP 握手都会偶发无响应：relay 发现
        阶段回一句「远程中继没有响应」，MISS 的 32108 握手则抛 Go 的
        ``read udp [::]:65126: i/o timeout``。两者的共同点是"再试一次就好了"
        （2026-12-02 真机：用户得反复点「重试」才成功），所以这里替用户点。

        每次重试前先 ``release(did)``：上一轮的 relay 可能只是半死（握手完成、
        上游已经不通），在它上面重试只会再超时一次。
        """
        service = camera_service()
        last = ""
        tries = 0
        while tries < self._ATTEMPTS:
            if self._closing or token != self._load_token:
                return
            if tries:
                delay = self._RETRY_DELAYS[min(tries - 1, len(self._RETRY_DELAYS) - 1)]
                self._note.emit(token, f"没连上，正在重试（{tries + 1}/{self._ATTEMPTS}）…")
                time.sleep(delay)
                if self._closing or token != self._load_token:
                    return
                try:
                    # 要的是**新**隧道：release() 只挂闲置 TTL，半死的会话会被复用
                    service.reset_relay(self._did)
                except Exception:  # noqa: BLE001 - 清理失败不该拦住重试
                    pass
            tries += 1
            try:
                # 光确保进程在跑不够：流本身可能已经不在了（关详情页画面时
                # ``playbacks().release()`` 走远程会连 relay 一起关、顺手删掉这条流），
                # 那样 go2rtc 只会回一句 "unknown stream: cam_<did>"。读索引要求流在、
                # 而且源是 ``xiaomi://``，所以先按节点把它重新铺回去（只登记、不取流）。
                service.prepare_index(self._client, self._node)
                records = service.records(self._did)
            except CameraError as exc:
                last = str(exc)
                if not retryable(exc):
                    break
                continue
            except Exception as exc:  # noqa: BLE001 - 线程里不能把异常吞掉不报
                last = f"{type(exc).__name__}: {exc}"
                continue
            # 读完索引**必须换一条新隧道**（2026-12-02 深夜实测）：
            # 读索引用的是 relay 上的一条 UDP 会话，而 relay 只有一个"回给谁"的
            # 槽位（记住最后说话的那个 127.0.0.1 端口），补丁里的 ``Records``
            # 结束又只关 socket、不发 MSG_CLOSE。于是紧接着起回放时，go2rtc 的
            # producer 拨号永远等不到回包——RTSP 连 DESCRIBE 都不返回，Qt 只能
            # 在 30 秒后报 ``Invalid data found``。实测同一段录像：
            #   复用读索引那条隧道 → DESCRIBE 15.00 s 超时
            #   reset_relay 换新隧道 → DESCRIBE 0.78 s 返回 200 OK
            # 换隧道顺手给 relay 发 MSG_CLOSE，设备那边才真的把会话放掉。
            try:
                service.reset_relay(self._did)
            except Exception:  # noqa: BLE001 - 换隧道失败也要把列表交出去
                pass
            self._loaded.emit(token, records, "")
            return
        if tries > 1:
            last = f"{last}（已自动重试 {tries} 次）"
        self._loaded.emit(token, None, last)

    def _on_note(self, token: int, text: str) -> None:
        if self._closing or token != self._load_token:
            return
        self._status.setText(text)

    def _on_loaded(self, token: int, records: object, error: str) -> None:
        if self._closing or token != self._load_token:
            return
        if error:
            self._status.setText(f"读取失败：{error}")
            self._retry.show()
            return
        self._retry.hide()
        items = records if isinstance(records, list) else []
        self._records = items
        # 读完索引的那一刻，设备上还留着一条刚用过的 MISS 会话：补丁里的
        # ``Records`` 结束只 ``client.Close()``（关 socket），**不发 MSG_CLOSE**
        # （cs2 的 ``msgClose`` 只被接收、从不主动发），设备要靠自己超时才释放。
        # 马上拨 0x10d 起回放会被当成"还有一条在推"直接拒——真机表现就是
        # 列表出来了、点第一段一直转圈。这里记个时间戳，``_play`` 据它补一个
        # 最短间隔，别去撞那个窗口。
        self._loaded_at = time.monotonic()
        if not items:
            self._status.setText("没有找到录像（确认存储卡已插好、有录像）")
            return
        for seg in items:
            day = datetime.fromtimestamp(seg.start).date()
            self._by_day.setdefault(day, []).append(seg)

        for day in sorted(self._by_day, reverse=True):
            segs = self._by_day[day]
            label = (f"{day.month:02d}月{day.day:02d}日 {_WEEKDAYS[day.weekday()]}"
                     f"   {len(segs)} 段")
            top = QTreeWidgetItem([f"{_ARROW_SHUT}  {label}"])
            top.setData(0, SEG_ROLE, self._make_payload("day", day, label))
            top.setToolTip(0, "点击展开／收起这一天")
            self._tree.addTopLevelItem(top)
        self._status.setText(f"{len(items)} 段录像 · 点任意一段开始播放")

    @staticmethod
    def _make_payload(kind: str, value: Any, label: str = "") -> dict[str, Any]:
        return {"kind": kind, "value": value, "label": label}

    @staticmethod
    def _set_arrow(item: QTreeWidgetItem, opened: bool) -> None:
        """把「展开/收起」的箭头画在行首（payload 里存了不带箭头的原文）。"""
        payload = item.data(0, SEG_ROLE) or {}
        label = payload.get("label")
        if not label:
            return  # 分钟段没有 label：它不可展开，行首不留空位
        item.setText(0, f"{_ARROW_OPEN if opened else _ARROW_SHUT}  {label}")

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
            label = f"{hour:02d} 时   {len(segs)} 段"
            child = QTreeWidgetItem([f"{_ARROW_SHUT}  {label}"])
            child.setData(0, SEG_ROLE, self._make_payload("hour", (day, hour), label))
            child.setToolTip(0, "点击展开／收起这个小时")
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
        """点分钟段 = 播它；点天/小时行 = 展开或收起（没有分支箭头可点，整行就是
        开关）。"""
        payload = item.data(0, SEG_ROLE) or {}
        kind = payload.get("kind")
        if kind == "seg":
            self._play(payload["value"])
        elif kind in ("day", "hour"):
            item.setExpanded(not item.isExpanded())

    # -- 播放 ------------------------------------------------------------
    def _play(self, seg: RecordSegment) -> None:
        if self._closing:
            return
        self._current = seg
        self._open_tries = 0
        self._played_ok = False
        self._reset_progress()
        self._retry.hide()
        self._status.setText(f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒")
        # 已经在放回放（不管是 PLAYING 还是卡在 LOADING / 出错）：让 producer 原地
        # 换段，别 DELETE+PUT 重起一条。重起等于新开一条 MISS 会话，而设备同一时刻
        # 只认一条 —— 新的一条就一直在初连上等到超时，真机上表现成"一直在加载"。
        service = camera_service()
        if (
            self._view.state in (CameraView.PLAYING, CameraView.LOADING, CameraView.PAUSED)
            or service.is_playback(self._did)
        ):
            base = self._view.position()
            if service.jump_playback(self._did, seg.start, seg.duration):
                self._seg_base = base
                # **别在这里置 ``_played_ok``**：热跳只是"换段请求被受理"，
                # 画面还没出来。置了的话首帧看门狗超时后就不再自动重铺源了。
                self._arm_watch(15000)
                return
        self._open_tries = 0
        # 刚读完索引就点：设备上那条会话还没释放（见 ``_on_loaded``），等一会儿
        # 再拨，比拨失败再重试快——重试一次要 1.5 秒起，而且中间界面写着"没连上"。
        wait = self._SESSION_SETTLE - (time.monotonic() - self._loaded_at)
        if wait > 0 and self._view.state not in (
            CameraView.PLAYING,
            CameraView.PAUSED,
            CameraView.LOADING,
        ):
            self._status.setText(f"{_hhmmss(seg.start)} 正在打开…")
            self._arm_watch(30000 + int(wait * 1000))
            QTimer.singleShot(int(wait * 1000), lambda s=seg: self._reopen(s))
        else:
            self._reopen(seg)

    def _reopen(self, seg: RecordSegment, *, fresh: bool = False) -> None:
        """铺源 + 打开这一段（``_play`` 起播和起播重试都走这里）。

        ``fresh`` = 先换一条新隧道再铺源（起播重试）。换隧道要拿取流服务锁，
        所以**只能在这个后台线程里做**——主线程上等这把锁就是卡死（它可能正被
        上一次的 relay 握手占着）。
        """
        self._token += 1
        token = self._token
        self._status.setText(f"{_hhmmss(seg.start)} 正在打开…")
        # 取流这一段（relay 握手 + 拨号）本身就要几秒，给宽一点再看门狗
        self._arm_watch(30000)
        threading.Thread(
            target=self._open_worker, args=(token, seg, fresh), daemon=True
        ).start()

    def _retry_open(self) -> None:
        """起播失败后自动重来：**换隧道 + 重铺源**，不是在同一个死地址上重连。

        go2rtc 的 RTSP 在 DESCRIBE 里同步拨号，拨不通就回 404；而 relay 那条
        UDP 隧道是"握手成功、上游已断"的半死状态也能骗过 ``usable`` 检查的。
        所以每次重试先 ``reset_relay``，再让 ``open()`` 重新 PUT 一条回放源。
        """
        seg = self._current
        if self._closing or seg is None:
            return
        if self._open_tries >= self._OPEN_ATTEMPTS:
            self._give_up(seg)
            return
        self._open_tries += 1
        delay = self._OPEN_DELAYS[min(self._open_tries - 1, len(self._OPEN_DELAYS) - 1)]
        self._status.setText(
            f"没连上，正在重试（{self._open_tries + 1}/{self._OPEN_ATTEMPTS + 1}）…"
        )
        self._arm_watch(20000)
        QTimer.singleShot(int(delay * 1000), self._retry_reopen)

    def _retry_reopen(self) -> None:
        """重试的延时到了：换隧道重铺源（``_current`` 可能已被换段 / 关窗清掉）。"""
        if self._closing or self._current is None:
            return
        self._reopen(self._current, fresh=True)

    def _give_up(self, seg: RecordSegment) -> None:
        """自动重试用完了：说清原因（go2rtc 侧原话翻译过），并露出重试按钮。"""
        self._frame_watch.stop()
        reason = ""
        tail = ""
        try:
            service = camera_service()
            reason = service.last_stream_error(self._did)
            tail = service.tail_go2rtc(8)
        except Exception:  # noqa: BLE001 - 问不到原因不该再抛一次
            reason = ""
        if not reason:
            reason = (self._view.toolTip() or "").strip()
        # 写一行到 camera.log：用户只报"看不了"时，这句话 + go2rtc 尾部就是
        # 唯一能定位到"哪一步断"的证据（界面上那几个字永远是 FFmpeg 的套话）。
        applog.log(
            "camera",
            f"回放打不开 start={_hhmmss(seg.start)} 原因={reason or '(没说)'} "
            f"go2rtc={tail or '(空)'}",
        )
        if reason:
            self._status.setText(f"画面没出来（{reason}）")
        else:
            self._status.setText("画面没出来，点右侧重试")
        self._retry.show()

    # -- 首帧看门狗 ------------------------------------------------------
    def _arm_watch(self, timeout_ms: int) -> None:
        self._frame_watch.start(timeout_ms)

    def _on_frame_timeout(self) -> None:
        """到点还没出画面就说清楚，别让那圈加载转一辈子。

        以前这里什么都不做：go2rtc 的 producer 拨号失败时 RTSP 也不会报错，播放器
        就永远停在"正在重新连接"，用户看到的是一圈永动的转圈（2026-12-02 真机）。
        """
        if self._closing or self._current is None:
            return
        if self._view.state == CameraView.PLAYING:
            return
        # 从没出过画面：多半是 producer 的 Dial 挂在一条脏隧道上——go2rtc 在
        # ``Stream.AddConsumer`` 里**同步**拨号且不设超时，拨不通就一路挂到
        # 客户端放弃（2026-12-02 实测：15 秒都等不到 DESCRIBE 的响应）。这种情况
        # 换隧道重铺源才救得回来，让用户点重试只是把同一件事再手动做一次。
        if not self._played_ok and self._open_tries < self._OPEN_ATTEMPTS:
            self._retry_open()
            return
        reason = camera_service().last_stream_error(self._did)
        if not reason:
            reason = (self._view.toolTip() or "").strip()
        if reason:
            self._status.setText(f"画面没出来（{reason}）")
        else:
            self._status.setText("画面没出来，点右侧重试")
        self._retry.show()

    def _on_view_state(self, state: str) -> None:
        """播放器状态跟着走：状态行不能停在"正在打开…"（真机上会一直挂着）。"""
        if self._closing or self._current is None:
            return
        if state in (CameraView.PLAYING, CameraView.PAUSED):
            self._frame_watch.stop()
            self._retry.hide()
            self._played_ok = True
            seg = self._current
            self._status.setText(
                f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒"
            )
        elif state == CameraView.ERROR:
            self._frame_watch.stop()
            # 从没出过画面 = 这一路根本没打开（多半是 go2rtc 拨号失败），
            # 自动换隧道重铺源再试；已经播过再断是另一回事，交给用户点重试。
            if not self._played_ok and self._open_tries < self._OPEN_ATTEMPTS:
                self._retry_open()
                return
            self._give_up(self._current)

    def _on_retry(self) -> None:
        """重试按钮：列表没读出来就重读，某一段没播出来就重播那一段。"""
        seg = self._current
        if seg is not None and self._records:
            self._play(seg)
        else:
            self.reload()

    def _reset_progress(self) -> None:
        """换段时把进度条归零（新会话从 0 开始，热跳的基线在 `_play` 里再补）。"""
        self._seg_base = 0
        self._seek_ok = True
        self._seek_target = None
        self._seek_check.stop()
        self._prog.setValue(0)
        self._prog.setEnabled(False)
        self._prog_row.hide()
        self._time.setText("--:--")

    def _open_worker(self, token: int, seg: RecordSegment, fresh: bool = False) -> None:
        service = camera_service()
        if fresh:
            # 换隧道必须在后台做（要拿取流服务锁）。半死的 relay 上重铺一万次
            # 也是同一个 404，所以先把它关掉——close 会顺手给 relay 发 MSG_CLOSE。
            try:
                service.reset_relay(self._did)
            except Exception:  # noqa: BLE001 - 清理失败不该拦住重试
                pass
        try:
            url = service.open(
                self._client,
                self._node,
                playback=(seg.start, seg.duration),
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
            # 铺源这一步就失败了（relay 建不起来 / 云端不给票）：换隧道还能救的
            # 才重试，缺组件、离线这类重试只是让人多等（见 camera.retryable）。
            seg = self._current
            if (
                seg is not None
                and self._open_tries < self._OPEN_ATTEMPTS
                and self._can_retry_open(error)
            ):
                self._retry_open()
                return
            self._frame_watch.stop()
            self._status.setText(f"打开失败：{error}")
            self._retry.show()
            return
        self._view.play(url)
        # 地址到手之后剩下的就是拨号 + 等 GOP：这一段照样会给超时，重新起表
        self._arm_watch(15000)

    @staticmethod
    def _can_retry_open(text: str) -> bool:
        """这种失败换条隧道重来有没有意义。

        离线 / 缺组件 / 凭据不全 / 不是摄像头重试一万次也是同一句话，只会让人
        多等半分钟；剩下那些（relay、握手、未知流）都是"再试一次就好了"。
        """
        low = (text or "").lower()
        return not any(
            mark in low
            for mark in ("离线", "组件", "凭据", "不是摄像头", "缺少设备")
        )

    def _on_finished(self) -> None:
        """段尾（设备按 autoswitchtolive=0 停推）——不自动播下一段。"""
        if self._closing:
            return
        self._frame_watch.stop()
        seg = self._current
        if seg is not None:
            self._status.setText(f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · 已播完")
        else:
            self._status.setText("本段已播完")
        # 播到段尾：进度条推到满格（设备停推后 position 不一定再变）
        total = self._seg_total()
        if total > 0:
            self._prog_row.show()
            self._prog.setMaximum(total)
            self._prog.setValue(total)
            self._time.setText(f"{self._clock(total)} / {self._clock(total)}")

    # -- 收尾 ------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._token += 1
        self._load_token += 1
        self._frame_watch.stop()
        try:
            self._view.stop()
            self._view.release_player()
        except RuntimeError:
            pass
        if self._did:
            # **绝不能在这里同步调 ``set_live``**：它要拿取流服务锁，而此刻后台的
            # ``_open_worker`` 很可能正握着那把锁做 relay 握手（正常 2–4 秒，不通
            # 时 20 秒）。在 ``closeEvent`` 里等锁 = 主线程冻结，窗口关不掉、整个
            # 程序像死机（2026-12-02 真机：列表加载中点关闭直接卡死，最后只能杀
            # 进程）。丢给后台线程，关闭路径上一步都不等。
            threading.Thread(
                target=self._restore_live, args=(self._did,), daemon=True
            ).start()
        super().closeEvent(event)
        self.closed.emit()

    @staticmethod
    def _restore_live(did: str) -> None:
        """把这一路换回直播源（后台线程；失败也不影响退出）。"""
        try:
            # 换回直播源：流名不变、观看位不变，下次进详情页直接能用。
            camera_service().set_live(did)
        except Exception:  # noqa: BLE001 - 关窗收尾失败不该拦住退出
            pass
