"""有效覆盖核算：按路段与方向合并已确认读数，重叠部分只算一次。"""
from __future__ import annotations

from typing import Any, Iterable

from app.services.chainage import (
    clip_intervals,
    format_chainage,
    gaps_between,
    merge_intervals,
    normalize_direction,
    number,
    parse_chainage,
)
from app.store import store

CONFIRMED = "已确认"
WITHDRAWN = "已撤回"
PENDING = "待确认"
ORIGINAL = "原测"
SUPPLEMENT = "补测"
PLAN_NATURES = {"计划", "应测计划", "测量计划", "应测范围", "测量任务"}
DEFAULT_DIRECTION = "东行"


def text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def segment_key(row: dict[str, Any]) -> str:
    return text(row.get("路段编号"))


def same_segment(row: dict[str, Any], segment_id: str) -> bool:
    return segment_key(row).casefold() == text(segment_id).casefold()


def record_direction(row: dict[str, Any]) -> str:
    return normalize_direction(row.get("方向")) or DEFAULT_DIRECTION


def record_nature(row: dict[str, Any]) -> str:
    return text(row.get("测量性质")) or ORIGINAL


def record_extent(row: dict[str, Any]) -> tuple[float, float, str] | None:
    """返回 (起点米, 终点米, 桩号前缀)，无法解析或方向颠倒时返回 None。"""
    start = parse_chainage(row.get("起点桩号"))
    end = parse_chainage(row.get("终点桩号"))
    if start is None or end is None:
        return None
    if end[0] <= start[0]:
        return None
    return start[0], end[0], start[1] or end[1] or "K"


def resolve_target(segment_id: str) -> dict[str, Any] | None:
    """确定应测范围：优先路段划分，其次已登记的测量计划。

    同一路段存在多条路段记录时取最宽的一条；方向不单独定义范围，
    东西行共享同一应测里程，避免把两个方向混成一段连续覆盖。
    """
    candidates: list[tuple[float, float, str]] = []
    for row in store.rows("segment"):
        if not same_segment(row, segment_id):
            continue
        start = parse_chainage(row.get("起点桩号"))
        end = parse_chainage(row.get("终点桩号"))
        if start and end and end[0] > start[0]:
            candidates.append((start[0], end[0], start[1] or end[1] or "K"))
    if candidates:
        lo = min(item[0] for item in candidates)
        hi = max(item[1] for item in candidates)
        prefix = next(item[2] for item in candidates if item[0] == lo)
        return {"start": lo, "end": hi, "prefix": prefix, "source": "路段划分"}

    for row in store.rows("roughness"):
        if not same_segment(row, segment_id):
            continue
        if record_nature(row) not in PLAN_NATURES:
            continue
        extent = record_extent(row)
        if extent:
            return {
                "start": extent[0],
                "end": extent[1],
                "prefix": extent[2],
                "source": "测量计划",
            }
    return None


def _included(row: dict[str, Any], direction: str) -> bool:
    if row.get("status") != CONFIRMED:
        return False
    if record_nature(row) in PLAN_NATURES:
        return False
    return record_direction(row) == direction


