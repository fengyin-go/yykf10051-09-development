"""路段补测回执：记录复测覆盖核验结果，供路况评级签字前校验。

回执不会因原测撤回被删除；签发记录保留曾经达到的覆盖结果，
当前覆盖不足时转为“待补齐”，复测明细仍可追溯。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.coverage import coverage_report, segment_key
from app.store import store


class SurveyReceiptService(BaseModuleService):
    MODULE = "survey_receipt"
    ENTITY = "补测回执"
    OPERATION_TERM = "回执复核"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "回执编号", "路段编号", "方向", "补测编号", "关联原测编号",
        "应测起点桩号", "应测终点桩号", "应测长度", "复测覆盖长度",
        "有效覆盖长度", "缺口长度", "缺口明细", "覆盖状态", "回执状态", "负责人",
    ]
    REQUIRED_FIELDS = ["回执编号", "路段编号"]
    STATUS_ORDER = ["待补齐", "已生效", "已失效"]
    ACTION_RULES = {"回执复核": "待补齐", "确认生效": "已生效", "作废回执": "已失效"}
    NEGATIVE_ACTIONS = ["作废回执"]

    def _create_entry(self, values):
        values.setdefault("回执状态", "待补齐")
        return super()._create_entry(values)

    def _run_action(self, entry_id: int, action: str):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        segment = segment_key(entry)
        if action in ("回执复核", "确认生效"):
            if not segment:
                return None, "缺少路段编号，无法核验连续覆盖"
            report = coverage_report(segment, entry.get("方向"))
            entry["有效覆盖长度"] = report["有效覆盖长度"]
            entry["缺口长度"] = report["缺口长度"]
            entry["覆盖状态"] = "连续覆盖" if report["连续覆盖"] else "缺段"
            entry["缺口明细"] = "；".join(
                f"{gap['起点']}~{gap['终点']}（{gap['长度']}米）"
                for gap in report["缺口区间"]
            ) or "无"
            if action == "确认生效":
                if not report["连续覆盖"]:
                    return None, (
                        f"仅连续覆盖 {report['有效覆盖长度']} 米，仍缺 "
                        f"{report['缺口长度']} 米，回执不能生效"
                    )
                entry["回执状态"] = "已生效"
                entry["status"] = "已生效"
                entry["pending"] = False
            else:
                entry["回执状态"] = "已生效" if report["连续覆盖"] else "待补齐"
                entry["status"] = entry["回执状态"]
                entry["pending"] = not report["连续覆盖"]
            entry["abnormal"] = not report["连续覆盖"]
            store.put_rows("survey_receipt", store.rows("survey_receipt"))
            return entry, (
                f"连续覆盖 {report['有效覆盖长度']} 米"
                if report["连续覆盖"]
                else f"仍缺 {report['缺口长度']} 米"
            )
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        entry["status"] = target
        entry["回执状态"] = target
        entry["pending"] = target != "已生效"
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
