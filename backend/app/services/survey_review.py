"""路况评级待复核清单：未连续覆盖的应测路段按方向列成复核项。

每条复核项写明缺口原因、缺口区间，并保留补测入口；
补测完成并落到平整度记录后，该方向自然从这里消失。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.coverage import pending_reviews
from app.store import store

LIST_FIELDS = [
    "复核编号", "评级编号", "路段编号", "方向", "应测长度",
    "有效覆盖长度", "缺口长度", "缺口起点", "缺口终点", "缺口原因", "状态",
]
STATUS_ORDER = ["待复核", "已补齐", "已关闭"]


class SurveyReviewService(BaseModuleService):
    MODULE = "survey_review"
    ENTITY = "待复核项"
    OPERATION_TERM = "复核关闭"
    ACTION_HOLD = None
    LIST_FIELDS = LIST_FIELDS
    REQUIRED_FIELDS = ["复核编号", "路段编号"]
    STATUS_ORDER = STATUS_ORDER
    ACTION_RULES = {"复核关闭": "已关闭", "重新打开": "待复核"}

    def list_entries(self, *, filters: dict[str, str] | None = None,
                     keyword: str | None = None, status: str | None = None,
                     page: int = 1, size: int = 20):
        """清单按实时覆盖生成；覆盖补齐后自动标记为已补齐。"""
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        for row in pending_reviews():
            synced = self._sync(row)
            if synced["id"] in seen:
                continue
            seen.add(synced["id"])
            items.append(synced)
        for closed in store.rows(self.MODULE):
            if closed.get("状态") == "已关闭" and closed.get("id") not in seen:
                items.append(closed)
                seen.add(closed.get("id"))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                items = [
                    row for row in items
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            items = [
                row for row in items
                if keyword.casefold() in str(row.get(field, "")).casefold()
            ]
        if status:
            items = [row for row in items if row.get("状态") == status]
        total = len(items)
        start = (page - 1) * size
        return items[start:start + size], total

    def _sync(self, item: dict[str, Any]) -> dict[str, Any]:
        """同一路段方向复用稳定复核编号，关闭状态不被实时清单覆盖。"""
        rows = store.rows(self.MODULE)
        existing = next(
            (
                row for row in rows
                if row.get("路段编号") == item["路段编号"]
                and row.get("方向") == item["方向"]
            ),
            None,
        )
        if existing and existing.get("状态") == "已关闭":
            return existing
        if existing is None:
            review_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            existing = {
                "id": review_id,
                "复核编号": f"REVIEW-{review_id:04d}",
                "status": "待复核",
                "pending": True,
                "abnormal": True,
            }
            rows.append(existing)
        existing.update({field: item.get(field) for field in self.LIST_FIELDS})
        existing["id"] = existing.get("id", len(rows))
        existing["评级记录id"] = item.get("评级记录id")
        existing["缺口区间"] = item.get("缺口区间", [])
        existing["补测入口"] = item.get("补测入口", {})
        existing["可签字"] = False
        existing["status"] = "待复核"
        existing["pending"] = True
        existing["abnormal"] = True
        existing["状态"] = "待复核"
        store.put_rows(self.MODULE, rows)
        return existing

    def get_entry(self, entry_id: int):
        for row in pending_reviews():
            self._sync(row)
        return store.find(self.MODULE, entry_id)

    def _run_override(self, entry_id: int, action: str):
        row = store.find(self.MODULE, entry_id)
        if row is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action in ("复核关闭", "重新打开") and not row.get("路段编号"):
            return None, "待复核项缺少路段编号，无法按覆盖关闭"
        if action == "复核关闭":
            row["状态"] = "已关闭"
            row["status"] = "已关闭"
            row["pending"] = False
            row["abnormal"] = False
            return row, "待复核项已关闭"
        if action == "重新打开":
            row["状态"] = "待复核"
            row["status"] = "待复核"
            row["pending"] = True
            row["abnormal"] = True
            return row, "待复核项已重新打开"
        return super()._run_action(entry_id, action)

    def run_action(self, entry_id: int, action: str):
        with store.edit(self.MODULE):
            return self._run_override(entry_id, action)