def effective_rows(segment_id: str, direction: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in store.rows("roughness"):
        if not same_segment(row, segment_id):
            continue
        if not _included(row, direction):
            continue
        if record_extent(row) is None:
            continue
        rows.append(row)
    return sorted(rows, key=lambda row: record_extent(row)[0])


def _intervals(rows: Iterable[dict[str, Any]], target: dict[str, Any] | None):
    raw = [record_extent(row)[:2] for row in rows if record_extent(row)]
    if target:
        return clip_intervals(raw, target["start"], target["end"])
    return merge_intervals(raw)


def _withdrawn_payload(row: dict[str, Any]) -> dict[str, Any]:
    """撤回记录单独可追溯：保留桩号、状态变化与关联原测。"""
    extent = record_extent(row)
    return {
        "测量编号": row.get("测量编号"),
        "起点桩号": format_chainage(extent[0], extent[2]) if extent else str(row.get("起点桩号") or ""),
        "终点桩号": format_chainage(extent[1], extent[2]) if extent else str(row.get("终点桩号") or ""),
        "方向": record_direction(row),
        "测量性质": record_nature(row),
        "关联原测编号": row.get("关联原测编号", ""),
        "状态": row.get("status"),
        "撤回前状态": row.get("撤回前状态"),
        "撤回日期": row.get("撤回日期", ""),
    }


def _span_payload(intervals: list[tuple[float, float]], prefix: str) -> list[dict[str, Any]]:
    return [
        {
            "起点": format_chainage(start, prefix),
            "终点": format_chainage(end, prefix),
            "起点桩号": format_chainage(start, prefix),
            "终点桩号": format_chainage(end, prefix),
            "长度": number(end - start),
            "长度米": number(end - start),
        }
        for start, end in intervals
    ]


def coverage_report(segment_id: str, direction: str | None = None) -> dict[str, Any]:
    """计算某路段某方向的有效连续覆盖与缺口。

    只有“已确认”的同向读数计入覆盖；原测与补测合并后取并集，
    部分重叠的测量不会被重复累计。
    """
    direction = normalize_direction(direction) or DEFAULT_DIRECTION
    target = resolve_target(segment_id)
    rows = effective_rows(segment_id, direction)
    supplement_rows = [row for row in rows if record_nature(row) == SUPPLEMENT]

    withdrawn = [
        row for row in store.rows("roughness")
        if same_segment(row, segment_id)
        and record_direction(row) == direction
        and row.get("status") == WITHDRAWN
    ]

    if target:
        prefix = target["prefix"]
        covered = _intervals(rows, target)
        gaps = gaps_between(covered, target["start"], target["end"])
        target_length = number(target["end"] - target["start"])
        target_start = format_chainage(target["start"], prefix)
        target_end = format_chainage(target["end"], prefix)
        target_source = target["source"]
        has_target = True
    else:
        all_extents = [record_extent(row)[:2] for row in rows if record_extent(row)]
        if all_extents:
            lo = min(item[0] for item in all_extents)
            hi = max(item[1] for item in all_extents)
            prefix = record_extent(rows[0])[2] if rows else "K"
            covered = merge_intervals(all_extents)
            gaps = []
            target_length = number(hi - lo)
            target_start = format_chainage(lo, prefix)
            target_end = format_chainage(hi, prefix)
            target_source = "按已测范围推定"
        else:
            prefix = "K"
            covered = []
            gaps = []
            target_length = 0
            target_start = ""
            target_end = ""
            target_source = "未登记应测路段"
        has_target = False

    covered_length = number(sum(end - start for start, end in covered))
    gap_length = number(sum(end - start for start, end in gaps))
    receipts = [
        row for row in store.rows("survey_receipt")
        if same_segment(row, segment_id) and record_direction(row) == direction
    ]
    active_receipt = next(
        (row for row in reversed(receipts) if row.get("回执状态") == "已生效"), None
    )
    latest_receipt = receipts[-1] if receipts else None

    complete = bool(has_target) and not gaps
    needs_receipt = bool(supplement_rows)
    receipt_ok = active_receipt is not None
    can_sign = complete and (receipt_ok if needs_receipt else True)

    if not complete:
        if not has_target:
            reason = "未登记应测范围，无法判断连续覆盖"
        else:
            reason = "应测路段仍有未覆盖区间，需补测后再确认"
    elif needs_receipt and not receipt_ok:
        reason = "缺少已生效的路段补测回执，需核验连续覆盖"
    else:
        reason = ""

    return {
        "路段编号": segment_id,
        "方向": direction,
        "应测起点": target_start,
        "应测终点": target_end,
        "应测长度": target_length,
        "有效覆盖长度": covered_length,
        "缺口长度": gap_length,
        "缺口数量": len(gaps),
        "覆盖区间": _span_payload(covered, prefix),
        "缺口区间": _span_payload(gaps, prefix),
        "有效测量": [
            {
                "测量编号": row.get("测量编号"),
                "起点桩号": format_chainage(record_extent(row)[0], record_extent(row)[2]),
                "终点桩号": format_chainage(record_extent(row)[1], record_extent(row)[2]),
                "测量性质": record_nature(row),
                "方向": record_direction(row),
                "IRI值": row.get("IRI值"),
            }
            for row in rows
        ],
        "补测测量": [
            {
                "测量编号": row.get("测量编号"),
                "起点桩号": format_chainage(record_extent(row)[0], record_extent(row)[2]),
                "终点桩号": format_chainage(record_extent(row)[1], record_extent(row)[2]),
                "关联原测编号": row.get("关联原测编号"),
            }
            for row in supplement_rows
        ],
        "原测测量": [
            {
                "测量编号": row.get("测量编号"),
                "起点桩号": format_chainage(record_extent(row)[0], record_extent(row)[2]),
                "终点桩号": format_chainage(record_extent(row)[1], record_extent(row)[2]),
                "关联原测编号": row.get("关联原测编号"),
            }
            for row in rows if record_nature(row) == ORIGINAL
        ],
        "撤回测量": [
            _withdrawn_payload(row)
            for row in withdrawn
        ],
        "补测回执编号": (active_receipt or latest_receipt or {}).get("回执编号", ""),
        "回执状态": (active_receipt or latest_receipt or {}).get("回执状态", "无"),
        "已生效回执": bool(active_receipt),
        "连续覆盖": complete,
        "可签字": can_sign,
        "缺少应测范围": not has_target,
        "目标来源": target_source,
        "签字要求": reason,
        # 英文别名，方便其他调用方直接取用。
        "segment_id": segment_id,
        "direction": direction,
        "target_length": target_length,
        "covered_length": covered_length,
        "gap_length": gap_length,
        "gaps": _span_payload(gaps, prefix),
        "can_sign": can_sign,
    }


def supplement_intervals(segment_id: str, direction: str) -> list[tuple[float, float]]:
    target = resolve_target(segment_id)
    rows = [row for row in effective_rows(segment_id, direction)
            if record_nature(row) == SUPPLEMENT]
    return _intervals(rows, target)


def _receipt_fields(row: dict[str, Any], report: dict[str, Any],
                   supplement_rows: list[dict[str, Any]]) -> None:
    prefix = "K"
    if report["应测起点"]:
        prefix = report["应测起点"][0].upper() if report["应测起点"][0].isalpha() else "K"
    covered_spans = _span_payload(supplement_intervals(report["路段编号"], report["方向"]), prefix)
    retest_length = number(sum(span["长度"] for span in covered_spans))
    gaps = report["缺口区间"]
    history = list(row.get("签发记录") or [])
    if report["连续覆盖"]:
        history.append({
            "覆盖状态": "连续覆盖",
            "有效覆盖长度": report["有效覆盖长度"],
            "缺口长度": 0,
        })
    row.update({
        "路段编号": report["路段编号"],
        "方向": report["方向"],
        "补测编号": "、".join(str(item.get("测量编号", "")) for item in supplement_rows),
        "关联原测编号": "、".join(sorted({
            str(item.get("关联原测编号", "")) for item in supplement_rows
            if item.get("关联原测编号")
        })),
        "应测起点桩号": report["应测起点"],
        "应测终点桩号": report["应测终点"],
        "应测长度": report["应测长度"],
        "复测覆盖长度": retest_length,
        "有效覆盖长度": report["有效覆盖长度"],
        "缺口长度": report["缺口长度"],
        "缺口明细": "；".join(
            f"{gap['起点']}~{gap['终点']}（{gap['长度']}米）" for gap in gaps
        ) or "无",
        "覆盖状态": "连续覆盖" if report["连续覆盖"] else "缺段",
        # 回执不会因原测撤回被删除；覆盖变动时保留复测明细并转为待补齐。
        "回执状态": "已生效" if report["连续覆盖"] else "待补齐",
        "覆盖区间": "；".join(
            f"{span['起点']}~{span['终点']}" for span in report["覆盖区间"]
        ) or "无",
        "驳回原因": "" if report["连续覆盖"] else "实际连续覆盖不足",
        "签发记录": history,
        "status": "已生效" if report["连续覆盖"] else "待补齐",
        "pending": not report["连续覆盖"],
        "abnormal": not report["连续覆盖"],
    })
    row.setdefault("负责人", "")


def upsert_receipt(segment_id: str, direction: str, actor: str = "") -> dict[str, Any] | None:
    """按补测确认结果登记/更新路段补测回执。

    只在补测被确认时调用；原测撤回不会触发回执重算，已有回执保留，
    避免完整复测证明随原测撤回一起消失。
    """
    report = coverage_report(segment_id, direction)
    if report["缺少应测范围"]:
        return None
    supplements = effective_rows(segment_id, report["方向"])
    supplements = [row for row in supplements if record_nature(row) == SUPPLEMENT]
    if not supplements:
        return None

    rows = store.rows("survey_receipt")
    receipt = next(
        (row for row in reversed(rows)
         if same_segment(row, segment_id)
         and record_direction(row) == report["方向"]
         and row.get("回执状态") not in ("已失效", "已撤回")),
        None,
    )
    if receipt is None:
        receipt_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        receipt = {
            "id": receipt_id,
            "回执编号": f"RCPT-{receipt_id:04d}",
            "status": "待补齐",
            "pending": True,
            "abnormal": False,
            "负责人": actor,
            "附注": "",
        }
        rows.append(receipt)
    _receipt_fields(receipt, report, supplements)
    if actor:
        receipt["负责人"] = actor
    store.put_rows("survey_receipt", rows)
    return receipt


def refresh_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """回执复核：按当前已确认测量重新核验连续覆盖。

    已签发的覆盖结果保留在“签发记录”中；原测撤回只把回执转为待补齐，
    不会删除回执，也不会抹掉已有的复测证明。
    """
    report = coverage_report(segment_key(receipt), record_direction(receipt))
    supplements = [row for row in effective_rows(segment_key(receipt), report["方向"])
                   if record_nature(row) == SUPPLEMENT]
    _receipt_fields(receipt, report, supplements)
    return receipt


def stale_receipts(segment_id: str, direction: str) -> list[dict[str, Any]]:
    """原测撤回后需要重算的既有回执。"""
    return [
        row for row in store.rows("survey_receipt")
        if same_segment(row, segment_id)
        and record_direction(row) == direction
        and row.get("回执状态") not in ("已失效", "已撤回")
    ]


def pending_reviews(segment_id: str | None = None,
                    direction: str | None = None) -> list[dict[str, Any]]:
    """生成路况评级待复核清单：按路段与方向列出仍未连续覆盖的缺口。"""
    targets: list[tuple[str, str]] = []
    for row in store.rows("grade"):
        if segment_id and not same_segment(row, segment_id):
            continue
        key = (segment_key(row), normalize_direction(row.get("方向")) or DEFAULT_DIRECTION)
        if key not in targets:
            targets.append(key)
    for row in store.rows("roughness"):
        if segment_id and not same_segment(row, segment_id):
            continue
        key = (segment_key(row), record_direction(row))
        if key not in targets:
            targets.append(key)
    for row in store.rows("survey_receipt"):
        if segment_id and not same_segment(row, segment_id):
            continue
        key = (segment_key(row), record_direction(row))
        if key not in targets:
            targets.append(key)

    grade_rows = store.rows("grade")
    items: list[dict[str, Any]] = []
    for segment, dir_name in targets:
        if direction and normalize_direction(direction) != dir_name:
            continue
        if not segment:
            continue
        report = coverage_report(segment, dir_name)
        if report["缺少应测范围"] or not report["缺口区间"]:
            continue
        linked = next(
            (row for row in grade_rows
             if same_segment(row, segment)
             and (normalize_direction(row.get("方向")) or DEFAULT_DIRECTION) == dir_name),
            {},
        )
        first = report["缺口区间"][0]
        item_id = len(items) + 1
        reasons: list[str] = []
        if report["撤回测量"]:
            reasons.append("原测撤回后未复测")
        reasons.append("应测路段内尚无已确认的同向读数")
        items.append({
            "id": item_id,
            "复核编号": f"REVIEW-{item_id:04d}",
            "评级编号": linked.get("评级编号", ""),
            "评级记录id": linked.get("id"),
            "路段编号": segment,
            "方向": dir_name,
            "应测长度": report["应测长度"],
            "有效覆盖长度": report["有效覆盖长度"],
            "缺口长度": report["缺口长度"],
            "缺口数量": report["缺口数量"],
            "缺口起点": first["起点"],
            "缺口终点": first["终点"],
            "缺口明细": "；".join(
                f"{gap['起点']}~{gap['终点']}（{gap['长度']}米）"
                for gap in report["缺口区间"]
            ),
            "缺口区间": report["缺口区间"],
            "缺口原因": "；".join(reasons),
            "覆盖状态": "缺段",
            "补测回执编号": report["补测回执编号"],
            "补测入口": {
                "模块": "roughness",
                "动作": "登记补测",
                "路段编号": segment,
                "方向": dir_name,
                "建议起点桩号": first["起点"],
                "建议终点桩号": first["终点"],
            },
            "可签字": False,
            "状态": "待复核",
        })
    return items
