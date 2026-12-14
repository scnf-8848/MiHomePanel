# SPDX-License-Identifier: GPL-3.0-or-later
"""耗材「消耗历史」窗：左边挑监控项，右边折线 + 每日明细。

**为什么单独开窗、不画在卡片上**：一条曲线要的横轴（几十天）比一张卡片宽得多；
卡片墙是"现在还剩多少"的界面，回答"掉得多快"是另一件事。入口在耗材页右上角
「消耗历史」，一次能看全部监控项，不用为每张卡各点一次。

三个界面上的决定：

1. **左边列全部监控项、右边跟着换**。并列窗口里放十几个小折线图是没法读的：
   卡片墙本身已经并排了，再来一堵小图墙只会更乱。左列的值还顺手当了"现在多少"
   的参照——用户是带着"这台该不该换"的问题进来的。
2. **折线按天，缺天断开**。程序没开 / 设备离线的那几天没有点，按日期坐标留白；
   一段连续的点才连成线。把两头直接连起来会把"两周没数据"画成"平滑下降"。
3. **档位类耗材（洗衣液「低 / 标准」）不画折线**，只列表格。它的 50% 是按档位
   折算的，画成曲线会被读成"还剩一半"（判定理由见 ``core/consumables.py`` 的
   ``Row.state_text`` 注释）。窗里用一句话说明，不装成"数据缺失"。
"""

from __future__ import annotations

from datetime import timedelta

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import consumable_history as history
from ..core import consumables as model
from . import theme
from .automation_style import fit_height, tab_focus_only
from .chrome import (
    SHADOW_PAD,
    TitleBar,
    WindowFrame,
    floating_size,
    shadow_alpha,
    surface_bg,
    surface_border,
)
from .widgets import ElidedLabel, draw_text

#: 折线面板的留白（左 / 上 / 右 / 下）。左边留 40 给 "100%" 这类刻度。
CHART_LEFT = 42
CHART_TOP = 14
CHART_RIGHT = 16
CHART_BOTTOM = 26
#: 数据在绘图区里再内缩一圈：首末点正好落在边界上时半个圆点会被裁掉
PLOT_INSET = 5
#: 超过这么多点就不画圆点、只留线：一天的间距只有几像素时，点会把线切成一串珠子
DOT_LIMIT = 45

#: 时间范围：``(天数, 文案)``。0 = 全部（不裁）。
RANGES = ((30, "近 30 天"), (90, "近 90 天"), (0, "全部"))

#: 左列宽度。第二行从 2026-12-14 起是「设备 · 家 · 房间」，比原来的「家 · 房间」
#: 长一截：264 是「客厅温湿度传感器 · 示例家庭 · 客厅」这类名字能露出设备全名的宽度，
#: 再宽就把右边的折线挤窄了（长名字仍有省略号 + 列表项 tooltip）。
PICK_W = 264

#: 图表空态的两行字。提成常量只为一件事：验证脚本能断言"空态文案换过了"
#: （offscreen 下中文渲染成豆腐块，读不出文字）。
EMPTY_HINT = (
    "还没有消耗记录\n"
    "程序每天第一次读到读数时记一条（设备离线的那天不记）"
)


def _qss(p: theme.Palette) -> str:
    return f"""
    QLabel#Hint {{ color: {p.text_soft}; font-size: 11px; }}
    QLabel#HistName {{ color: {p.text}; font-size: 15px; font-weight: 600; }}
    QLabel#HistPlace {{ color: {p.text_soft}; font-size: 11px; }}
    QLabel#PickName {{ color: {p.text}; font-size: 13px; }}
    QListWidget#HistoryItems {{
        background: {theme.panel_bg(p)}; border: 1px solid {p.border};
        border-radius: 10px; outline: none; padding: 4px;
    }}
    QListWidget#HistoryItems::item {{
        border-radius: 8px; margin: 1px 0;
    }}
    QListWidget#HistoryItems::item:hover {{ background: {theme.popup_row_hover(p)}; }}
    QListWidget#HistoryItems::item:selected {{ background: {p.accent_soft}; }}
    QTreeWidget#HistoryTable {{
        background: {theme.panel_bg(p)}; color: {p.text}; font-size: 12px;
        border: 1px solid {p.border}; border-radius: 10px;
        gridline-color: transparent; outline: none;
    }}
    QTreeWidget#HistoryTable::item {{
        padding: 5px 8px; border-bottom: 1px solid {theme.panel_divider(p)};
    }}
    QHeaderView::section {{
        background: {theme.panel_bg(p)}; color: {p.text_soft}; font-size: 11px;
        border: none; border-bottom: 1px solid {p.border}; padding: 7px 8px;
    }}
    QPushButton#Seg {{
        background: transparent; color: {p.text_soft}; border: 1px solid {p.border};
        border-radius: 8px; padding: 0 12px; min-height: 24px; font-size: 12px;
    }}
    QPushButton#Seg:hover {{ color: {p.text}; }}
    QPushButton#Seg:checked {{
        background: {p.accent_soft}; color: {p.accent};
        border-color: {p.accent}; font-weight: 600;
    }}
    """


