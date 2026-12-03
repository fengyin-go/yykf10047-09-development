"""偏差处置台账接口：按原编号汇总偏差各轮次的回执、观测与只追加的台账动作。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.store import store

router = APIRouter(prefix="/api/deviation", tags=["偏差处置台账"])


@router.get("/{entry_id}/ledger")
def deviation_ledger(entry_id: int) -> dict[str, Any]:
    deviation = store.find("deviation", entry_id)
    if deviation is None:
        raise HTTPException(status_code=404, detail=f"偏差记录 {entry_id} 不存在或已归档")
    receipts = [
        row for row in store.rows("receipt")
        if int(row.get("关联偏差", 0)) == entry_id
    ]
    receipts.sort(key=lambda row: (int(row.get("办理轮次", 1)), int(row.get("id", 0))))
    observations = [
        row for row in store.rows("observation")
        if row.get("关联偏差") == entry_id
    ]
    observations.sort(key=lambda row: int(row.get("id", 0)))
    return {
        "deviation": {
            "id": deviation["id"],
            "status": deviation.get("status"),
            "办理轮次": deviation.get("办理轮次", 1),
            "偏差描述": deviation.get("偏差描述", ""),
            "负责人": deviation.get("负责人", ""),
        },
        "receipts": receipts,
        "observations": observations,
        "ledger": list(deviation.get("处置台账", [])),
    }
