"""存储卡回放的独立窗口。

左侧「天 → 小时 → 分钟段」三级列表，右侧画面；点一段播一段，**不连播**。
相邻段看完就停，因为最常见的用法是「按小时跳 + 二分逼近」找事件，不是连续看。

三个关键取舍：

* 列表**懒加载**：一天约 1470 段、整张卡 8500+ 段，一次全建会卡几百毫秒。
  只建天节点，展开哪层才建哪层。
* 播放**复用同一个观看位**：回放源和直播源是同一路流（``cam_<did>``），只是
  scheme 换成 ``xiaomipvr``。所以打开回放会掐掉正在看的直播，这是有意的。
* 跳段**走热跳**：已经在播的时候点另一段，直接让 go2rtc 换段（实测 0.46–0.53 秒），
  不重连；画面在点下去的一刻先擦掉，不等新段第一个 IDR，免得旧段继续动。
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
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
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


class _SeekSlider(SafeSlider):
    """回放进度条：点轨道直接跳到点击位置，不用先抓住圆点。

    原生 QSlider 点轨道只走一个 pageStep（默认 10%），用户点了 38 秒的位置，
    圆点却只挪一小格——看起来像"不能控制"。抓住圆点拖动仍走原生逻辑。
    """

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.isEnabled():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            style = self.style()
            handle = style.subControlRect(
                QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self
            )
            if not handle.contains(event.position().toPoint()):
                groove = style.subControlRect(
                    QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self
                )
                span = max(1, groove.width() - handle.width())
                pos = int(event.position().x() - groove.x() - handle.width() / 2)
                value = QStyle.sliderValueFromPosition(
                    self.minimum(), self.maximum(), pos, span, opt.upsideDown
                )
                self.setValue(value)
                # 让外层沿用"松手后跳转"那条路径，不在滑块里复制业务逻辑。
                self.sliderPressed.emit()
                self.sliderMoved.emit(value)
                self.sliderReleased.emit()
                event.accept()
                return
        super().mousePressEvent(event)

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
    #: 后台热跳回来：(token, 是否受理)
    _jumped = Signal(int, bool)
    #: 段尾止损完成：隧道已换、设备已放掉旧会话（下面 ``_play`` 直接铺源就能开）
    _prepared = Signal(int)
    #: 段尾止损顺手预拉的"下一段"会话建好了：(token, rtsp 地址, 错误)
    _prefetched = Signal(int, str, str)

    #: 读一次索引最多试几次。远程中继的 UDP 握手和后面 MISS 的 32108 握手都会偶发
    #: 无响应（2026-12-02 真机：失败后手动点一次「重试」通常就过去了），所以这里
    #: 自动重试，而且**每次换一条新 relay**——在坏会话上重试是白等。
    #:
    #: 只试 2 次：单次上限 22 秒（见 ``Go2rtcRuntime.records``），试 3 次就意味着
    #: "设备真不理人"时要干等 70 秒（2026-12-08 真机就只等到第 1 次、46 秒）。
    #: 换隧道之后第二次通常就成，剩下的事交给用户点重试。
    _ATTEMPTS = 2
    #: 每次重试前等多久（秒），按次序取；次数多于表长就沿用最后一个。
    _RETRY_DELAYS = (1.0,)
    #: 起播失败后自动重铺源再试几次。和读索引同一个道理：go2rtc 在 RTSP 的
    #: DESCRIBE 里同步拨号，拨不通就直接回 404（0.5 秒），而这条路上的两段 UDP
    #: 握手都会偶发无应答。重试时**必须换隧道**（``reset_relay``）：半死的 relay
    #: 上重铺一万次也是同一个 404。
    _OPEN_ATTEMPTS = 2
    #: 起播重试前等多久（秒）。比读索引那档长：设备刚被读索引用过一条 MISS 会话，
    #: 侧释放要几秒，拨号太快会被当成"还有一条在推"直接拒绝。
    #: 注意 ``_reopen(fresh=True)`` 内部还会 reset + 等 ``_RELEASE_WAIT``，所以这里
    #: 只补一小段，别让"两次重试"叠成十几秒。
    _OPEN_DELAYS = (0.6, 1.5)
    #: 读完索引到起回放之间至少隔多久（秒）。**收索引后必须换隧道**（见
    #: ``_load_worker``），换完设备侧那条会话就被 MSG_CLOSE 放掉了，所以这里
    #: 只需要给 go2rtc 的流 DELETE 留一点点时间，不再需要原来的 1.5 秒。
    _SESSION_SETTLE = 0.4
    #: 热跳请求的最长等待（秒）。给 3 秒而不是 ``_call`` 的 45 秒：producer 若
    #: 卡在 ``read udp`` 上，jump 根本轮不到处理，等下去只是界面冻住
    #: （2026-12-07 真机：主线程冻了 71 秒，期间界面完全没反应）。
    _JUMP_TIMEOUT = 3.0
    #: 热跳受理后多久判定"新段的画面真出来了"（秒）。**不能只看播放器状态**：
    #: 热跳只换 producer，QMediaPlayer 里还压着上一段的帧，会先照常进 PLAYING，
    #: 等缓冲放完才露出"其实没有新数据"。所以跳完盯着 position 有没有动。
    _SWITCH_GRACE = 5.0
    #: 一段里"播过又断"最多自动救几次。设备侧 ``read udp i/o timeout`` 会让画面
    #: 冻住而音频继续，这时换条隧道重开通常就能接上；但一直救下去会反复打设备
    #: （真机上打出过 ``auth: failed code=3``），所以只给一次，第二次交给人。
    _RECOVER_ATTEMPTS = 1
    #: ``reset_relay`` 与 ``open`` 之间再等多久（秒）。
    #:
    #: 2026-12-08 真机探针（同一台 069a01，段尾之后切下一段）：
    #:   gap=0（旧行为）              → 连续 3 档等待（1.2 / 2.5 / 5.0 s）全 0 帧
    #:   gap=0.3 + 等 1.5 s（停播放器）→ 264 帧，open 1.08 s
    #:   gap=0.3 + 等 1.5 s（播放器还在重连死地址）→ 0 帧，state=error
    #: 后一条是探针自己的问题（产品里换段前 ``show_progress`` 会 ``setSource(QUrl())``
    #: 断开旧连接，回放窗口还关了自动重连），但也说明"旧连接没断"才是主要杀手。
    #: 取 2.0 秒：探针 1.5 秒就够，留 0.5 秒余量；失败还有一次自动重试。
    _RELEASE_WAIT = 2.0
    #: 段尾止损里那次"等设备放掉旧会话"。比 ``_RELEASE_WAIT`` 短得多，因为止损是
    #: 在**设备已经停推 2.4 秒之后**才动手的（``_STALL_SECONDS`` × 3 拍），那会儿
    #: 旧会话早就凉了。2026-12-08 探针实测（``probe_seg_tail_cooldown.py``，冷却
    #: 0.4 s、reset 后不等直接 open）：``open 1.11 s + 首帧 2.41 s``，一次成功。
    #: 起播重试（``_reopen(fresh=True)``）没这个前提，仍用 ``_RELEASE_WAIT``。
    _TAIL_RELEASE_WAIT = 0.4
    #: 多久没新帧就认为"设备已经停推"（秒）。
    #:
    #: 这是"段尾"的**唯一可靠判据**：RTSP 直播流不会发 EndOfMedia，设备按 duration
    #: 停推之后播放器既不报错也不进 STOPPED，只是画面冻住、``state`` 仍是 playing、
    #: ``position`` 照走。真机日志里正是这样：段播完了 `state=playing`，界面于是
    #: 继续走热跳 —— 而那条会话设备已经放弃了，热跳一律 0 帧。
    _STALL_SECONDS = 0.8
    #: 段尾止损顺手预拉的"下一段"会话最多挂多久（秒）。用户一直不点就别再白占
    #: 设备那条唯一的 MISS 会话（预拉期间手机米家也打不开这条回放）。
    _PREFETCH_TTL = 90.0
    #: 预拉起播后多久还没出首帧就丢弃（秒）。正常首帧 2.2 秒；超过这个数说明这条
    #: 会话已经废了（设备不回包），留着它只会让用户点击时先白等 3 秒再撞一次失败。
    _PREFETCH_FIRST_FRAME = 8.0
    #: 没选段时右侧占位页的文案（段尾止损会临时改成"这一段已播完"）。
    _PLACEHOLDER_TEXT = "在左侧选择一段录像开始播放"
    #: 自动连播：段尾前多久发那次热跳（毫秒）。
    #:
    #: 为什么**必须在段尾之前**：``0x10D`` 的载荷是
    #: ``{"sessionid","starttime","endtime","offset","speed",...}``，没有 duration
    #: 字段——"按 duration 停推"实际是"推到 endtime 就停"。而设备是**按段**推的：
    #: 把 endtime 拉到段尾 +120 秒，它照样在段尾停、会话随即作废
    #: （``scripts/out/probe_seg_cross.py``：段尾后 3 秒 0 帧，且 endtime 还在未来
    #: 时热跳也是 0 帧）。所以想不断播，只能赶在停推前换到下一段。
    #:
    #: 提前量实测（``probe_seg_chain.py``，同一台 069a01，采样 20 秒）：
    #:   lead=2.0s → 最大断档 **0.00 s**，跳后 200 帧
    #:   lead=1.0s → 最大断档 **0.00 s**，跳后 175 帧
    #:   lead=0.5s → 最大断档 **0.00 s**，跳后 167 帧
    #:   lead=0.2s → 失败（跳后冻 10.66 s）——命令到得太晚，设备已停在段尾
    #:
    #: **但那个 lead 是"设备侧还剩多少"**，不是 ``_elapsed()``。真窗口里两者差着
    #: 一个播放器缓冲（``probe_seg_chain_ui.py``）：
    #:   ``_elapsed`` 显示距段尾 1158 ms → 设备侧只剩几百毫秒 → ``jump=ok`` 但
    #:   5 秒只出 4 帧，落回重开，真机看到 19 秒断档（03:31:31 日志）。
    #: 反推缓冲：1158 ms 失败、2000 ms 成功，即播放器比设备侧**落后 1.0–1.8 秒**。
    #:
    #: **取 2200 而不是 3000**（2026-12-08 晚，按 OSD 时间戳逐帧量的）：热跳那一下
    #: 用户丢的内容 = ``lead - 播放器缓冲``，而缓冲实测 1.5 秒（见
    #: ``_SWITCH_LAG_MS``），所以 lead 每多 1 秒就是白丢 1 秒画面。3000 时实丢
    #: 2.0 秒；2200 时实丢约 0.7 秒，设备侧还剩 0.7 秒余量，仍是安全区。
    _CHAIN_LEAD_MS = 2200
    #: 热跳发出后，画面还要多久才真的换成新段（毫秒）。
    #:
    #: ``0x10D`` 只换 producer，``QMediaPlayer`` 不重连，所以它手上那 1.5 秒旧帧
    #: 会先放完再吃新帧（``probe_chain_seq.py`` 的 OSD 时间轴：触发 t=55.97，
    #: 画面在 t≈57.5 才跳到下一段）。这段时间里 ``position()`` 已经在往前走了，
    #: 于是"播放器时钟"和"用户看到的画面"之间**永久差这么多**。
    #:
    #: 以前 ``_seg_base`` 直接取跳转那一刻的 ``position()``，这个差就带进了整段：
    #: 进度条比画面快 1.5 秒，连播判据也跟着快 1.5 秒——于是第二段起每次丢
    #: ``2*lead - 缓冲`` ≈ 4.5 秒（用户看到的"将近 5 秒"就是它）。
    #: 现在基线改成 ``跳转位置 + 这个差``，时钟与画面重新对齐。
    _SWITCH_LAG_MS = 1500

    def __init__(
        self,
        client: Any,
        node: Any,
        palette: theme.Palette,
        *,
        accent: str = "",
        takeover: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.Window)
        self._client = client
        self._node = node
        self._p = palette
        self._did = str(getattr(node, "did", "") or "")
        self._name = str(getattr(node, "name", "") or "摄像头")
        #: 打开这个窗口时详情页正在播直播：第一次读索引前要把那边的流和隧道收掉，
        #: 否则设备只认一条 MISS 会话，列表请求会一直等不到回包（2026-12-03 真机）。
        self._takeover = takeover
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
        #: 热跳之后正在等**新段**的第一帧。这段时间播放器里的 PLAYING 是上一段
        #: 残留的缓冲，不能当成"切成功了"（2026-12-07 真机踩到，见 ``_on_view_state``）
        self._switch_pending = False
        #: 热跳那一刻已经解码出来的帧数，用来判断新段是不是真有数据
        #: （``position`` 不可靠：播放时钟在没有新帧时照样往前走）
        self._switch_frames = 0
        #: 热跳受理前的位置，受理后作为本段在时间轴上的基线
        self._jump_base = 0
        #: 这一段里"播过又断"已经自动救过几次（见 ``_RECOVER_ATTEMPTS``）
        self._recover_tries = 0
        #: 上一次点段的时刻，用来吞掉同段连点（点一下没反应又点一下）
        self._last_play_at = 0.0
        #: 最后一次"帧数有变化"的时刻（``monotonic``）。段尾设备停推时帧数就冻住，
        #: 这是判断"还能不能热跳"的唯一可靠依据（见 ``_STALL_SECONDS``）。
        self._last_frame_at = time.monotonic()
        self._last_frames = 0
        #: 段尾止损：已经在后台拆旧会话 / 隧道换好了（见 ``_on_segment_ended``）
        self._tail_prep = False
        #: 连续多少次心跳（400 ms 一次）都没新帧。只看一次太敏感：远程中继偶发
        #: 卡顿 1 秒就拆会话，会把正在看的这一段掐掉。
        self._stall_ticks = 0
        #: 止损已经把隧道换掉、设备也放掉旧会话了。``_play`` 用掉一次就清掉，
        #: 免得下一次起播误以为隧道是新的。
        self._tunnel_ready = False
        #: 段尾止损顺手预拉"下一段"的目标段（见 ``_on_prefetched``）
        self._prefetch_seg: RecordSegment | None = None
        #: 预拉的会话已经落源、正在**占位页背后**播（用户看不见，但帧照涨）
        self._prefetching = False
        #: 预拉那一路**已经出首帧**了——只有这时才允许热跳。会话刚落源、还在等
        #: IDR 的时候发 0x10D 会被吞（2026-12-08 真机：点了之后 5 秒 0 帧，
        #: 落回兜底重开，反而比不预拉更慢）。
        self._prefetch_ok = False
        #: 用户在这一场观看里把声音打开了。``play()`` 每次都会把它重置成静音，
        #: 所以换段（预拉、止损后重开）之前先记下来，换完再按它接回去。
        self._sound_on = False
        #: 索引读完的时刻（``monotonic``）。见 ``_on_loaded``：设备侧会话还没释放
        self._loaded_at = 0.0
        #: 进度条能不能拖。新组件支持段内 offset 热跳；旧组件只能只读。
        self._seek_ok = True
        #: 当前取流组件支不支持段内 offset（每个窗口问一次，结果在 runtime 上缓存）
        self._seek_cap: bool | None = None
        self._seek_target: int | None = None
        #: 本段在**播放器时间轴**上的起点。热跳不重连，播放器的 position 是从整条
        #: 会话开始算的，所以要减掉这个基线才是"本段播到第几秒"。
        self._seg_base = 0
        #: 自动连播开关（见 ``_CHAIN_LEAD_MS`` 与 ``_chain_check``）
        self._chain = True
        #: 这一段的连播跳转已经发出去 / 还没到该发的时机。**只在跳转受理成功或
        #: 新会话起播成功后才复位**：``_play`` 里复位会在基线更新前又触发一次。
        self._chain_armed = True
        self._seek_check = QTimer(self)
        self._seek_check.setSingleShot(True)
        self._seek_check.timeout.connect(self._verify_seek)
        #: 首帧看门狗：点了一段之后到点还没画面，就明说"没出来"并给出重试，
        #: 而不是让加载圈一直转（go2rtc 拨号失败时 RTSP 不会报错）
        self._frame_watch = QTimer(self)
        self._frame_watch.setSingleShot(True)
        self._frame_watch.timeout.connect(self._on_frame_timeout)
        #: 帧活动心跳：每 400 ms 看一眼帧数有没有涨，用来判"设备还在推 / 已经段尾停推"。
        #: 不在 ``_on_position`` 里判——那个信号没有新帧也照走。
        self._frame_tick = QTimer(self)
        self._frame_tick.setInterval(400)
        self._frame_tick.timeout.connect(self._tick_frames)
        self._frame_tick.start()
        #: 预拉的会话一直没人用就拆掉（见 ``_PREFETCH_TTL``）
        self._prefetch_ttl = QTimer(self)
        self._prefetch_ttl.setSingleShot(True)
        self._prefetch_ttl.timeout.connect(self._on_prefetch_expired)
        #: 预拉起播后迟迟不出首帧就丢弃（见 ``_PREFETCH_FIRST_FRAME``）
        self._prefetch_watch = QTimer(self)
        self._prefetch_watch.setSingleShot(True)
        self._prefetch_watch.timeout.connect(self._on_prefetch_stalled)
        _OPEN.append(weakref.ref(self))
        self._loaded.connect(self._on_loaded)
        self._note.connect(self._on_note)
        self._opened.connect(self._on_opened)
        self._jumped.connect(self._on_jumped)
        self._prepared.connect(self._on_prepared)
        self._prefetched.connect(self._on_prefetched)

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

        # 列表区两页：读取中/失败时显示提示，读出来了才切到树。提示放在**列表
        # 区域**而不是右侧状态行（2026-12-03 用户要求）：加载慢的时候，用户的
        # 注意力在左侧空白区，状态行跑到右边顶部根本看不见。
        self._list_tip_page = QWidget(self)
        tip_box = QVBoxLayout(self._list_tip_page)
        tip_box.setContentsMargins(12, 12, 12, 12)
        tip_box.setSpacing(10)
        tip_box.addStretch(1)
        self._list_tip = QLabel("正在读取录像列表…", self._list_tip_page)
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
        self._list_retry.clicked.connect(self._on_retry)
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
        # 右侧状态行只放**播放**相关的话；列表读取的提示在左侧列表区。
        self._status = QLabel("", self)
        self._status.setStyleSheet(f"color:{palette.text_soft};font-size:12px;")
        head.addWidget(self._status, 1)
        #: 列表还在读时，4 秒后补一句"设备响应较慢"——第一次 MISS 握手最长会等
        #: 20 秒，光写"正在读取"看起来像卡死（2026-12-03 用户报读了很久）。
        self._load_pending = False
        self._slow_tip = QTimer(self)
        self._slow_tip.setSingleShot(True)
        self._slow_tip.setInterval(4000)
        self._slow_tip.timeout.connect(self._on_slow_load)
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
        # 连播开关：默认开。它只接**紧邻**的下一段（中间有空洞就停下等用户），
        # 所以开着也不会在"找事件"的场景里自己跑到别的时间去。
        self._chain_box = QCheckBox("自动连播", self)
        self._chain_box.setChecked(True)
        self._chain_box.setCursor(Qt.PointingHandCursor)
        self._chain_box.setStyleSheet(
            f"QCheckBox{{color:{palette.text_soft};font-size:12px;spacing:5px;}}"
        )
        self._chain_box.setToolTip(
            "一段播完自动接下一段，段与段之间约 0.2 秒；只接紧邻的下一段"
        )
        self._chain_box.toggled.connect(self._on_chain_toggled)
        head.addWidget(self._chain_box, 0)
        right.addLayout(head)
        self._view = CameraView(
            palette, accent or palette.accent, self, allow_popout=False
        )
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
        # 没选时间段时右侧**不放播放器**：CameraView 的空态自带一个播放键，而这里
        # 没有"播哪一段"的上下文，点下去只会让加载圈空转（2026-12-02 用户报）。
        self._placeholder = QLabel(self._PLACEHOLDER_TEXT, self)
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
        self.reload()

    # -- 进度 ------------------------------------------------------------
    def _make_progress_row(self) -> QWidget:
        """画面下方一行：进度条 + 「00:12 / 01:00」。

        这一行**常驻**：换段时先收起再出现会闪一下，观感像卡顿。没有选段或
        播放器还没报时长时，只是把滑杆置灰、时间写占位。
        """
        host = QWidget(self)
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        p = self._p
        self._prog = _SeekSlider(Qt.Horizontal, host)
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
        self._time = QLabel("--:-- / --:--", host)
        self._time.setStyleSheet(f"color:{p.text_soft};font-size:12px;")
        self._time.setMinimumWidth(92)
        self._time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._time, 0)
        self._prog_row = host
        # 这一行**常驻**：换段时先收起再出现会闪一下，观感像卡顿。没有选段或
        # 播放器还没报时长时，只是把滑杆置灰、时间写占位。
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
        if self._closing or self._prefetching:
            # 预拉的是**下一段**：它的进度不属于用户刚看完的这一段，别去动进度条。
            return
        total = self._seg_total()
        if total <= 0:
            self._prog.setEnabled(False)
            self._time.setText("--:-- / --:--")
            return
        self._prog.setMaximum(total)
        self._prog.setEnabled(self._seek_ok and self._seek_cap is True)
        if self._prog.isSliderDown():
            # 用户正按着：别把他的手指位置抢回去，只更新时间
            self._time.setText(f"{self._clock(self._prog.value())} / {self._clock(total)}")
            return
        elapsed = self._elapsed()
        self._prog.setValue(elapsed)
        self._time.setText(f"{self._clock(elapsed)} / {self._clock(total)}")
        self._chain_check(total, elapsed)

    def _on_chain_toggled(self, on: bool) -> None:
        self._chain = bool(on)
        # 关掉再打开时重新武装：中途关掉的那一段不该续上
        if on:
            self._chain_armed = True

    def _chain_check(self, total: int, elapsed: int) -> None:
        """段尾前把下一段接上（自动连播）。

        判据用 ``_elapsed()``（段内已播毫秒）而不是"帧停了没有"：帧停的时候设备
        已经停推，那条会话也作废了，热跳发不进去——所以必须**提前**。

        只在下一段与当前段首尾相接时才续：中间有空洞（运动检测录像常见）说明
        那段时间没录，硬接过去会让画面莫名跳到几分钟后。这种情况维持原行为，
        停在"这一段已播完 · 选下一段继续"。
        """
        if not self._chain or not self._chain_armed or self._current is None:
            return
        if self._switch_pending or self._tail_prep or self._prefetching:
            return
        if total <= self._CHAIN_LEAD_MS or elapsed < total - self._CHAIN_LEAD_MS:
            return
        nxt = self._next_segment(self._current)
        if nxt is None or nxt.start != self._current.start + self._current.duration:
            return
        self._chain_armed = False
        applog.log(
            "camera",
            f"回放连播 {_hhmmss(self._current.start)} → {_hhmmss(nxt.start)}"
            f" 剩余={total - elapsed}ms",
        )
        self._reveal_seg(nxt)
        self._play(nxt)

    def _reveal_seg(self, seg: RecordSegment) -> None:
        """把列表滚到 ``seg`` 并选中它（连播时列表要跟着画面走）。

        树是**惰性填充**的：天/小时没展开过就没有子项。这里按索引里的日期和
        小时逐级展开，展开信号是同步的（``itemExpanded`` 直连 ``_on_expanded``），
        所以展开完立刻就能找到目标项。
        """
        try:
            day = datetime.fromtimestamp(seg.start).date()
        except (OSError, OverflowError, ValueError):
            return
        hour = datetime.fromtimestamp(seg.start).hour
        for i in range(self._tree.topLevelItemCount()):
            top = self._tree.topLevelItem(i)
            top_data = top.data(0, SEG_ROLE) or {}
            if top_data.get("kind") != "day" or top_data.get("value") != day:
                continue
            if not top.isExpanded():
                top.setExpanded(True)
                self._set_arrow(top, True)
            for j in range(top.childCount()):
                hour_item = top.child(j)
                hour_data = hour_item.data(0, SEG_ROLE) or {}
                if hour_data.get("kind") != "hour" or hour_data.get("value") != (day, hour):
                    continue
                if not hour_item.isExpanded():
                    hour_item.setExpanded(True)
                    self._set_arrow(hour_item, True)
                for k in range(hour_item.childCount()):
                    item = hour_item.child(k)
                    data = item.data(0, SEG_ROLE) or {}
                    value = data.get("value")
                    if data.get("kind") == "seg" and getattr(value, "start", 0) == seg.start:
                        self._tree.setCurrentItem(item)
                        self._tree.scrollToItem(item)
                        return

    def _on_seek_released(self) -> None:
        """松手：回放流本身不可 seek，改用 go2rtc 的段内 ``offset`` 热跳。

        设备协议里 0x10D 的 offset 就是段内偏移（秒），producer 原地重发一条
        0x10D 即可，不需要断连接。旧组件没有这个参数，只能把进度条置灰。
        """
        seg = self._current
        if seg is None or self._closing:
            return
        target = int(self._prog.value())
        total = self._seg_total()
        if total <= 0:
            return
        service = camera_service()
        if not self._seek_cap:
            self._seek_ok = False
            self._prog.setEnabled(False)
            self._prog.setValue(self._elapsed())
            self._status.setText("当前取流组件不支持段内拖动")
            return
        # offset 只到整秒，别越过本段末尾（那会变成不存在的起点）
        target_sec = max(0, min(seg.duration - 1, target // 1000))
        target = target_sec * 1000
        if abs(target - self._elapsed()) < 1000:
            self._prog.setValue(self._elapsed())
            return
        base = self._view.position()
        if not service.jump_playback(
            self._did, seg.start, seg.duration, offset=target_sec
        ):
            self._status.setText("跳转没受理，稍后再拖一次")
            self._prog.setValue(self._elapsed())
            return
        self._seg_base = base - target
        self._seek_target = target
        self._view.resume_after_switch("正在跳转…")
        self._status.setText(f"跳到 {self._clock(target)}…")
        self._arm_watch(12000)
        self._seek_check.start(1500)
        applog.log(
            "camera",
            f"回放段内跳转 start={_hhmmss(seg.start)} offset={target_sec}s",
        )

    def _verify_seek(self) -> None:
        """段内跳转的收尾：把状态行恢复成段标题，并留一条核对日志。

        offset 是否被设备真正采纳，Qt 这边看不到（播放器时间轴是连续的）；
        真机上如果画面仍从段头开始，看 go2rtc 的 ``jump first IDR dev_ts``。
        """
        target = self._seek_target
        self._seek_target = None
        if target is None or self._closing:
            return
        if self._view.state == CameraView.PLAYING:
            seg = self._current
            if seg is not None:
                self._status.setText(
                    f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒"
                )
        applog.log(
            "camera",
            f"回放段内跳转核对 target={self._clock(target)} "
            f"actual={self._clock(self._elapsed())} state={self._view.state}",
        )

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
        self._list_retry.hide()
        self._list_tip.setText("正在读取录像列表…")
        self._list_stack.setCurrentWidget(self._list_tip_page)
        self._reset_progress()
        self._status.setText("")
        self._load_pending = True
        self._slow_tip.start()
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
        if self._closing or token != self._load_token:
            return
        if self._takeover:
            # 详情页的播放器已经停了，但 go2rtc 的 producer / 设备侧 MISS 会话
            # 可能还活着。先把这一路流和 relay 一起收掉（relay 关闭会发
            # MSG_CLOSE），下面 prepare_index 会用新隧道重铺，索引才读得回来。
            self._takeover = False
            try:
                service.yield_device(self._did)
            except Exception:  # noqa: BLE001 - 收尾失败也要继续尝试读
                pass
        last = ""
        tries = 0
        t_start = time.monotonic()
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
            t0 = time.monotonic()
            try:
                # 光确保进程在跑不够：流本身可能已经不在了（关详情页画面时
                # ``playbacks().release()`` 走远程会连 relay 一起关、顺手删掉这条流），
                # 那样 go2rtc 只会回一句 "unknown stream: cam_<did>"。读索引要求流在、
                # 而且源是 ``xiaomi://``，所以先按节点把它重新铺回去（只登记、不取流）。
                service.prepare_index(self._client, self._node)
                t1 = time.monotonic()
                records = service.records(self._did)
                t2 = time.monotonic()
            except CameraError as exc:
                last = str(exc)
                applog.log(
                    "camera",
                    f"回放读列表 第{tries}/{self._ATTEMPTS}次失败 "
                    f"用时={time.monotonic() - t0:.1f}s 原因={last}",
                )
                if not retryable(exc):
                    break
                continue
            except Exception as exc:  # noqa: BLE001 - 线程里不能把异常吞掉不报
                last = f"{type(exc).__name__}: {exc}"
                applog.log(
                    "camera",
                    f"回放读列表 第{tries}/{self._ATTEMPTS}次异常 "
                    f"用时={time.monotonic() - t0:.1f}s 原因={last}",
                )
                continue
            applog.log(
                "camera",
                f"回放读列表 成功 第{tries}/{self._ATTEMPTS}次 "
                f"prepare={t1 - t0:.1f}s records={t2 - t1:.1f}s "
                f"段数={len(records)} 总用时={time.monotonic() - t_start:.1f}s",
            )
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
        applog.log(
            "camera",
            f"回放读列表 放弃 用时={time.monotonic() - t_start:.1f}s "
            f"次数={tries} 原因={last}",
        )
        self._loaded.emit(token, None, last)

    def _on_slow_load(self) -> None:
        """读了 4 秒还没回来：补一句"设备响应较慢"，别让状态行看着像卡死。"""
        if self._load_pending and not self._closing:
            self._list_tip.setText("正在读取录像列表…（设备响应较慢，继续等待）")

    def _on_note(self, token: int, text: str) -> None:
        if self._closing or token != self._load_token:
            return
        self._list_tip.setText(text)

    def _on_loaded(self, token: int, records: object, error: str) -> None:
        if self._closing or token != self._load_token:
            return
        self._load_pending = False
        self._slow_tip.stop()
        if error:
            self._list_tip.setText(f"读取失败：{error}")
            self._list_retry.show()
            return
        self._list_retry.hide()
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
            self._list_tip.setText("没有找到录像（确认存储卡已插好、有录像）")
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
        self._list_stack.setCurrentWidget(self._tree)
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
        # 同段连点（点了没反应又点一下）：0.35 秒内只认一次。反复热跳会把设备
        # 那条会话打崩——真机上打出过 ``auth: failed code=3``，之后换隧道也救不回。
        now = time.monotonic()
        if (
            self._current is not None
            and seg.start == self._current.start
            and seg.duration == self._current.duration
            and now - self._last_play_at < 0.35
        ):
            return
        self._last_play_at = now
        # 从占位提示切到真正的播放器（第一次选段时）。**预拉中先别切**：那会把
        # 后台正在播的"下一段"露出来，热跳还没受理，用户会看到一段不相干的画面。
        if not self._prefetching:
            self._show_view()
        self._current = seg
        self._open_tries = 0
        self._recover_tries = 0
        self._played_ok = False
        self._switch_pending = False
        self._stall_ticks = 0
        # 注意：``_tail_prep`` / ``_tunnel_ready`` 不在这里清——段尾止损刚做完的
        # 那条隧道正是这一段要用的（见下面的 stalled 分支）；清掉就白付了。
        self._reset_progress()
        self._retry.hide()
        self._status.setText(f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒")
        service = camera_service()
        # 每个窗口问一次组件能力：旧组件没有 offset，进度条只读（结果在 runtime 缓存）
        self._seek_cap = service.seek_supported(self._did)
        # **止损正在跑就绝不热跳**：那一刻会话已经被 ``release_player`` 销毁、
        # ``reset_relay`` 正在拆，热跳请求只会排到一条不存在的 producer 上，3 秒
        # 超时再落回"换隧道重开"——用户看到的是 7 秒的转圈（2026-12-08 02:41 真机：
        # 止损 02:41:48 开始，用户 02:41:49 点，02:41:53 jump=fail）。等它把隧道 /
        # 预拉准备好，那时点击只剩一次热跳。
        if self._tail_prep:
            if self._prefetching:
                self._placeholder.setText("正在切换…")
            self._await_tunnel(seg, 0)
            return
        if self._prefetching:
            # 预拉会话正在占位页背后播"下一段"：点下去到受理只有零点几秒，但也别
            # 让用户继续看"这一段已播完"——他已经在换段了。
            self._placeholder.setText("正在切换…")
        # 已经在放回放：让 producer 原地换段（热跳），别 DELETE+PUT 重起一条。
        #
        # **但"还在放"必须以帧为准**：段播到尾巴时设备按 duration 停推，播放器既不
        # 报错也不进 STOPPED（RTSP 直播流没有 EOS），只是画面冻住。这时热跳接口照
        # 样回 ok，那条会话其实已经被设备放弃，一帧都不来 —— 2026-12-08 真机与探针
        # 都是这个结果（段尾后热跳 0 帧、段中热跳 6 秒 93 帧）。所以先看帧还动不动。
        # **预拉中的会话不算"停推"**：它就是为段尾之后准备的那条新会话，帧一直在涨
        # （占位页盖着也照涨，见 ``_on_prefetched``），点击应当直接热跳。
        stalled = self._stalled() and not self._prefetching
        if (
            not stalled
            and service.is_playback(self._did)
            and self._view.state
            in (CameraView.PLAYING, CameraView.LOADING, CameraView.PAUSED)
        ):
            if self._prefetching and not self._prefetch_ok:
                # 预拉的会话刚落源、还在等 IDR：这时候发热跳会被吞（2026-12-08
                # 真机：点了 5 秒 0 帧，落回兜底重开，反而比不预拉更慢）。
                # 等它出首帧再跳，一般只等 1–2 秒，而且那段时间本来也在"加载"。
                self._await_prefetch(seg, 0)
                return
            self._jump_to(seg)
            return
        if stalled:
            # 上一段已经停推（多半是播到段尾）：热跳换不动，只能换一条新会话。
            # 先把画面停在加载态、把旁路音频停掉——否则冻住的画面旁边声音还在响。
            gap = time.monotonic() - self._last_frame_at
            applog.log(
                "camera",
                f"回放换段 start={_hhmmss(seg.start)} 上一段已停推"
                f"（{gap:.1f} 秒无新帧），改走新会话",
            )
            self._view.silence_audio()
            self._view.show_progress("正在切换…")
            # 段尾止损通常早就把隧道换好了（见 ``_on_segment_ended``），这里直接
            # 铺源；还在收尾就等它，别让用户点击和后台拆会话撞在一起。
            if self._tail_prep and not self._tunnel_ready:
                self._await_tunnel(seg, 0)
                return
            ready = self._tunnel_ready
            self._tunnel_ready = False
            self._reopen(seg, fresh=not ready)
            return
        # 热跳接不上（producer 真没了）才落回完整取流：先把画面停在加载态，
        # 否则播放器空态的播放键会留在那里，点了也没有对应的段。
        # 注意：这个判断要在 `show_progress` 之前做——它一调，状态就变成 LOADING 了。
        wait = self._SESSION_SETTLE - (time.monotonic() - self._loaded_at)
        settle = wait > 0 and self._view.state not in (
            CameraView.PLAYING,
            CameraView.PAUSED,
            CameraView.LOADING,
        )
        applog.log(
            "camera",
            f"回放起播 start={_hhmmss(seg.start)} state={self._view.state} "
            f"wait={max(0.0, wait):.1f}s",
        )
        self._view.show_progress("正在打开…")
        self._open_tries = 0
        # 刚读完索引就点：设备上那条会话还没释放（见 ``_on_loaded``），等一会儿
        # 再拨，比拨失败再重试快——重试一次要 1.5 秒起，而且中间界面写着"没连上"。
        if settle:
            self._status.setText(f"{_hhmmss(seg.start)} 正在打开…")
            self._arm_watch(30000 + int(wait * 1000))
            QTimer.singleShot(int(wait * 1000), lambda s=seg: self._reopen(s))
        else:
            self._reopen(seg)

    def _jump_to(self, seg: RecordSegment) -> None:
        """在正在跑的回放 producer 上原地换段（热跳）。"""
        # **热跳必须去后台**：这是一个 HTTP 请求，producer 若卡在 ``read udp``
        # 上，请求排在它后面根本轮不到处理。以前在主线程调、超时还是 45 秒，
        # 真机上直接冻了 71 秒（2026-12-07）。现在后台发、3 秒判死。
        self._token += 1
        token = self._token
        self._jump_base = self._view.position()
        # 从这一刻起播放器的 PLAYING 都不作数——那多半是上一段的缓冲。
        self._switch_pending = True
        self._switch_frames = self._view.frames
        self._arm_watch(int(self._SWITCH_GRACE * 1000))
        threading.Thread(target=self._jump_worker, args=(token, seg), daemon=True).start()

    def _await_prefetch(self, seg: RecordSegment, tries: int) -> None:
        """等预拉那一路出首帧再热跳（最多 3 秒，出不来就硬跳，由兜底收场）。"""
        if self._closing or self._current is None or self._current.start != seg.start:
            return
        if self._prefetch_ok or not self._prefetching or tries >= 30:
            self._jump_to(seg)
            return
        QTimer.singleShot(100, lambda: self._await_prefetch(seg, tries + 1))

    def _jump_worker(self, token: int, seg: RecordSegment) -> None:
        """后台发一次热跳请求。主线程只等信号，不等 HTTP。"""
        if self._closing or token != self._token:
            return
        try:
            ok = camera_service().jump_playback(
                self._did, seg.start, seg.duration, timeout=self._JUMP_TIMEOUT
            )
        except Exception:  # noqa: BLE001 - 线程里不能让异常无声消失
            ok = False
        self._jumped.emit(token, ok)

    def _on_jumped(self, token: int, ok: bool) -> None:
        """热跳结果回到主线程。失败就落回完整取流，别在死流上继续点。"""
        if self._closing or token != self._token or self._current is None:
            return
        seg = self._current
        if not ok:
            # 受理都没成功：producer 大概已经没了（拨号挂了 / jump 排队超时），
            # 落回 ``_reopen`` 换隧道重开——在死流上再点只会在同一个坑里转。
            self._switch_pending = False
            if self._prefetching:
                # 预拉的那条会话没接住：连它一起扔掉，走"换隧道重开"。
                self._clear_prefetch(release=True)
            applog.log(
                "camera",
                f"回放换段 start={_hhmmss(seg.start)} jump=fail state={self._view.state}",
            )
            self._view.show_progress("正在切换…")
            self._reopen(seg, fresh=True)
            return
        # **基线要往后挪一个"换段延迟"**：热跳只换 producer，播放器手上还压着
        # 1.5 秒旧帧，画面要过这么久才真的变成新段。若照旧取跳转那一刻的位置，
        # 进度条和连播判据都会比画面快 1.5 秒——第二段起每次多丢 1.5 秒画面。
        # 见 ``_SWITCH_LAG_MS``。``_elapsed`` 本来就钳在 0..总长，这段窗口显示 0。
        self._seg_base = self._jump_base + self._SWITCH_LAG_MS
        # 新段的基线已经落到 ``_seg_base``，现在才允许下一次连播判定
        # （早一步复位的话，``_elapsed`` 还是上一段的尾巴，会立刻再触发一次）。
        self._chain_armed = True
        if self._prefetching:
            # 预拉被接住了：把画面从占位页换回播放器，并把用户点开的声音接回来
            # （预拉那次 ``play()`` 把开关重置成了静音，不是用户干的）。
            self._prefetch_ttl.stop()
            self._prefetch_watch.stop()
            self._prefetching = False
            self._prefetch_ok = False
            self._prefetch_seg = None
            self._show_view()
            if self._sound_on:
                self._view.set_muted(False)
        applog.log(
            "camera",
            f"回放换段 start={_hhmmss(seg.start)} jump=ok state={self._view.state}",
        )
        # 点下去就擦掉上一段的画面，并**把暂停的播放器重新拉起来**：
        # 热跳只换了 producer，QMediaPlayer 还停在 PAUSED 的话新帧不会被消费；
        # 顺手收回 LOADING，避免播放键和"正在切换"叠在一起。
        self._view.resume_after_switch("正在切换…")
        # **受理 ≠ 有画面**：继续盯帧数，由 ``_on_frame_timeout`` 判定
        # "新段真的出帧了"，或者"5 秒一帧没多就换隧道重开"。
        self._switch_pending = True
        self._switch_frames = self._view.frames
        self._arm_watch(int(self._SWITCH_GRACE * 1000))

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

    def _retry_open(self, *, force: bool = False) -> None:
        """起播失败后自动重来：**换隧道 + 重铺源**，不是在同一个死地址上重连。

        go2rtc 的 RTSP 在 DESCRIBE 里同步拨号，拨不通就回 404；而 relay 那条
        UDP 隧道是"握手成功、上游已断"的半死状态也能骗过 ``usable`` 检查的。
        所以每次重试先 ``reset_relay``，再让 ``open()`` 重新 PUT 一条回放源。

        ``force``：这一次不受 ``_OPEN_ATTEMPTS`` 限制（给"播过又断"的自救用，
        次数另由 ``_recover_tries`` 管）。
        """
        seg = self._current
        if self._closing or seg is None:
            return
        if not force and self._open_tries >= self._OPEN_ATTEMPTS:
            self._give_up(seg)
            return
        self._open_tries += 1
        delay = self._OPEN_DELAYS[min(self._open_tries - 1, len(self._OPEN_DELAYS) - 1)]
        applog.log(
            "camera",
            f"回放起播重试 start={_hhmmss(seg.start)} "
            f"{self._open_tries}/{self._OPEN_ATTEMPTS} state={self._view.state}",
        )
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
        self._switch_pending = False
        # 画面已经判死了，声音还在响只会让人以为"它还在播"（2026-12-07 真机：
        # 画面冻在第 7 秒，音频又响了十几秒才自己报错）。
        try:
            self._view.silence_audio()
        except RuntimeError:
            pass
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
            f"回放打不开 start={_hhmmss(seg.start)} state={self._view.state} "
            f"tries={self._open_tries}/{self._OPEN_ATTEMPTS} played={self._played_ok} "
            f"原因={reason or '(没说)'} go2rtc={tail or '(空)'}",
        )
        if reason:
            self._status.setText(f"画面没出来（{reason}）")
        else:
            self._status.setText("画面没出来，点右侧重试")
        self._retry.show()

    # -- 首帧看门狗 ------------------------------------------------------
    def _tick_frames(self) -> None:
        """400 ms 一次：帧数涨了就刷新``_last_frame_at``（判断"设备还在推"）。

        不看 ``position``：RTSP 直播流没有时间轴可 seek，没有新帧时播放时钟照样
        往前跑，段尾之后 ``position`` 还能继续增加几秒。
        """
        if self._closing:
            return
        try:
            frames = self._view.frames
        except RuntimeError:  # 播放器底层已销毁
            return
        if frames > self._last_frames:
            self._last_frames = frames
            self._last_frame_at = time.monotonic()
            self._stall_ticks = 0
            if self._prefetching:
                # 预拉那一路出首帧了：从现在起允许热跳（见 ``_await_prefetch``）。
                self._prefetch_ok = True
                self._prefetch_watch.stop()
            return
        if frames < self._last_frames:
            # **计数器变小不等于"出了新帧"**：``release_player()`` 销毁播放器、
            # ``play()`` 换源都会把它清零。以前这里用 ``!=``，于是
            # ①止损刚销毁播放器就把 ``_last_frame_at`` 刷成"现在"，``_stalled()``
            #   变 False，用户此刻点击会被判成"还在播"→ 去热跳一条已经拆掉的会话
            #   （真机 2026-12-08 02:41:53：受理等 3 秒超时，再落回重开，7 秒）；
            # ②预拉刚落源、还没出首帧就被置 ``_prefetch_ok``，点击立刻发热跳，
            #   0x10D 被吞，5 秒 0 帧。
            # 只同步基线：清零既不是新帧，也不该动"最后出帧时刻"。
            self._last_frames = frames
            return
        # 帧不动了：可能是段尾，也可能只是中继卡了一下。见 ``_on_segment_ended``。
        if (
            self._closing
            or not self._played_ok
            or self._tail_prep
            or self._switch_pending
            or self._view.state != CameraView.PLAYING
        ):
            return
        if time.monotonic() - self._last_frame_at < self._STALL_SECONDS:
            return
        self._stall_ticks += 1
        if self._stall_ticks >= 3:
            self._on_segment_ended()

    def _stalled(self) -> bool:
        """设备是不是已经停推（段尾/断流）。见 ``_STALL_SECONDS``。"""
        if self._switch_pending:
            # 热跳刚受理、新段还没出帧：这段时间本来就没帧，不算"停推"。
            return False
        if self._tail_prep:
            # 止损已经销毁播放器、在后台换隧道：这几秒没帧是必然的，也不代表
            # "还在播"。真机上这段窗口里点击去热跳，只会打在一条已被拆掉的会话上。
            return True
        return (time.monotonic() - self._last_frame_at) > self._STALL_SECONDS

    # -- 段尾止损 --------------------------------------------------------
    def _on_segment_ended(self) -> None:
        """这段播完了（设备按 duration 停推）：趁用户还没点下一段，先把重开成本付掉。

        RTSP 直播流没有 EOS，段尾之后播放器不报错也不进 STOPPED，只是画面冻住。
        而"换一段"在这之后**只能换新会话**：段尾那条 MISS 通道已经废了，0x10D 发
        出去就是 ``write udp i/o timeout``（2026-12-08 实测，producer 保活也救不了，
        一帧都不来）。新会话本身只要 3 秒级（open 1.09 s + 首帧 2.07 s），产品路径
        却是 7.35 s——差在 ``reset_relay`` + 等设备放掉旧会话全压在了点击之后。

        这里把它挪到"检测到停推"的那一刻：用户还在看冻住的最后一帧，后台已经把
        该拆的拆了、该等的等完了；点下一段时 ``_play`` 直接铺源就能开。
        """
        if self._closing or self._tail_prep or self._current is None:
            return
        if self._prefetching:
            # 预拉的那条在播"下一段"，它的帧不动跟本段无关。
            return
        if not self._played_ok:
            return
        if self._view.state != CameraView.PLAYING:
            return  # 暂停 / 起播中都不算段尾
        if not camera_service().is_playback(self._did):
            return
        # 再确认一次"是不是真的到了段尾"：中继卡 2 秒也会让帧停住，那时拆会话
        # 等于把用户正在看的这一段掐掉。position 在无新帧时仍往前走，所以拿它
        # 当"播到哪儿"的旁证足够用。
        total = self._seg_total()
        if total > 0 and self._elapsed() < total - 3000:
            self._stall_ticks = 0
            return
        self._tail_prep = True
        self._stall_ticks = 0
        self._frame_watch.stop()
        seg = self._current
        # 用户是不是开着声音：下面要销毁播放器（``play()`` 会把开关重置成静音），
        # 这份意愿得替他记着，等他点下一段时接回来。
        self._sound_on = not self._view.muted
        # 顺手把"下一段"定为预拉目标：段尾之后换段只能换新会话，而新会话的钱
        # （open 1.1 s + 首帧 2.2 s）现在能提前付掉——2026-12-08 真机实测，
        # 段尾后**新建的**会话上热跳照样有效（受理 1 ms、出帧 0.12–0.50 s）。
        self._prefetch_seg = self._next_segment(seg)
        # **必须先停播放器再拆会话**（2026-12-08 实测）：播放器还连着那条 RTSP 时
        # 就 ``reset_relay``，新 producer 拨上去会 ``read media: i/o timeout``——
        # 设备把"旧连接还在"当成"还有一条在推"，一帧都不给。先 stop 再拆、等设备
        # 收尾（探针：冷却 2 秒就能开新会话，open 1.07 s + 首帧 2.46 s）。
        try:
            self._view.silence_audio()
            # 复用同一个 QMediaPlayer 实例的话，它内部还留着旧 RTSP 会话的装配
            # 状态，新源 SETUP 要反复协商——2026-12-08 实测：open 只用 1.1 秒，
            # 首帧却等了 17 秒；换成销毁重建后 2.46 秒。
            self._view.release_player()
            self._view.show_progress("这一段已播完 · 选下一段继续")
        except RuntimeError:
            pass
        applog.log(
            "camera",
            f"回放段尾止损 开始 start={_hhmmss(seg.start)} "
            f"（{time.monotonic() - self._last_frame_at:.1f} 秒无新帧，"
            f"进度 {self._elapsed() / 1000:.0f}/{total / 1000:.0f}s）",
        )
        threading.Thread(target=self._prep_tunnel_worker, daemon=True).start()

    def _prep_tunnel_worker(self) -> None:
        """后台把重开要付的成本先付掉：换隧道 + 等设备放掉旧会话 + **预拉下一段**。"""
        service = camera_service()
        t0 = time.monotonic()
        # 主线程刚 ``stop()`` 掉播放器：给 RTSP 的 TEARDOWN 一点时间走到 go2rtc，
        # 别让"消费者还没退、流已被删"这个组合又出现一次。
        time.sleep(0.2)
        try:
            # ``reset_relay`` 会先删流、留 ``_DROP_GAP`` 让 MSG_CLOSE 出门再关
            # socket。播放器的 RTSP 连接会在这时候断，但它已冻在最后一帧。
            service.reset_relay(self._did)
        except Exception:  # noqa: BLE001 - 拆失败就让下面那句"等"白付，_play 会兜底
            pass
        # 这里**不用** ``_RELEASE_WAIT``：止损是在设备停推 2.4 秒后才动手的，旧会话
        # 早就被设备放掉了。探针实测冷却 0.4 s 就够（见 ``_TAIL_RELEASE_WAIT``）。
        time.sleep(self._TAIL_RELEASE_WAIT)
        if self._closing:
            return
        token = self._token
        target = self._prefetch_seg
        if target is not None:
            # 预拉失败也只当没预拉：隧道已经换好了，用户点击时按原路铺源，
            # 顶多回到改之前的速度，不会更糟。
            try:
                url = service.open(
                    self._client,
                    self._node,
                    playback=(target.start, target.duration),
                    guard=lambda: not self._closing and token == self._token,
                )
            except Exception as exc:  # noqa: BLE001 - 预拉是锦上添花，不许它坏事
                applog.log(
                    "camera",
                    f"回放预拉下一段 失败 start={_hhmmss(target.start)} "
                    f"{type(exc).__name__}: {exc}",
                )
                self._prefetch_seg = None
            else:
                applog.log(
                    "camera",
                    f"回放段尾止损 完成 用时={time.monotonic() - t0:.1f}s"
                    f"（已预拉下一段 {_hhmmss(target.start)}）",
                )
                self._prefetched.emit(token, url, "")
        else:
            applog.log("camera", f"回放段尾止损 完成 用时={time.monotonic() - t0:.1f}s")
        self._prepared.emit(0)

    def _next_segment(self, seg: RecordSegment) -> RecordSegment | None:
        """列表里排在 ``seg`` 之后的那一段（这段是最后一段就不预拉）。"""
        later = [s for s in self._records if s.start > seg.start]
        if not later:
            return None
        return min(later, key=lambda s: s.start)

    def _on_prefetched(self, token: int, url: str, error: str) -> None:
        """预拉的会话建好了：铺源、**盖住**、让它在占位页背后先跑起来。

        为什么值得多付这 3 秒：段尾之后那条 MISS 会话在设备侧已经废了，换段只能
        换新会话；新会话的钱全压在用户点击之后就是 3.4 秒。现在提前付掉，点击只
        剩一次热跳（真机实测 0.12–0.50 s）。

        **必须盖住**：预拉就是在播"下一段"，不盖住用户会看到画面自己换了。遮住
        不影响出帧——2026-12-08 探针实测：占位页挡住播放器后 3 秒仍涨 45 帧，
        与显示状态完全一致；遮住状态下热跳 0.19 s 出帧。帧号照涨 ``_stalled()``
        才不会误判"设备停推"。
        """
        if self._closing or self._current is None:
            return
        if not url or token != self._token:
            # 迟到 / 用户已经在别处重开了：这条预拉没用，交回去让 _play 兜底。
            return
        self._prefetching = True
        self._prefetch_ok = False
        self._tunnel_ready = True
        self._tail_prep = False
        self._placeholder.setText("这一段已播完 · 选下一段继续")
        self._stack.setCurrentWidget(self._placeholder)
        # ``play()`` 会把静音重置回默认——预拉本来就不该出声。
        self._view.play(url)
        self._prefetch_ttl.start(int(self._PREFETCH_TTL * 1000))
        self._prefetch_watch.start(int(self._PREFETCH_FIRST_FRAME * 1000))

    def _on_prepared(self, _token: int) -> None:
        if self._closing:
            return
        self._tunnel_ready = True

    def _clear_prefetch(self, *, release: bool = False) -> None:
        """忘掉这次预拉。``release`` = 连播放器一起销毁（这条会话不再用了）。"""
        self._prefetch_ttl.stop()
        self._prefetch_watch.stop()
        self._prefetching = False
        self._prefetch_ok = False
        self._prefetch_seg = None
        if release:
            try:
                self._view.release_player()
            except RuntimeError:
                pass

    def _on_prefetch_stalled(self) -> None:
        """预拉会话起播后一直没出首帧：丢掉它，别让用户点击时先白等再撞失败。"""
        if self._closing or not self._prefetching or self._prefetch_ok:
            return
        applog.log(
            "camera",
            f"回放预拉下一段 没出首帧（{self._PREFETCH_FIRST_FRAME:.0f} 秒），丢弃",
        )
        self._clear_prefetch(release=True)
        self._tunnel_ready = False
        self._prefetch_watch.stop()
        self._tail_prep = False
        self._placeholder.setText("这一段已播完 · 选下一段继续")

    def _on_prefetch_expired(self) -> None:
        """预拉的会话一直没人用：拆掉，别白占设备那条唯一的会话。"""
        if self._closing or not self._prefetching:
            return
        applog.log("camera", "回放预拉下一段 超时拆除（用户没再点）")
        self._clear_prefetch(release=True)
        self._tunnel_ready = False
        if self._did:
            threading.Thread(target=self._drop_prefetch_stream, daemon=True).start()

    def _drop_prefetch_stream(self) -> None:
        try:
            camera_service().reset_relay(self._did)
        except Exception:  # noqa: BLE001 - 清理失败不该再抛一次
            pass

    def _show_view(self) -> None:
        """把占位页换回播放器（预拉时它被盖着）。"""
        self._placeholder.setText(self._PLACEHOLDER_TEXT)
        self._stack.setCurrentWidget(self._view)

    def _await_tunnel(self, seg: RecordSegment, tries: int) -> None:
        """止损还在收尾就先等（最多 6 秒），等到了再决定怎么开这一段。"""
        if self._closing or self._current is None or self._current.start != seg.start:
            return
        if self._tunnel_ready or tries >= 60:
            if self._prefetching:
                # 止损顺手预拉的会话已经在了（占位页背后在播）：**不要再 open**，
                # 那就是把刚付掉的 3 秒又付一遍。直接接住它。
                self._adopt_prefetch(seg)
                return
            ready = self._tunnel_ready
            self._tunnel_ready = False
            self._reopen(seg, fresh=not ready)
            return
        QTimer.singleShot(100, lambda: self._await_tunnel(seg, tries + 1))

    def _adopt_prefetch(self, seg: RecordSegment) -> None:
        """接住止损预拉的那条会话：切画面 + 热跳到用户点的那一段。

        预拉是在播"下一段"，用户点的可能正是它、也可能是列表里别的段。两种情况都
        只发一次热跳——已出首帧的会话上实测受理 1 ms、出帧 0.12–0.50 s，比再
        ``open`` 一遍（1.1 s + 首帧 2.2 s）快一个量级。
        """
        if self._closing or self._current is None:
            return
        self._tail_prep = False
        self._tunnel_ready = False
        if self._prefetch_ok:
            # ``_jump_to`` → ``_on_jumped`` 会负责切回播放器、清预拉标记、把用户
            # 点开的声音接回来（预拉那次 ``play()`` 把它重置成了静音）。
            self._jump_to(seg)
            return
        # 预拉刚落源、还没出首帧：这时候发 0x10D 会被吞，先等它出帧（上限 3 秒）。
        # 保留 ``_prefetching``——``_tick_frames`` 靠它把 ``_prefetch_ok`` 置起来。
        self._await_prefetch(seg, 0)

    def _arm_watch(self, timeout_ms: int) -> None:
        self._frame_watch.start(timeout_ms)

    def _on_frame_timeout(self) -> None:
        """到点还没出画面就说清楚，别让那圈加载转一辈子。

        以前这里什么都不做：go2rtc 的 producer 拨号失败时 RTSP 也不会报错，播放器
        就永远停在"正在重新连接"，用户看到的是一圈永动的转圈（2026-12-02 真机）。
        """
        if self._closing or self._current is None:
            return
        if self._tail_prep:
            # 段尾止损正在后台拆旧会话：播放器这会儿报的错是拆流引起的，
            # 不是这一段坏了。别重开、也别弹"画面没出来"。
            return
        if self._switch_pending:
            # 热跳到点：这 5 秒里有没有多出帧来？没多 = 跳转其实没换成
            # （producer 已死，接口照样回 ok，但一帧都不来），换隧道重开。
            self._switch_pending = False
            gained = self._view.frames - self._switch_frames
            if gained < 5:
                applog.log(
                    "camera",
                    f"回放换段 start={_hhmmss(self._current.start)} "
                    f"受理了但没画面（5 秒 {gained} 帧），改走重开",
                )
                self._retry_open()
                return
            # 真的出新帧了：这一段算播起来。后面再断走"播过又断"那条路。
            self._played_ok = True
            self._retry.hide()
            seg = self._current
            self._status.setText(
                f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒"
            )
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
        if self._prefetching:
            # 预拉的那条会话在**占位页背后**播：它的状态不属于"用户正在看的这一段"。
            # 真出错就丢掉预拉，用户点击时按原路重开（顶多回到旧速度，不会更糟）。
            if state == CameraView.ERROR:
                applog.log("camera", "回放预拉会话断开")
                self._clear_prefetch(release=False)
                self._tunnel_ready = False
            return
        if state in (CameraView.PLAYING, CameraView.PAUSED):
            if self._switch_pending:
                # 热跳只换 producer，QMediaPlayer 里还压着上一段的帧，会先照常
                # 进 PLAYING。这时候停看门狗、置 ``_played_ok``，就等于把"新段
                # 到底有没有出来"这件事永远不查了——2026-12-07 真机就是这样：
                # 画面冻在第 7 秒，之后再没人管，只能手点重试。
                # 真出新帧（状态由 LOADING 转过来）才算数，否则继续等看门狗。
                if self._view.frames - self._switch_frames <= 2:
                    return
                self._switch_pending = False
            self._frame_watch.stop()
            self._retry.hide()
            self._played_ok = True
            seg = self._current
            self._status.setText(
                f"{_hhmmss(seg.start)} – {_hhmmss(seg.end)} · {seg.duration} 秒"
            )
        elif state == CameraView.ERROR:
            self._frame_watch.stop()
            if self._tail_prep:
                # 止损拆掉了旧会话，RTSP 连接应声断开——这是有意的，不重开。
                applog.log("camera", "回放段尾止损：旧会话断开（预期）")
                return
            if self._switch_pending:
                # 热跳没换成：直接换隧道重开，别先算一遍"从没出过画面"。
                self._switch_pending = False
                applog.log(
                    "camera",
                    f"回放换段 start={_hhmmss(self._current.start)} 出错，改走重开",
                )
                self._retry_open()
                return
            # 从没出过画面 = 这一路根本没打开（多半是 go2rtc 拨号失败），
            # 自动换隧道重铺源再试。
            if not self._played_ok and self._open_tries < self._OPEN_ATTEMPTS:
                self._retry_open()
                return
            # 播过几秒又断（设备侧 ``read udp i/o timeout``：画面冻住、音频还在响）：
            # 换条隧道通常就接上了。只救一次——反复救会反复打设备，真机上打出过
            # ``auth: failed code=3``，那时连换隧道都救不回来。
            if self._played_ok and self._recover_tries < self._RECOVER_ATTEMPTS:
                self._recover_tries += 1
                self._played_ok = False
                self._open_tries = 0
                applog.log(
                    "camera",
                    f"回放播着断了 start={_hhmmss(self._current.start)} "
                    f"自动重开 {self._recover_tries}/{self._RECOVER_ATTEMPTS}",
                )
                self._retry_open(force=True)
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
        self._time.setText("--:-- / --:--")

    def _open_worker(self, token: int, seg: RecordSegment, fresh: bool = False) -> None:
        # 排队等锁之前先看一次：用户可能已经点了别的段，旧 worker 连换隧道
        # 这一步都不该再做（换隧道会把新段刚要用的 relay 一起关掉）。
        if self._closing or token != self._token:
            return
        service = camera_service()
        if fresh:
            # 换隧道必须在后台做（要拿取流服务锁）。半死的 relay 上重铺一万次
            # 也是同一个 404，所以先把它关掉——``reset_relay`` 会先删流、留
            # ``_DROP_GAP`` 让 MSG_CLOSE 发出去，再关 socket。
            try:
                service.reset_relay(self._did)
            except Exception:  # noqa: BLE001 - 清理失败不该拦住重试
                pass
            # 再等设备真的放掉那条 MISS 会话（见 ``_RELEASE_WAIT`` 的探针数据）：
            # 不等就 PUT 新源，设备仍当成"还有一条在推"，新会话一直不回包。
            if self._closing or token != self._token:
                return
            time.sleep(self._RELEASE_WAIT)
        try:
            url = service.open(
                self._client,
                self._node,
                playback=(seg.start, seg.duration),
                # 用户接连点段时可能有多个 worker 排队等取流锁；真正动手前再
                # 确认一次 token，别让旧段的 worker 在新段起播之后把源改回去
                # （那会直接掐断新段的 RTSP 连接）。
                guard=lambda: not self._closing and token == self._token,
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
        # 声音开关要跨换段保持：用户在这一场里点开了声音，就一直开着。
        # ``play()`` 每次都会把开关重置成默认静音（``_MUTED_DEFAULT``，见
        # ``camera_view.play`` 的注释），所以换段（段尾止损后重开、换隧道重试）
        # 之后得接回来。2026-12-08 用户反馈：段中热跳保住了，段尾之后点下一段
        # 却又变回禁音——热跳不经过 ``play()``，段尾后重开经过，差别就在这里。
        if not self._prefetching and not self._tail_prep:
            # 只在"播放器还记着用户的选择"时读：预拉 / 止损之后 ``play()`` 已经把它
            # 重置成静音了，那时读到的不是用户意愿（``_sound_on`` 早就存下来了）。
            self._sound_on = not self._view.muted
        if self._prefetching:
            # 换段正式开走新会话：预拉那条会话不会再被用到，标记清掉。
            self._clear_prefetch(release=False)
        self._show_view()
        self._view.play(url)
        if self._sound_on:
            # 此刻状态是 LOADING，``set_muted(False)`` 不会去建旁路（没到能出声
            # 的时候）；首帧到达时 ``CameraView._on_frame`` 会按需把旁路补上。
            self._view.set_muted(False)
        # 新会话已经起来了，止损那一轮到此为止（后面若再播到段尾会重新开一轮）
        self._tail_prep = False
        self._tunnel_ready = False
        # 新会话从 0 开始，连播判定重新武装（``_reset_progress`` 刚把基线清零）
        self._chain_armed = True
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
        if self._prefetching:
            # 预拉的那一段自己播完了（短段）。它不是用户在看的那一段：丢掉预拉，
            # 保持"这一段已播完"的提示，用户点哪段就走哪条路。
            self._clear_prefetch(release=False)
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
        # 真 EOS 也走一次段尾止损（这条路径平时不触发，设备停推才是常态）
        self._on_segment_ended()

    # -- 收尾 ------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        self._token += 1
        self._load_token += 1
        self._frame_watch.stop()
        self._frame_tick.stop()
        self._prefetch_ttl.stop()
        self._prefetch_watch.stop()
        try:
            self._view.stop()
            self._view.release_player()
        except RuntimeError:
            pass
        if self._did:
            # **绝不能在这里同步调取流服务**：它要拿锁，而此刻后台的
            # ``_open_worker`` 很可能正握着那把锁做 relay 握手（正常 2–4 秒，不通
            # 时 20 秒）。在 ``closeEvent`` 里等锁 = 主线程冻结，窗口关不掉、整个
            # 程序像死机（2026-12-02 真机）。丢给后台线程，关闭路径上一步都不等。
            threading.Thread(target=self._restore_live, daemon=True).start()
        super().closeEvent(event)
        self.closed.emit()

    def _restore_live(self) -> None:
        """回放窗口关了：拆掉回放遗留的隧道，让下一次 open 用新隧道起直播。

        不能只把源换回 ``xiaomi://``（``set_live``）：回放 producer 结束时设备侧的
        MISS 会话不会立刻释放，复用同一条中继隧道去拨直播会被设备当成"还有一条
        在推"，Qt 只能报 ``Invalid data found``（2026-12-03 真机日志）。关隧道会
        由 relay 发 MSG_CLOSE，设备立刻放掉旧会话；直播源由详情页紧接着的
        ``open()`` 在新隧道上重建，这里不重复付握手时间。
        """
        try:
            camera_service().leave_playback(self._did)
        except Exception:  # noqa: BLE001 - 关窗收尾失败不该拦住退出
            pass
