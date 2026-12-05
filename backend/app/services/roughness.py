"""平整度测量领域服务：按有效覆盖识别应测路段的缺段，并支持接续补测。

新增的字段与动作只在平整度模块生效：
- 路段编号 / 方向 / 起点桩号 / 终点桩号：把读数落到应测路段的具体里程上；
- 测量性质：原测或补测，补测需关联原测编号；
- 按有效覆盖计算覆盖长度与缺口，只有已确认的同向读数形成有效覆盖；
- 未覆盖结果落到路况评级待复核清单，缺段保留补测入口。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.chainage import (
    format_chainage,
    normalize_direction,
    number,
    parse_chainage,
)
from app.services.coverage import (
    DEFAULT_DIRECTION,
    ORIGINAL,
    PLAN_NATURES,
    SUPPLEMENT,
    coverage_report,
    pending_reviews,
    record_direction,
    record_extent,
    record_nature,
    refresh_receipt,
    resolve_target,
    segment_key,
    stale_receipts,
    upsert_receipt,
)
from app.store import store

STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
ACTION_RULES = {
    "平整确认": "已确认",
    "提交确认": "待确认",
    "撤回记录": "已撤回",
    "登记补测": "待确认",
    "补测确认": "已确认",
    "确认有效": "已确认",
}


class RoughnessService(BaseModuleService):
    MODULE = "roughness"
    ENTITY = "平整度"
    OPERATION_TERM = "平整确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "测量编号", "路段编号", "方向", "起点桩号", "终点桩号",
        "IRI值", "测量长度", "测量性质", "关联原测编号", "评定结果", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["测量编号", "IRI值"]
    STATUS_ORDER = STATUS_ORDER
    ACTION_RULES = ACTION_RULES
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ 登记
    def _create_entry(self, values: dict[str, Any]):
        prepared = dict(values)
        segment = str(prepared.get("路段编号") or "").strip()
        direction = normalize_direction(prepared.get("方向")) or DEFAULT_DIRECTION
        prepared["方向"] = direction
        nature = str(prepared.get("测量性质") or "").strip() or ORIGINAL
        prepared["测量性质"] = nature

        start = parse_chainage(prepared.get("起点桩号"))
        end = parse_chainage(prepared.get("终点桩号"))
        if start and not end and prepared.get("测量长度") not in (None, ""):
            length = _to_metres(prepared.get("测量长度"))
            if length is not None:
                prefix = start[1] or "K"
                end = (start[0] + length, prefix)
                prepared["终点桩号"] = format_chainage(end[0], prefix)
        if start and end and not prepared.get("测量长度"):
            prepared["测量长度"] = number(end[0] - start[0])

        if start and end:
            if end[0] <= start[0]:
                return None, ["终点桩号"]
            prepared["起点桩号"] = format_chainage(start[0], start[1] or end[1] or "K")
            prepared["终点桩号"] = format_chainage(end[0], start[1] or end[1] or "K")
            if not prepared.get("测量长度"):
                prepared["测量长度"] = number(end[0] - start[0])
        elif not prepared.get("测量长度"):
            # 没有桩号时保留原有录入要求，避免计划类记录被无谓拦截。
            return None, ["起点桩号/终点桩号或测量长度"]

        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(prepared.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        if nature == SUPPLEMENT:
            if not prepared.get("关联原测编号"):
                return None, ["关联原测编号"]
            link = str(prepared["关联原测编号"]).strip()
            if not any(
                str(row.get("测量编号", "")).strip() == link
                and segment_key(row).casefold() == segment.casefold()
                for row in store.rows("roughness")
            ):
                return None, ["关联原测编号"]

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: prepared.get(field) for field in self.LIST_FIELDS})
        entry["起点桩号"] = prepared.get("起点桩号")
        entry["终点桩号"] = prepared.get("终点桩号")
        entry["路段编号"] = segment
        entry["方向"] = direction
        entry["测量性质"] = nature
        entry["测量长度"] = prepared.get("测量长度")
        entry["status"] = STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        # 新读数登记即回算覆盖提示；只有确认后的有效覆盖才算完成。
        self._compute_hint(entry)
        return entry, []

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        """读取时按当前有效覆盖刷新提示，避免看到确认前的旧缺口。"""
        items, total = super().list_entries(
            filters=filters, keyword=keyword, status=status, page=page, size=size)
        for row in items:
            self._compute_hint(row)
        return items, total

    # ------------------------------------------------------------------ 动作
    def _run_action(self, entry_id: int, action: str):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "登记补测":
            return self._schedule_supplement(entry)
        if action == "补测确认":
            return self._confirm_supplement(entry)
        if action == "确认有效":
            return self._confirm_valid(entry)

        target = ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        previous_status = entry.get("status")
        entry["status"] = target
        entry["pending"] = target not in ("已确认", STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "撤回记录":
            entry["撤回前状态"] = previous_status
        elif previous_status == "已撤回" and target != "已撤回":
            entry.pop("撤回前状态", None)
        self._compute_hint(entry)
        self.after_action(entry, action)
        return entry, f"{self.ENTITY}已{action}"

    def _schedule_supplement(self, entry):
        """按本次办理续派剩余缺口；只生成补测入口，不预先算作已覆盖。"""
        segment = segment_key(entry)
        if not segment:
            return None, "缺少路段编号，无法派发补测"
        direction = record_direction(entry)
        report = coverage_report(segment, direction)
        if report["缺少应测范围"]:
            return None, f"路段 {segment} 未登记应测范围，无法识别缺段"
        gaps = report["缺口区间"]
        if not gaps:
            return None, f"路段 {segment} {direction} 已连续覆盖，没有可派发的缺口"
        reason = "原测撤回后剩余缺口" if report["撤回测量"] else "应测路段存在未测区间"
        return {
            "空操作": True,
            "动作": "登记补测",
            "路段编号": segment,
            "方向": direction,
            "关联原测编号": entry.get("测量编号", ""),
            "缺口原因": reason,
            "缺口明细": "；".join(
                f"{gap['起点']}~{gap['终点']}（{gap['长度']}米）" for gap in gaps
            ),
            "补测入口": {
                "模块": "roughness",
                "建议填法": {
                    "路段编号": segment,
                    "方向": direction,
                    "测量性质": SUPPLEMENT,
                    "关联原测编号": entry.get("测量编号", ""),
                },
                "缺口区间": gaps,
            },
            "覆盖": report,
        }, f"已按 {segment} {direction} 剩余缺口生成补测入口"

    def _confirm_supplement(self, entry):
        segment = segment_key(entry)
        if not segment:
            return None, "缺少路段编号，无法核验补测覆盖"
        if record_nature(entry) != SUPPLEMENT:
            return None, "只有测量性质为“补测”的记录可以执行补测确认"
        target = resolve_target(segment)
        if target is None:
            return None, f"路段 {segment} 未登记应测范围，无法核验连续覆盖"
        extent = record_extent(entry)
        if extent is None:
            return None, "补测缺少有效起止桩号，无法核验连续覆盖"
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        receipt = upsert_receipt(segment, record_direction(entry), entry.get("负责人", ""))
        report = coverage_report(segment, record_direction(entry))
        self._compute_hint(entry)
        message = (
            f"补测已确认，连续覆盖 {report['有效覆盖长度']} 米"
            if report["连续覆盖"]
            else f"补测已确认，仍缺 {report['缺口长度']} 米"
        )
        if receipt:
            message += f"，路段补测回执 {receipt['回执编号']} 已{'生效' if receipt['回执状态'] == '已生效' else '待补齐'}"
        return entry, message

    def _confirm_valid(self, entry):
        """确认有效：只有实际连续覆盖达标且回执已生效时才允许。"""
        segment = segment_key(entry)
        if not segment:
            return None, "缺少路段编号，无法核验连续覆盖"
        report = coverage_report(segment, record_direction(entry))
        if report["缺少应测范围"]:
            return None, f"路段 {segment} 未登记应测范围，无法核验连续覆盖"
        if not report["连续覆盖"]:
            return None, (
                f"路段 {segment} {report['方向']} 仅连续覆盖 {report['有效覆盖长度']} 米，"
                f"仍缺 {report['缺口长度']} 米，不能确认有效"
            )
        active = store.rows("survey_receipt")
        receipt = next(
            (row for row in active
             if segment_key(row) == segment
             and record_direction(row) == report["方向"]
             and row.get("回执状态") == "已生效"),
            None,
        )
        if record_nature(entry) == SUPPLEMENT and receipt is None:
            return None, "缺少已生效的路段补测回执，需先核验连续覆盖"
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        update_receipt_after_confirmation(segment, report["方向"], entry.get("负责人", ""))
        return entry, f"已确认有效，连续覆盖 {report['有效覆盖长度']} 米"

    def after_action(self, entry, action):
        """原测撤回/恢复后同步相关计划与回执，但绝不删除已存在的补测回执。"""
        segment = segment_key(entry)
        if not segment:
            return
        if action in ("平整确认", "补测确认", "提交确认", "撤回记录", "恢复确认"):
            self._compute_hint(entry)
        if record_nature(entry) in PLAN_NATURES:
            return
        if action in ("撤回记录", "平整确认", "提交确认", "恢复确认"):
            update_linked_plan(segment, record_direction(entry))
            refresh_stale_receipts(segment, record_direction(entry))

    def _compute_hint(self, entry: dict[str, Any]) -> dict[str, Any]:
        """登记/确认时按当前有效覆盖回算覆盖提示。"""
        segment = segment_key(entry)
        if not segment:
            return {"可计算": False, "说明": "缺少路段编号，无法核算覆盖"}
        report = coverage_report(segment, record_direction(entry))
        entry["覆盖提示"] = {
            "可计算": not report["缺少应测范围"],
            "路段编号": segment,
            "方向": record_direction(entry),
            "应测长度": report["应测长度"],
            "有效覆盖长度": report["有效覆盖长度"],
            "缺口长度": report["缺口长度"],
            "缺口区间": report["缺口区间"],
            "覆盖状态": "连续覆盖" if report["连续覆盖"] else "缺段",
            "可签字": report["可签字"],
        }
        entry["有效覆盖长度"] = report["有效覆盖长度"]
        entry["缺口长度"] = report["缺口长度"]
        entry["覆盖状态"] = "连续覆盖" if report["连续覆盖"] else "缺段"
        return entry["覆盖提示"]

    # ------------------------------------------------------------------ 查询
    def coverage_snapshot(self, entry: dict[str, Any]) -> dict[str, Any]:
        extent = record_extent(entry)
        if extent is None:
            return {"可计算": False, "说明": "缺少有效起止桩号"}
        report = coverage_report(segment_key(entry), record_direction(entry))
        mine = (extent[0], extent[1])
        gaps = report["缺口区间"]
        overlapped = [
            gap for gap in gaps
            if min(mine[1], parse_chainage(gap["终点桩号"])[0]) > max(
                mine[0], parse_chainage(gap["起点桩号"])[0])
        ]
        return {
            "可计算": True,
            "路段编号": segment_key(entry),
            "方向": record_direction(entry),
            "应测长度": report["应测长度"],
            "有效覆盖长度": report["有效覆盖长度"],
            "缺口长度": report["缺口长度"],
            "缺口区间": gaps,
            "本段覆盖缺口": bool(overlapped),
        }

    def coverage(self, segment_id: str, direction: str | None = None) -> dict[str, Any]:
        return coverage_report(segment_id, direction)

    def pending_reviews(self, segment_id: str | None = None,
                        direction: str | None = None) -> list[dict[str, Any]]:
        return pending_reviews(segment_id, direction)

    def receipt_for(self, segment_id: str, direction: str | None = None) -> dict[str, Any] | None:
        direction = normalize_direction(direction) or DEFAULT_DIRECTION
        rows = [
            row for row in store.rows("survey_receipt")
            if segment_key(row) == segment_id and record_direction(row) == direction
        ]
        return rows[-1] if rows else None


def _to_metres(value: Any) -> float | None:
    try:
        return float(str(value).strip().removesuffix("米").removesuffix("m"))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------- 计划同步
def update_linked_plan(segment: str, direction: str) -> None:
    """把既有有效测段与补测结果关联回原路段计划；缺段写明原因并保留补测入口。

    只重算计划行的说明字段，不删除任何测量记录，也不改动测量状态。
    """
    report = coverage_report(segment, direction)
    rows = store.rows("roughness")
    supplements = [
        row for row in rows
        if segment_key(row) == segment and record_direction(row) == direction
        and record_nature(row) == SUPPLEMENT and row.get("status") == "已确认"
    ]
    effective = report["有效测量"]
    plans = [
        row for row in rows
        if segment_key(row) == segment and record_direction(row) == direction
        and record_nature(row) in PLAN_NATURES
    ]
    if not plans:
        plan_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        plan = {
            "id": plan_id,
            "测量编号": f"PLAN-{plan_id:04d}",
            "路段编号": segment,
            "方向": direction,
            "起点桩号": report["应测起点"],
            "终点桩号": report["应测终点"],
            "测量长度": report["应测长度"],
            "测量性质": "测量计划",
            "IRI值": "",
            "关联原测编号": "",
            "负责人": "",
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "附注": "",
        }
        rows.append(plan)
        plans = [plan]
    for plan in plans:
        linked = [
            item["测量编号"] for item in effective
            if item["测量编号"] != plan.get("测量编号")
        ]
        plan["既有有效测段"] = "、".join(linked) or "无"
        plan["补测结果"] = "、".join(str(row.get("测量编号")) for row in supplements) or "无"
        plan["有效覆盖长度"] = report["有效覆盖长度"]
        plan["缺口长度"] = report["缺口长度"]
        plan["覆盖状态"] = "连续覆盖" if report["连续覆盖"] else "缺段"
        if report["连续覆盖"]:
            plan["缺口原因"] = ""
            plan["缺口明细"] = "无"
        else:
            reasons = []
            if report["撤回测量"]:
                reasons.append("原测撤回后未复测")
            reasons.append("应测路段内该方向尚无连续覆盖读数")
            plan["缺口原因"] = "；".join(reasons)
            plan["缺口明细"] = "；".join(
                f"{gap['起点']}~{gap['终点']}（{gap['长度']}米）"
                for gap in report["缺口区间"]
            )
        plan["补测入口"] = (
            {} if report["连续覆盖"] else {
                "模块": "roughness",
                "动作": "登记补测",
                "路段编号": segment,
                "方向": direction,
                "建议起点桩号": report["缺口区间"][0]["起点"],
                "建议终点桩号": report["缺口区间"][0]["终点"],
            }
        )
    store.put_rows("roughness", rows)


def refresh_stale_receipts(segment: str, direction: str) -> None:
    """存量回执按当前覆盖重算；回执本身保留，复测明细转入历史。"""
    rows = store.rows("survey_receipt")
    targets = [
        row for row in rows
        if segment_key(row) == segment
        and record_direction(row) == direction
        and row.get("回执状态") not in ("已失效", "已撤回")
    ]
    for receipt in targets:
        refresh_receipt(receipt)
    if targets:
        store.put_rows("survey_receipt", rows)


def update_receipt_after_confirmation(segment: str, direction: str, actor: str = "") -> None:
    rows = store.rows("survey_receipt")
    receipt = next(
        (row for row in reversed(rows)
         if segment_key(row) == segment and record_direction(row) == direction
         and row.get("回执状态") not in ("已失效", "已撤回")),
        None,
    )
    if receipt:
        refresh_receipt(receipt)
        if actor:
            receipt["负责人"] = actor
        store.put_rows("survey_receipt", rows)
