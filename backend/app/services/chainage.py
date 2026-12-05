"""桩号解析与区间合并：覆盖核算只按实际连续里程计，不重复累计重叠部分。"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 支持 K7+000、7+000、K7+000.5、7000 等写法。
_CHAINAGE = re.compile(r"^\s*([A-Za-z]{0,4})\s*(\d+)\s*\+\s*(\d+(?:\.\d+)?)\s*$")
_PLAIN = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_chainage(value: Any) -> tuple[float, str] | None:
    """把桩号转换成米，同时保留前缀（通常是 K）。无法识别时返回 None。"""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value), ""
    text = str(value).strip()
    if not text:
        return None
    match = _CHAINAGE.match(text)
    if match:
        prefix, kilometre, metre = match.groups()
        return float(kilometre) * 1000 + float(metre), prefix.upper()
    match = _PLAIN.match(text)
    if match:
        return float(match.group(1)), ""
    # 仅写 K7 时按公里整数处理。
    match = re.match(r"^\s*([A-Za-z]{0,4})\s*(\d+)\s*$", text)
    if match:
        return float(match.group(2)) * 1000, match.group(1).upper()
    return None


def format_chainage(meters: float, prefix: str = "K") -> str:
    """把米数格式化为桩号，跨公里时自动进位。"""
    if meters is None:
        return ""
    prefix = (prefix or "K").upper()
    kilometre = int(meters // 1000)
    metre = meters - kilometre * 1000
    if abs(metre - round(metre)) < 1e-9:
        metre_text = f"{int(round(metre)):03d}"
    else:
        metre_text = f"{metre:04.1f}".rstrip("0").rstrip(".")
        if len(metre_text.split(".")[0]) < 3:
            metre_text = "0" + metre_text
    return f"{prefix}{kilometre}+{metre_text}"


def number(value: float) -> int | float:
    """整数里程输出整数，避免 300.0 这类无意义的小数。"""
    if value is None:
        return 0
    rounded = round(value, 2)
    return int(rounded) if abs(rounded - int(rounded)) < 1e-9 else rounded


def normalize_direction(value: Any) -> str:
    """把方向写法归一；未知写法原样保留，避免把两个方向混在一起。"""
    text = str(value or "").strip().upper()
    aliases = {
        "东": "东行", "东向": "东行", "东行": "东行", "EAST": "东行", "E": "东行",
        "西": "西行", "西向": "西行", "西行": "西行", "WEST": "西行", "W": "西行",
        "上行": "上行", "下行": "下行", "S": "上行", "N": "下行",
    }
    return aliases.get(text, str(value or "").strip())


def merge_intervals(intervals: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """合并重叠或首尾相接的区间；重叠读数只保留一份。"""
    cleaned = sorted((min(a, b), max(a, b)) for a, b in intervals if a != b)
    merged: list[list[float]] = []
    for start, end in cleaned:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def clip_intervals(
    intervals: Iterable[tuple[float, float]], start: float, end: float
) -> list[tuple[float, float]]:
    """只保留应测范围内的部分，超出范围的读数不计入覆盖。"""
    result: list[tuple[float, float]] = []
    for left, right in merge_intervals(intervals):
        left, right = max(left, start), min(right, end)
        if right > left:
            result.append((left, right))
    return merge_intervals(result)


def gaps_between(
    covered: Iterable[tuple[float, float]], start: float, end: float
) -> list[tuple[float, float]]:
    """按连续覆盖找出应测范围内的缺口。"""
    gaps: list[tuple[float, float]] = []
    cursor = start
    for left, right in covered:
        if left > cursor:
            gaps.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < end:
        gaps.append((cursor, end))
    return gaps


def overlap(left: tuple[float, float], right: tuple[float, float]) -> bool:
    return min(left[1], right[1]) > max(left[0], right[0])
