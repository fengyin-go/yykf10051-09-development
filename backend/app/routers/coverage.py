"""覆盖核验接口：平整度缺段、补测回执与评级签字前置校验。

路径使用固定段（coverage / reviews / precheck），避免与通用资源的
/{module}/{entry_id} 整数路由冲突。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services import service_for
from app.services.coverage import coverage_report, pending_reviews

router = APIRouter(prefix="/api", tags=["覆盖核验"])


def _report(segment_id: str, direction: str | None) -> dict[str, Any]:
    if not segment_id.strip():
        raise HTTPException(status_code=400, detail="缺少路段编号，无法核算覆盖")
    report = coverage_report(segment_id.strip(), direction)
    if report["缺少应测范围"]:
        raise HTTPException(
            status_code=404,
            detail=f"路段 {segment_id.strip()} 未登记应测范围，无法核算覆盖",
        )
    return report


@router.get("/roughness/coverage")
def roughness_coverage(
    segment_id: str = Query(default="", alias="路段编号"),
    direction: str | None = Query(default=None, alias="方向"),
    lng: str | None = Query(default=None, alias="segment_id"),
    dir_alias: str | None = Query(default=None, alias="direction"),
) -> dict[str, Any]:
    """按有效覆盖核算应测路段的连续覆盖与缺口。"""
    return _report(segment_id or lng or "", direction or dir_alias)


@router.get("/roughness/reviews")
def roughness_reviews(
    segment_id: str | None = Query(default=None, alias="路段编号"),
    direction: str | None = Query(default=None, alias="方向"),
) -> dict[str, Any]:
    """路况评级待复核清单：未连续覆盖的应测路段。"""
    items = pending_reviews(segment_id, direction)
    return {"items": items, "total": len(items)}


@router.get("/grade/precheck")
def grade_precheck(
    segment_id: str = Query(default="", alias="路段编号"),
    direction: str | None = Query(default=None, alias="方向"),
    lng: str | None = Query(default=None, alias="segment_id"),
    dir_alias: str | None = Query(default=None, alias="direction"),
) -> dict[str, Any]:
    """评级签字前置校验：凭路段补测回执核对连续覆盖。"""
    report = _report(segment_id or lng or "", direction or dir_alias)
    receipt_rows = service_for("survey_receipt")
    receipts = receipt_rows.list_entries(
        filters={"路段编号": report["路段编号"]}, page=1, size=1000
    )[0] if receipt_rows else []
    receipt = next(
        (
            row for row in receipts
            if row.get("方向") == report["方向"] and row.get("回执状态") == "已生效"
        ),
        None,
    )
    reasons: list[str] = []
    if not report["连续覆盖"]:
        reasons.append(f"仅实际连续覆盖 {report['有效覆盖长度']} 米，仍缺 {report['缺口长度']} 米")
    if receipt is None and report["补测测量"]:
        reasons.append("存在补测结果但缺少已生效的路段补测回执")
    can_sign = bool(report["连续覆盖"]) and (receipt is not None or not report["补测测量"])
    return {
        **report,
        "补测回执": receipt,
        "可签字": can_sign,
        "签字要求": "；".join(reasons) if not can_sign else "凭补测回执校验通过，可签字",
    }


@router.get("/grade/reviews")
def grade_reviews(
    segment_id: str | None = Query(default=None, alias="路段编号"),
    direction: str | None = Query(default=None, alias="方向"),
) -> dict[str, Any]:
    items = pending_reviews(segment_id, direction)
    return {"items": items, "total": len(items)}