def _short_date(day: str, span_days: int) -> str:
    """横轴 / 表格里的日期。跨年才写年份，两年内只看月日。"""
    if span_days > 330:
        return day
    return day[5:] if len(day) == 10 else day


def _percent_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}%"


def pick_meta(row) -> str:
    """左列第二行 / 右半边标题旁的副标题：「设备 · 家庭 · 房间」。

    设备名在**最前**：同一间房里同型号传感器常有好几条（用户 2026-12-14 报
    四个「电池电量」分不清），先给"哪一台"才有区分意义；家庭与房间是跨家庭
    时才会不同的次级信息。设备已不存在时 ``row.device`` 本身是「设备已不存在」，
    ``place_text`` 为空，只留这一句。
    """
    return " · ".join(p for p in (row.device, row.place_text) if p)


class HistoryChart(QWidget):
    """日折线。自绘（和耗材卡同一套理由：内容只有一条线 + 几个刻度）。

    ``points`` 里的档位项（``percent is None``）**不参与画图**，由调用方换成一句
    说明（``note``）——见模块顶部第 3 条。
    """

    def __init__(self, palette: theme.Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._points: list[history.Point] = []
        self._warn: int | None = None
        self._crit: int | None = None
        self._days: int | None = 30
        self._today = history.today_text()
        self._note = ""
        self.setMinimumHeight(196)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    # -- 数据 ------------------------------------------------------------
    def set_data(
        self,
        points: list[history.Point],
        *,
        warn: int | None = None,
        crit: int | None = None,
        days: int | None = 30,
        today: str | None = None,
        note: str = "",
    ) -> None:
        self._points = list(points)
        self._warn = warn
        self._crit = crit
        self._days = days
        self._today = today or history.today_text()
        self._note = note
        self.update()

    # -- 几何 ------------------------------------------------------------
    def _bounds(self, numeric: list[history.Point]) -> tuple[str, str]:
        """横轴范围：给了天数就按"今天往前 N 天"，否则按数据首尾。"""
        if self._days:
            anchor = history.parse_date(self._today)
            if anchor is not None:
                start = (anchor - timedelta(days=self._days - 1)).isoformat()
                return start, self._today
        return numeric[0].date, numeric[-1].date

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setPen(QPen(QColor(theme.panel_divider(self._p)), 1))
        p.setBrush(QColor(theme.panel_bg(self._p)))
        p.drawRoundedRect(rect, 10, 10)

        plot = QRectF(
            CHART_LEFT,
            CHART_TOP,
            self.width() - CHART_LEFT - CHART_RIGHT,
            self.height() - CHART_TOP - CHART_BOTTOM,
        )
        if plot.width() < 40 or plot.height() < 40:
            return

        numeric = [pt for pt in self._points if pt.percent is not None]
        if not numeric:
            # 没有百分比就不画刻度：画了等于说"这是 0–100 的百分比轴"，
            # 而档位项根本没有这个量（第一版就画了，看着像数据丢了）
            self._paint_empty(p, plot)
            return
        self._paint_grid(p, plot)

        start, end = self._bounds(numeric)
        span = max(1, history.days_between(start, end))
        self._paint_thresholds(p, plot)
        self._paint_series(p, plot, numeric, start, span)
        self._paint_axis(p, plot, start, end, span)

    # -- 绘制分块 --------------------------------------------------------
    @staticmethod
    def _y_of(plot: QRectF, percent: float) -> float:
        ratio = max(0.0, min(100.0, percent)) / 100.0
        bottom = plot.bottom() - PLOT_INSET
        return bottom - ratio * (plot.height() - 2 * PLOT_INSET)

    @staticmethod
    def _x_of(plot: QRectF, day: str, start: str, span: int) -> float:
        offset = max(0, min(span, history.days_between(start, day)))
        left = plot.left() + PLOT_INSET
        width = plot.width() - 2 * PLOT_INSET
        return left + (offset / span * width if span else 0.0)

    def _paint_grid(self, p: QPainter, plot: QRectF) -> None:
        line = QColor(theme.blend(self._p.border, self._p.text, 0.06))
        for tick in (0, 25, 50, 75, 100):
            y = self._y_of(plot, tick)
            p.setPen(QPen(line, 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            label = QRect(int(4), int(y) - 8, CHART_LEFT - 12, 16)
            draw_text(p, label, f"{tick}%", size=10, color=self._p.text_mute,
                      align=Qt.AlignRight | Qt.AlignVCenter, elide=False)

    def _paint_thresholds(self, p: QPainter, plot: QRectF) -> None:
        """两档阈值画成虚线：曲线穿过它们的那一天，就是该准备 / 该换了。"""
        for value, key in ((self._warn, "warn"), (self._crit, "crit")):
            if value is None or not 0 < value <= 100:
                continue
            color = QColor(theme.CONSUMABLE_LEVEL_COLORS[key])
            color.setAlpha(170)
            pen = QPen(color, 1, Qt.DashLine)
            p.setPen(pen)
            y = self._y_of(plot, float(value))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(QPen(color, 1))
            # 标签放**左**边：曲线是从左上往右下掉的，右下角正是最新那天的数据，
            # 标签放右边会压在折线尾巴上（第一版就是这么画的）
            box = QRect(int(plot.left()) + 6, int(y) - 15, 44, 13)
            draw_text(p, box, f"{value}%", size=9, color=color.name(),
                      align=Qt.AlignLeft | Qt.AlignVCenter, elide=False)

    def _paint_series(
        self,
        p: QPainter,
        plot: QRectF,
        numeric: list[history.Point],
        start: str,
        span: int,
    ) -> None:
        def x_of(day: str) -> float:
            return self._x_of(plot, day, start, span)

        # 缺口阈值：一周没数据就断开（"全部"视图按跨度放宽到约 1/12）
        gap_limit = max(7, span // 12)
        runs: list[list[history.Point]] = []
        current: list[history.Point] = [numeric[0]]
        for prev, point in zip(numeric, numeric[1:]):
            if history.days_between(prev.date, point.date) > gap_limit:
                runs.append(current)
                current = [point]
            else:
                current.append(point)
        runs.append(current)

        p.save()
        p.setClipRect(plot)
        accent = QColor(self._p.accent)
        for run in runs:
            if len(run) < 2:
                continue
            # 线
            path = QPainterPath(QPointF(x_of(run[0].date), self._y_of(plot, run[0].percent)))
            for point in run[1:]:
                path.lineTo(QPointF(x_of(point.date), self._y_of(plot, point.percent)))
            # 面（同一段折线往下兜到基线，做一层很淡的渐变）
            fill = QPainterPath(path)
            fill.lineTo(QPointF(x_of(run[-1].date), self._y_of(plot, 0)))
            fill.lineTo(QPointF(x_of(run[0].date), self._y_of(plot, 0)))
            fill.closeSubpath()
            grad = QLinearGradient(0, plot.top(), 0, plot.bottom())
            top = QColor(accent)
            top.setAlpha(64 if self._p.is_dark else 44)
            bottom = QColor(accent)
            bottom.setAlpha(6)
            grad.setColorAt(0, top)
            grad.setColorAt(1, bottom)
            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            p.drawPath(fill)
            p.setPen(QPen(accent, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

        # 点：按各自档位着色（掉到橙 / 红的那几天一眼认得出）。**点不能画太密**——
        # 每天一个点到 60 个时，每个点外面那圈"隔开线"的底色会把线切成虚线
        # （第一版就是这样，60 天的曲线看着像虚线）。所以：点少时全画，点多时只
        # 留线 + 最后一天那一枚。
        halo = QColor(theme.panel_bg(self._p))
        points = numeric if len(numeric) <= DOT_LIMIT else numeric[-1:]
        for point in points:
            x, y = x_of(point.date), self._y_of(plot, point.percent)
            last = point is numeric[-1]
            radius = 3.4 if last else 2.6
            p.setPen(Qt.NoPen)
            if last:
                p.setBrush(halo)
                p.drawEllipse(QPointF(x, y), radius + 1.8, radius + 1.8)
            p.setBrush(QColor(self._level_color(point.percent)))
            p.drawEllipse(QPointF(x, y), radius, radius)

        if len(numeric) == 1:
            box = QRect(int(plot.left()) + 6, int(plot.top()) + 2, int(plot.width()) - 12, 18)
            draw_text(p, box, "只有一条记录，明天之后就能看出趋势",
                      size=10, color=self._p.text_soft)
        p.restore()

    def _level_color(self, percent: float | None) -> str:
        level = model.level_of(percent, self._warn, self._crit)
        return theme.CONSUMABLE_LEVEL_COLORS[model.level_color_key(level)]

    def _paint_axis(self, p: QPainter, plot: QRectF, start: str, end: str, span: int) -> None:
        mid = start if span <= 0 else (history.parse_date(start) or None)
        ticks = [start, end]
        if mid is not None and span >= 10:
            ticks.insert(1, (mid + timedelta(days=span // 2)).isoformat())
        seen: set[str] = set()
        y = int(plot.bottom()) + 6
        for day in ticks:
            if day in seen:
                continue
            seen.add(day)
            x = self._x_of(plot, day, start, span)
            text = _short_date(day, span)
            fm = QFontMetrics(self._qfont(10))
            width = fm.horizontalAdvance(text) + 8
            left = int(x - width / 2)
            left = max(int(plot.left()) - 4, min(left, int(plot.right()) - width + 4))
            draw_text(p, QRect(left, y, width, 14), text, size=10,
                      color=self._p.text_mute, align=Qt.AlignCenter, elide=False)

    def _paint_empty(self, p: QPainter, plot: QRectF) -> None:
        text = self._note or EMPTY_HINT
        box = QRect(int(plot.left()), int(plot.top()), int(plot.width()), int(plot.height()))
        draw_text(p, box, text, size=12, color=self._p.text_soft,
                  align=Qt.AlignCenter, elide=False)

    @staticmethod
    def _qfont(size: int) -> QFont:
        font = QFont()
        font.setPixelSize(size)
        return font


class _PickRow(QWidget):
    """左列的一行：名字 / 设备·位置（两行）+ 右侧当前读数。``QListWidget`` 的 itemWidget。

    **第二行必须带设备名**（2026-12-14 用户报「四个『电池电量』分不清是哪台」）：
    只写「家庭 · 房间」时，同一间房里同一类传感器有四五条，界面上就是几行一模一样的
    字。属性名回答"量的是什么"，设备名回答"哪一台"，两样都要有。
    """

    def __init__(self, row, palette: theme.Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # 整行不拦鼠标：这一行只是 itemWidget，选中 / 键盘走的是 QListWidget
        # 自己那套；拦下来就变成"看得见、点不着"。
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        line = QHBoxLayout(self)
        line.setContentsMargins(10, 6, 10, 6)
        line.setSpacing(8)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        # 用 ``ElidedLabel`` 而不是 ``QLabel``：设备名比属性名长得多
        # （「Xiaomi 智能家庭屏 6」），长名字会顶宽整列或直接截半个字；
        # 省略号 + tooltip 里给全名。
        self.name = ElidedLabel(row.name, self)
        self.name.setObjectName("PickName")
        self.name.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.meta = ElidedLabel(pick_meta(row), self)
        self.meta.setObjectName("Hint")
        self.meta.setAttribute(Qt.WA_TransparentForMouseEvents)
        col.addWidget(self.name)
        col.addWidget(self.meta)
        line.addLayout(col, 1)
        self.value = QLabel(row.value_text or "—", self)
        self.value.setAttribute(Qt.WA_TransparentForMouseEvents)
        color = row.color if (row.percent is not None or row.state_text) else palette.text_mute
        self.value.setStyleSheet(f"color: {color}; font-size: 15px; font-weight: 600;")
        self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        line.addWidget(self.value, 0)


class ConsumableHistoryDialog(QDialog):
    """``rows`` 是耗材页当前的行（已按用户的排序方式排好），这里只读不写。"""

    def __init__(self, palette: theme.Palette, rows: list, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        #: 只留配好属性的条目：空卡没有读数，也就没有历史
        self._rows = [r for r in rows if not r.is_shell]
        self._history = history.load()
        self._index = 0
        self._days: int | None = 30
        self._today = history.today_text()

        self.setWindowTitle("消耗历史")
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self._frame = WindowFrame(
            self, resizable=True,
            radius=theme.RADIUS_CARD,
            shadow=SHADOW_PAD,
            shadow_alpha=shadow_alpha(palette),
            fill=lambda: surface_bg(palette),
            border=lambda: surface_border(palette),
        )
        self.resize(*floating_size(920, fit_height(640, reserve=2 * SHADOW_PAD)))
        self.setMinimumSize(*floating_size(760, 480))
        self.setStyleSheet(_qss(palette))

        outer = QVBoxLayout(self._frame.body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(TitleBar("消耗历史", palette, buttons=("close",),
                                 variant="dialog", frame=self._frame))

        body = QWidget(self._frame.body)
        col = QHBoxLayout(body)
        col.setContentsMargins(18, 14, 18, 16)
        col.setSpacing(14)
        outer.addWidget(body, 1)

        # 左列：全部监控项
        left = QWidget(body)
        left.setFixedWidth(PICK_W)
        lcol = QVBoxLayout(left)
        lcol.setContentsMargins(0, 0, 0, 0)
        lcol.setSpacing(6)
        tip = QLabel("监控项", left)
        tip.setObjectName("Hint")
        lcol.addWidget(tip)
        self.list = QListWidget(left)
        self.list.setObjectName("HistoryItems")
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.currentRowChanged.connect(self._on_pick)
        lcol.addWidget(self.list, 1)
        col.addWidget(left)

        # 右侧：标题 → 摘要 + 范围 → 折线 → 明细
        right = QWidget(body)
        rcol = QVBoxLayout(right)
        rcol.setContentsMargins(0, 0, 0, 0)
        rcol.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_name = QLabel("", right)
        self.lbl_name.setObjectName("HistName")
        head.addWidget(self.lbl_name, 0, Qt.AlignBottom)
        self.lbl_place = QLabel("", right)
        self.lbl_place.setObjectName("HistPlace")
        head.addWidget(self.lbl_place, 0, Qt.AlignBottom)
        head.addStretch(1)
        self.lbl_value = QLabel("", right)
        head.addWidget(self.lbl_value)
        rcol.addLayout(head)

        sub = QHBoxLayout()
        sub.setSpacing(6)
        self.lbl_summary = QLabel("", right)
        self.lbl_summary.setObjectName("Hint")
        sub.addWidget(self.lbl_summary, 1)
        self._range_group = QButtonGroup(self)
        self._range_group.setExclusive(True)
        self._range_buttons: list[QPushButton] = []
        for i, (days, label) in enumerate(RANGES):
            btn = QPushButton(label, right)
            btn.setObjectName("Seg")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(days == 30)
            self._range_group.addButton(btn, i)
            self._range_buttons.append(btn)
            sub.addWidget(btn)
        self._range_group.idClicked.connect(self._on_range)
        rcol.addLayout(sub)

        self.chart = HistoryChart(palette, right)
        rcol.addWidget(self.chart, 3)

        self.table = QTreeWidget(right)
        self.table.setObjectName("HistoryTable")
        self.table.setRootIsDecorated(False)
        self.table.setIndentation(0)
        self.table.setUniformRowHeights(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setHeaderLabels(("日期", "读数", "变化"))
        self.table.setColumnCount(3)
        header = self.table.header()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 118)
        self.table.setColumnWidth(1, 96)
        rcol.addWidget(self.table, 2)
        col.addWidget(right, 1)

        self._fill_list()
        if self._rows:
            self.list.setCurrentRow(0)
        self._render()
        tab_focus_only(self)

    # -- 名单 ------------------------------------------------------------
    def _fill_list(self) -> None:
        for row in self._rows:
            item = QListWidgetItem(self.list)
            item.setSizeHint(_pick_size())
            # 行里的字是 ``WA_TransparentForMouseEvents``（要让点选落到列表上），
            # 所以 ``ElidedLabel`` 自己的 tooltip 永远等不到 hover——长设备名被
            # 省略号截掉之后，只能靠这一层列表项的 tooltip 把全名给出来。
            item.setToolTip("\n".join(p for p in (
                row.name, pick_meta(row), f"现在：{row.value_text or '—'}",
            ) if p))
            widget = _PickRow(row, self._p, self.list)
            self.list.setItemWidget(item, widget)

    def _on_pick(self, index: int) -> None:
        if 0 <= index < len(self._rows):
            self._index = index
        self._render()

    def _on_range(self, index: int) -> None:
        self._days = RANGES[index][0]
        self._render()

    # -- 渲染 ------------------------------------------------------------
    def _render(self) -> None:
        if not self._rows:
            self.lbl_name.setText("没有可看的监控项")
            self.lbl_place.setText("")
            self.lbl_value.setText("")
            self.lbl_summary.setText("先在耗材页添加一条监控项，配好属性之后才会开始记历史。")
            self.chart.set_data([], days=self._days)
            self.table.clear()
            return
        row = self._rows[self._index]
        series = self._history.get(row.item.id)
        self.lbl_name.setText(row.name)
        self.lbl_place.setText(pick_meta(row))
        self.lbl_value.setText(row.value_text or "—")
        color = row.color if (row.percent is not None or row.state_text) else self._p.text_mute
        self.lbl_value.setStyleSheet(
            f"color: {color}; font-size: 20px; font-weight: 600;"
        )

        points = history.window(series.points if series else [], self._days, self._today)
        is_level = bool(row.state_text) or row.item.low is not None
        note = ""
        if is_level:
            note = "这是档位类耗材（低 / 标准），没有百分比\n下面按天列出读到的档位"
        self.chart.set_data(
            points,
            warn=None if is_level else row.item.warn,
            crit=None if is_level else row.item.crit,
            days=self._days,
            today=self._today,
            note=note,
        )
        self._fill_table(points, row, is_level)
        self.lbl_summary.setText(self._summary(points, series, row, is_level))

    def _fill_table(self, points: list[history.Point], row, is_level: bool) -> None:
        self.table.clear()
        span = (history.days_between(points[0].date, points[-1].date)
                if len(points) > 1 else 0)
        steps = history.steps(points)
        for i in range(len(steps) - 1, -1, -1):
            point, delta = steps[i]
            older = steps[i - 1][0] if i else None
            if is_level:
                text = point.text or "—"
                # 档位项没有"差几个百分点"，但"哪一天从标准掉到低"才是要看的东西
                change = (f"{older.text} → {point.text}"
                          if older is not None and older.text != point.text else "—")
            else:
                text = point.text or _percent_text(point.percent)
                change = "—" if delta is None else f"{delta:+.0f}%"
            item = QTreeWidgetItem([_short_date(point.date, span), text, change])
            item.setToolTip(0, point.date)
            if is_level:
                item.setForeground(1, QColor(self._p.text))
            else:
                item.setForeground(1, QColor(self._level_color(row, point.percent)))
            if delta is not None:
                if delta > 0:
                    item.setForeground(2, QColor(theme.ACCENT_GREEN))
                elif delta < 0:
                    item.setForeground(2, QColor(self._p.text_soft))
                else:
                    item.setForeground(2, QColor(self._p.text_mute))
            elif change != "—":
                item.setForeground(2, QColor(self._p.text_soft))
            else:
                item.setForeground(2, QColor(self._p.text_mute))
            self.table.addTopLevelItem(item)

    def _level_color(self, row, percent: float | None) -> str:
        level = model.level_of(percent, row.item.warn, row.item.crit)
        return theme.CONSUMABLE_LEVEL_COLORS[model.level_color_key(level)]

    @staticmethod
    def _summary(points: list[history.Point], series, row, is_level: bool) -> str:
        total = len(series.points) if series else 0
        if not points:
            return "还没有记录 · 每天第一次读到读数时记一条"
        if is_level:
            return f"{len(points)} 天有记录（共 {total} 天）· 最近读到「{points[-1].text or '—'}」"
        numeric = [pt for pt in points if pt.percent is not None]
        if len(numeric) < 2:
            return f"{len(points)} 天有记录（共 {total} 天）"
        span = history.days_between(numeric[0].date, numeric[-1].date)
        rate = history.rate(numeric)
        first = numeric[0].percent or 0.0
        last = numeric[-1].percent or 0.0
        parts = [
            f"{_percent_text(first)} → {_percent_text(last)}",
            f"{len(numeric)} 天有记录（共 {total} 天）",
        ]
        if rate is not None and span > 0:
            parts.insert(1, f"日均 {rate:+.2f} 个百分点")
        return " · ".join(parts)


def _pick_size() -> QSize:
    """左列一行的尺寸：44px 是两行文字（13 + 11）加 12px 内边距的实测值。"""
    return QSize(PICK_W - 28, 56)
