"""路况评级领域服务：评级确认前凭路段补测回执核验连续覆盖。

- 评级记录带路段编号（可带方向）时，先对照应测路段的有效覆盖；
- 存在补测时必须使用“已生效”的路段补测回执，且实算连续覆盖达标才能签字；
- 还有缺口时不能确认完成，只能沿本次办理续派补测或退回旧计划重新确认；
- 未连续覆盖的结果进入待复核清单，缺段写明原因并保留补测入口。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.chainage import normalize_direction
from app.services.coverage import (
    DEFAULT_DIRECTION,
    coverage_report,
    pending_reviews,
    record_direction,
    segment_key,
)
from app.store import store

STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
ACTION_RULES = {
    "评级确认": "已确认",
    "提交确认": "待确认",
    "撤回记录": "已撤回",
    "补测续派": "待确认",
    "退回旧计划": "草稿",
    "确认有效": "已确认",
}


def _grade_direction(entry: dict[str, Any]) -> str:
    return normalize_direction(entry.get("方向")) or DEFAULT_DIRECTION


def _active_receipt(segment: str, direction: str) -> dict[str, Any] | None:
    return next(
        (
            row for row in reversed(store.rows("survey_receipt"))
            if segment_key(row) == segment
            and record_direction(row) == direction
            and row.get("回执状态") == "已生效"
        ),
        None,
    )


class GradeService(BaseModuleService):
    def compute_grade(self, segment_id: str):
        penalty = 0
        for row in store.rows("crack"):
            if segment_id in row.get("裂缝编号", ""):
                penalty += 2
        for row in store.rows("pothole"):
            if segment_id in row.get("坑槽编号", ""):
                penalty += 3
        for row in store.rows("rut"):
            if segment_id in row.get("车辙编号", ""):
                penalty += 2
        g = "A" if penalty <= 5 else "B" if penalty <= 12 else "C" if penalty <= 20 else "D"
        return {"penalty": penalty, "grade": g}

    MODULE = "grade"
    ENTITY = "路况评级"
    OPERATION_TERM = "评级确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["评级编号", "路段编号", "方向", "评定等级", "评定日期", "负责人", "附注"]
    REQUIRED_FIELDS = ["评级编号", "路段编号", "评定等级"]
    STATUS_ORDER = STATUS_ORDER
    ACTION_RULES = ACTION_RULES
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ------------------------------------------------------------------ 动作
    def _create_entry(self, values: dict[str, Any]):
        prepared = dict(values)
        prepared["方向"] = normalize_direction(prepared.get("方向")) or DEFAULT_DIRECTION
        entry, missing = super()._create_entry(prepared)
        if entry is not None:
            self._refresh_segment(entry)
        return entry, missing

    def _run_action(self, entry_id: int, action: str):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "补测续派":
            return self._dispatch_supplement(entry)
        if action == "退回旧计划":
            return self._return_to_plan(entry)
        if action in ("评级确认", "确认有效"):
            return self._confirm(entry)
        target = ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        previous_status = entry.get("status")
        entry["status"] = target
        entry["pending"] = target not in ("已确认", STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        if action == "撤回记录":
            entry["撤回前状态"] = previous_status
        self._refresh_segment(entry)
        self.after_action(entry, action)
        return entry, f"{self.ENTITY}已{action}"

    def _confirm(self, entry):
        segment = segment_key(entry)
        if not segment:
            return None, "缺少路段编号，无法凭补测回执核验连续覆盖"
        direction = _grade_direction(entry)
        report = coverage_report(segment, direction)
        if report["缺少应测范围"]:
            return None, f"路段 {segment} 未登记应测范围，无法核验连续覆盖"
        receipt = _active_receipt(segment, direction)
        if receipt:
            receipt_report = coverage_report(segment, record_direction(receipt))
            if not receipt_report["连续覆盖"]:
                return None, (
                    f"路段补测回执 {receipt['回执编号']} 仍有 {receipt_report['缺口长度']} 米缺口，"
                    "不能签字，可沿本次办理续派补测或退回旧计划重新确认"
                )
        if not report["连续覆盖"]:
            return None, (
                f"路段 {segment} {direction} 仅实际连续覆盖 {report['有效覆盖长度']} 米，"
                f"仍缺 {report['缺口长度']} 米，不能签字；"
                "可沿本次办理补测或退回旧计划重新确认"
            )
        if report["补测测量"] and receipt is None:
            return None, "存在补测结果但缺少已生效的路段补测回执，需先核验连续覆盖"
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        self._refresh_segment(entry, report=report, receipt=receipt)
        return entry, (
            f"评级已确认，{segment} {direction} 实际连续覆盖 {report['有效覆盖长度']} 米"
            + (f"，回执 {receipt['回执编号']} 校验通过" if receipt else "")
        )

    def _dispatch_supplement(self, entry):
        """欠一段时沿本次办理补测：按当前剩余缺口给出补测入口。"""
        segment = segment_key(entry)
        if not segment:
            return None, "缺少路段编号，无法续派补测"
        direction = _grade_direction(entry)
        report = coverage_report(segment, direction)
        if report["缺少应测范围"]:
            return None, f"路段 {segment} 未登记应测范围，无法识别缺口"
        if not report["缺口区间"]:
            return None, f"路段 {segment} {direction} 已连续覆盖，没有可续派的缺口"
        return {
            "空操作": True,
            "动作": "补测续派",
            "评级编号": entry.get("评级编号", ""),
            "路段编号": segment,
            "方向": direction,
            "缺口原因": "评级核验发现未测区间" if not report["撤回测量"] else "原测撤回后未复测",
            "缺口明细": "；".join(
                f"{gap['起点']}~{gap['终点']}（{gap['长度']}米）"
                for gap in report["缺口区间"]
            ),
            "补测入口": {
                "模块": "roughness",
                "建议填法": {
                    "路段编号": segment,
                    "方向": direction,
                    "测量性质": "补测",
                },
                "缺口区间": report["缺口区间"],
            },
            "覆盖": report,
        }, f"已按本次办理续派 {segment} {direction} 剩余缺口 {report['缺口长度']} 米"

    def _return_to_plan(self, entry):
        """退回旧计划重新确认：只重开计划行，不携带已撤回的原测。"""
        segment = segment_key(entry)
        direction = _grade_direction(entry)
        reopened: list[str] = []
        rows = store.rows("roughness")
        for row in rows:
            if (
                segment_key(row) == segment
                and record_direction(row) == direction
                and row.get("测量性质") in ("计划", "应测计划", "测量计划", "应测范围", "测量任务")
                and row.get("status") == "已确认"
            ):
                row["status"] = "待确认"
                row["pending"] = True
                reopened.append(str(row.get("测量编号", "")))
        if reopened:
            store.put_rows("roughness", rows)
        entry["status"] = "草稿"
        entry["pending"] = True
        entry["abnormal"] = False
        message = (
            f"已退回旧计划重新确认（{'、'.join(reopened)}）"
            if reopened
            else "路段没有可退回的测量计划，已退回草稿重新确认"
        )
        return entry, message

    def pending_reviews(self, segment_id: str | None = None,
                        direction: str | None = None) -> list[dict[str, Any]]:
        return pending_reviews(segment_id, direction)

    def coverage(self, segment_id: str, direction: str | None = None) -> dict[str, Any]:
        return coverage_report(segment_id, direction)

    # ------------------------------------------------------------------ 落库
    def _refresh_segment(self, entry, report: dict[str, Any] | None = None,
                         receipt: dict[str, Any] | None = None) -> None:
        """把核验结果写回评级记录：覆盖长度、回执、待复核清单字段。"""
        segment = segment_key(entry)
        if not segment:
            return
        direction = _grade_direction(entry)
        report = report or coverage_report(segment, direction)
        if report["缺少应测范围"]:
            return
        receipt = receipt if receipt is not None else _active_receipt(segment, direction)
        entry["方向"] = direction
        entry["有效覆盖长度"] = report["有效覆盖长度"]
        entry["应测长度"] = report["应测长度"]
        entry["缺口长度"] = report["缺口长度"]
        entry["连续覆盖"] = report["连续覆盖"]
        entry["补测回执编号"] = (receipt or {}).get("回执编号", "")
        entry["回执状态"] = (receipt or {}).get("回执状态", "无")
        first = report["缺口区间"][0] if report["缺口区间"] else None
        entry["缺口起点"] = first["起点"] if first else ""
        entry["缺口终点"] = first["终点"] if first else ""
        if report["连续覆盖"]:
            entry["待复核"] = False
            entry["缺口原因"] = ""
            entry["复核结论"] = "连续覆盖"
            entry["补测入口"] = {}
        else:
            reasons = []
            if report["撤回测量"]:
                reasons.append("原测撤回后未复测")
            reasons.append("应测路段内尚无已确认的同向读数")
            entry["待复核"] = True
            entry["缺口原因"] = "；".join(reasons)
            entry["复核结论"] = "缺段待复核"
            entry["补测入口"] = {
                "模块": "roughness",
                "动作": "登记补测",
                "路段编号": segment,
                "方向": direction,
                "建议起点桩号": first["起点"],
                "建议终点桩号": first["终点"],
            }

    def after_action(self, entry, action):
        if action in ("撤回记录", "退回旧计划") and segment_key(entry):
            entry["待复核清单"] = pending_reviews(segment_key(entry), _grade_direction(entry))
