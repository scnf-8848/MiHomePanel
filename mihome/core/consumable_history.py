# SPDX-License-Identifier: GPL-3.0-or-later
"""耗材消耗历史：**每天一条**读数，用来回答"这个滤芯掉得快不快"。

卡片只告诉你"现在剩 37%"，答不了"上周还是 52%，这个速度还能用几天"。所以这里
按天攒一条时间序列，给耗材页的「消耗历史」窗画折线 + 列明细。

五条刻意的选择：

1. **一天只记一条，取当天第一次读到的值**。耗材是按周 / 按月变化的量，一天多次采样
   只会把文件撑大、把折线画成锯齿；而"第一次读到的值"在程序常驻时天然落在零点后
   十几分钟（定时器见 ``ui/consumables_page.py`` 的 ``_hist_timer``），采样时刻反而
   比"值变化时才记"更稳定——后者会让"一整天没变"的日子直接缺一条，折线上看不出
   是"没消耗"还是"程序没开"。
2. **只记在线设备**。离线时 ``DeviceState.get`` 拿到的是云端缓存里的旧值，照样能
   画出一条平线，但那是"没有数据"不是"没有消耗"。空一天比一条假数据诚实。
3. **键是 ``did:siid.piid``**（和监控项 id 同源）。改名、改阈值、删了再加回来都还能
   接上原来的曲线——用户问的正是"这台设备这个量"的历史，不是"这条配置"的历史。
4. **数值项与档位项分开存**。枚举耗材（洗衣液「低 / 标准」）没有百分比，``percent``
   留 ``None``，只存当天的档位文字；界面只列表格、不画折线（两档之间的"50%"是折算
   出来的，画成曲线会被读成"还剩一半"）。
5. **保留两年**（``KEEP_DAYS``）。除湿机、加湿器这类季节性耗材要跨年才看得出规律；
   按天裁剪（不是按条数），因为缺天的序列按条数裁会悄悄留下更老的点。

落盘一个 JSON：``<data>/consumable_history.json``。放 ``data/`` 不放 ``cache/``：
这份序列**云端不给**，删了就永远补不回来（和设备档案同一条理由，见
``core/paths.py`` 的 ``devices_dir``）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import applog, paths

#: 落盘文件名（``<data>/`` 下）。
HISTORY_FILE = "consumable_history.json"
#: 文件结构版本。加字段不一定要升，改结构才升；读的时候只认 ``items`` 这一层。
HISTORY_VERSION = 1
#: 保留多少天。两年：季节性设备（除湿机 / 加湿器）跨年才看得出规律。
KEEP_DAYS = 730


def history_path() -> Path:
    """历史文件路径。和 ``prefs.json`` 同级（不可重建的用户数据）。"""
    return paths.data_dir() / HISTORY_FILE


def today_text() -> str:
    """今天的 ``YYYY-MM-DD``。**只在这一处取当前日期**，测试传日期进来。"""
    return datetime.now().strftime("%Y-%m-%d")


def parse_date(text: Any) -> date | None:
    if not isinstance(text, str) or len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def days_between(start: str, end: str) -> int:
    """两个日期字符串相差几天。任一端不合法返回 0（调用方按"同一天"处理）。"""
    a, b = parse_date(start), parse_date(end)
    if a is None or b is None:
        return 0
    return (b - a).days


@dataclass(slots=True)
class Point:
    """某一天的读数。``percent`` 为空表示这条量不是百分比（枚举档位）。"""

    date: str
    percent: float | None = None
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        # 键名压到一个字母：两年 × 十几条监控项，文件别为了好看胖一圈
        out: dict[str, Any] = {"d": self.date}
        if self.percent is not None:
            out["p"] = round(float(self.percent), 1)
        if self.text:
            out["t"] = self.text
        return out

    @classmethod
    def from_raw(cls, raw: Any) -> Point | None:
        if not isinstance(raw, dict):
            return None
        day = raw.get("d")
        if parse_date(day) is None:
            return None
        percent = raw.get("p")
        if percent is not None:
            try:
                percent = float(percent)
            except (TypeError, ValueError):
                percent = None
        return cls(date=str(day), percent=percent, text=str(raw.get("t") or ""))


@dataclass(slots=True)
class Series:
    """一条监控项的历史。``name`` / ``device`` / ``place`` 只是**兜底快照**：

    窗里的名字优先取当前配置（改过名要显示新名），存一份是为了设备被删之后
    JSON 里还看得出这条是谁的。**别把它当权威**，也别用它反查设备。
    """

    cid: str
    name: str = ""
    device: str = ""
    place: str = ""
    points: list[Point] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "device": self.device,
            "place": self.place,
            "points": [p.to_dict() for p in self.points],
        }


def load(path: Path | None = None) -> dict[str, Series]:
    """读历史。读不出来 / 结构不对一律当**空历史**，不抛异常。

    历史是锦上添花的东西：文件坏了只该让折线消失，不该让耗材页打不开。
    """
    target = path or history_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        payload = json.loads(raw)
    except ValueError:
        applog.log("consumables", f"消耗历史不是合法 JSON，当空历史：{target}")
        return {}
    if not isinstance(payload, dict):
        return {}
    items = payload.get("items")
    if not isinstance(items, dict):
        return {}
    out: dict[str, Series] = {}
    for cid, row in items.items():
        if not isinstance(cid, str) or not isinstance(row, dict):
            continue
        by_date: dict[str, Point] = {}
        for raw_point in row.get("points") or []:
            point = Point.from_raw(raw_point)
            if point is None:
                continue
            # 同一天写了多条（老文件 / 手工改过）：留最后写进去的那条
            by_date[point.date] = point
        if not by_date:
            continue  # 空序列不留：删掉的监控项别在文件里一直占位
        out[cid] = Series(
            cid=cid,
            name=str(row.get("name") or ""),
            device=str(row.get("device") or ""),
            place=str(row.get("place") or ""),
            points=[by_date[d] for d in sorted(by_date)],
        )
    return out


def save(items: dict[str, Series], path: Path | None = None) -> bool:
    """写回整份历史。返回是否落盘成功（失败只记日志，绝不抛）。"""
    target = path or history_path()
    payload = {
        "version": HISTORY_VERSION,
        "items": {cid: s.to_dict() for cid, s in items.items() if s.points},
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
        return True
    except OSError as exc:
        # 和 prefs 同一条兜底：杀软 / 同步盘占着文件时 os.replace 会失败，
        # 退回直接覆盖，至少别让今天这条丢掉。
        applog.log("consumables", f"消耗历史原子写入失败（{exc!r}），改试直接覆盖 {target}")
        try:
            target.write_text(text, encoding="utf-8")
            return True
        except OSError as exc2:
            applog.log("consumables", f"消耗历史写不进去（{exc2!r}）：{target}")
            return False


def record(
    items: dict[str, Series],
    cid: str,
    day: str,
    percent: float | None = None,
    text: str = "",
    *,
    name: str = "",
    device: str = "",
    place: str = "",
    keep_days: int = KEEP_DAYS,
) -> bool:
    """记一条。**当天已经有一条就直接返回 ``False``**（一天只留第一次读到的值）。

    返回值 = "要不要落盘"：调用方攒一轮，只有出现新点时写一次文件。
    日期比最后一条更早（系统时间被往回拨）时按日期插到中间，不覆盖已有记录，
    也不让后续的真日期一直被挡在门外。
    """
    if parse_date(day) is None:
        return False
    series = items.get(cid)
    if series is None:
        series = items[cid] = Series(cid=cid)
    if name:
        series.name = name
    if device:
        series.device = device
    if place:
        series.place = place

    points = series.points
    if points and points[-1].date == day:
        return False
    point = Point(day, None if percent is None else round(float(percent), 1), str(text or ""))
    if not points or points[-1].date < day:
        points.append(point)
    else:
        index = len(points)
        for i, old in enumerate(points):
            if old.date == day:
                return False
            if old.date > day:
                index = i
                break
        points.insert(index, point)

    if keep_days > 0:
        start = parse_date(day)
        if start is not None:
            # ``keep_days`` 是"保留多少天（含今天）"，所以最早那天是 day-(n-1)。
            # 按**日期**裁，不按条数：缺天的序列按条数会留下更老的点。
            oldest = (start - timedelta(days=keep_days - 1)).isoformat()
            while points and points[0].date < oldest:
                points.pop(0)
    return True


def window(points: list[Point], days: int | None, today: str | None = None) -> list[Point]:
    """取最近 ``days`` 天（含今天）。``days`` 为 ``None`` / 0 = 全部。"""
    if not days or days <= 0:
        return list(points)
    anchor = parse_date(today or today_text())
    if anchor is None:
        return list(points)
    start = (anchor - timedelta(days=days - 1)).isoformat()
    return [p for p in points if p.date >= start]


def steps(points: list[Point]) -> list[tuple[Point, float | None]]:
    """每一点与它前面那条的差（百分点）。第一条是 ``None``（没有"上一条"）。

    档位项（``percent`` 为空）的差恒为 ``None``：那两档之间没有可比的数。
    """
    out: list[tuple[Point, float | None]] = []
    prev: float | None = None
    for point in points:
        delta = None
        if prev is not None and point.percent is not None:
            delta = round(point.percent - prev, 1)
        out.append((point, delta))
        if point.percent is not None:
            prev = point.percent
    return out


def rate(points: list[Point]) -> float | None:
    """日均变化（百分点 / 天）。少于两条数值点、或首尾同一天时返回 ``None``。"""
    numeric = [p for p in points if p.percent is not None]
    if len(numeric) < 2:
        return None
    span = days_between(numeric[0].date, numeric[-1].date)
    if span <= 0:
        return None
    return (float(numeric[-1].percent) - float(numeric[0].percent)) / span


__all__ = [
    "HISTORY_FILE",
    "HISTORY_VERSION",
    "KEEP_DAYS",
    "Point",
    "Series",
    "days_between",
    "history_path",
    "load",
    "parse_date",
    "rate",
    "record",
    "save",
    "steps",
    "today_text",
    "window",
]
