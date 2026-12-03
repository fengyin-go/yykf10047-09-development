"""偏差记录领域服务：状态流转、重新开启轮次与偏差处置台账。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class DeviationService(BaseModuleService):
    MODULE = "deviation"
    ENTITY = "偏差记录"
    OPERATION_TERM = "偏差确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["偏差描述", "发现时间", "影响评估", "纠正措施", "负责人", "附注"]
    REQUIRED_FIELDS = ["偏差描述", "发现时间", "影响评估"]
    STATUS_ORDER = ["草稿", "待确认", "处理中", "已确认", "已撤回"]
    ACTION_RULES = {
        "偏差确认": "已确认",
        "提交确认": "待确认",
        "重新开启": "处理中",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]
    REOPEN_ACTION = "重新开启"

    def after_create(self, entry):
        # 新登记的偏差从第 1 轮办理开始，并自带一份只追加的处置台账。
        entry.setdefault("办理轮次", 1)
        entry.setdefault("处置台账", [])

    def after_action(self, entry, action, context=None):
        if action == self.REOPEN_ACTION:
            entry["办理轮次"] = int(entry.get("办理轮次", 1)) + 1
        self.append_ledger(
            entry["id"],
            action,
            entry.get("status", ""),
            f"偏差进入「{entry.get('status', '')}」状态，当前办理轮次 {entry.get('办理轮次', 1)}",
        )

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        context = context or {}
        if action == self.REOPEN_ACTION:
            # 重新开启只允许从已办结（已确认）回到处理中。
            entry = self.get_entry(entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if entry.get("status") != "已确认":
                return None, "仅已确认办结的偏差可以申请重新开启"
            result, message = super().run_action(entry_id, action, context)
            if result is None:
                return None, message
            from app.services.receipt import ReceiptService
            receipt, receipt_msg = ReceiptService().issue_receipt(result)
            if receipt is None:
                return None, receipt_msg
            return result, (
                f"{self.ENTITY}已重新开启（第{result['办理轮次']}轮），"
                f"重新办理回执 {receipt['回执编号']} 已开出待受理"
            )
        if action == "提交确认":
            entry = self.get_entry(entry_id)
            if entry is not None and entry.get("status") == "草稿":
                result, message = super().run_action(entry_id, action, context)
                if result is None:
                    return None, message
                from app.services.receipt import ReceiptService
                ReceiptService().issue_receipt(result)
                return result, message
        return super().run_action(entry_id, action, context)

    @staticmethod
    def append_ledger(deviation_id: int, action: str, status: str, detail: str) -> None:
        """向偏差处置台账追加一条动作记录；台账只追加，历史动作不被覆盖。"""
        def _append(rows):
            entry = next((row for row in rows if row.get("id") == deviation_id), None)
            if entry is None:
                return
            ledger = entry.setdefault("处置台账", [])
            ledger.append({
                "seq": len(ledger) + 1,
                "action": action,
                "status": status,
                "detail": detail,
                "round": int(entry.get("办理轮次", 1)),
            })

        store.mutate("deviation", _append)

    @staticmethod
    def sync_close(deviation_id: int) -> dict[str, Any] | None:
        """本轮关联观测全部确认后才允许办结待确认/处理中的偏差；受理或暂停不会关闭偏差。"""
        result: dict[str, Any] | None = None

        def _close(rows):
            nonlocal result
            entry = next((row for row in rows if row.get("id") == deviation_id), None)
            result = entry
            if entry is None or entry.get("status") not in ("待确认", "处理中"):
                return
            round_no = int(entry.get("办理轮次", 1))
            linked = [
                row for row in store.rows("observation")
                if row.get("关联偏差") == deviation_id
                and int(row.get("办理轮次", 1)) == round_no
                and row.get("status") != "已撤回"
            ]
            if not linked or any(row.get("status") != "已确认" for row in linked):
                return
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            ledger = entry.setdefault("处置台账", [])
            ledger.append({
                "seq": len(ledger) + 1,
                "action": "偏差确认",
                "status": "已确认",
                "detail": f"第{round_no}轮关联观测已全部确认，偏差自动办结",
                "round": round_no,
            })

        store.mutate("deviation", _close)
        return result
