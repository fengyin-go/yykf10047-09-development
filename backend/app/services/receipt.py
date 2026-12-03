"""处置回执领域服务：按偏差办理轮次开回执，受理后供经办人继续复核原观测。

回执按「偏差 + 办理轮次」编号（如 RC-0022-R1），重新开启会开出新一轮回执，
旧回执保留原编号可查，但所属轮次结束后不能再受理或作为本轮观测确认的依据。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ReceiptService(BaseModuleService):
    MODULE = "receipt"
    ENTITY = "处置回执"
    OPERATION_TERM = "回执受理"
    ACTION_HOLD = None
    LIST_FIELDS = ["回执编号", "处置说明", "经办人", "受理时间", "附注"]
    EXTRA_CREATE_FIELDS = ["关联偏差"]
    REQUIRED_FIELDS = ["关联偏差", "处置说明", "经办人"]
    STATUS_ORDER = ["待受理", "已受理", "已暂停", "已撤回"]
    ACTION_RULES = {
        "受理回执": "已受理",
        "暂停办理": "已暂停",
        "恢复办理": "已受理",
        "撤回回执": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回回执"]

    @staticmethod
    def number_for(deviation_id: int, round_no: int) -> str:
        return f"RC-{int(deviation_id):04d}-R{int(round_no)}"

    def after_create(self, entry):
        # 通用登记入口创建回执：轮次取关联偏差的当前轮次，编号按「偏差 + 轮次」稳定生成，
        # 旧回执始终按原编号可查。
        raw_deviation = entry.get("关联偏差")
        deviation = None
        if raw_deviation not in (None, ""):
            entry["关联偏差"] = int(raw_deviation)
            deviation = store.find("deviation", entry["关联偏差"])
        entry["办理轮次"] = int(deviation.get("办理轮次", 1)) if deviation else 1
        entry.setdefault("受理时间", "")
        entry["回执编号"] = self.number_for(
            entry["关联偏差"] if entry.get("关联偏差") not in (None, "") else 0,
            entry["办理轮次"],
        )

    def issue_receipt(self, deviation: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """为指定偏差的当前轮次开出一张待受理的重新办理回执。"""
        deviation_id = int(deviation["id"])
        round_no = int(deviation.get("办理轮次", 1))
        number = self.number_for(deviation_id, round_no)
        created: dict[str, Any] | None = None
        existed = False

        def _issue(rows):
            nonlocal created, existed
            existing = next(
                (row for row in rows if row.get("回执编号") == number),
                None,
            )
            if existing is not None:
                created, existed = existing, True
                return
            entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
            entry.update({
                "回执编号": number,
                "关联偏差": deviation_id,
                "办理轮次": round_no,
                "处置说明": deviation.get("纠正措施", "") or "按回执继续复核原观测",
                "经办人": deviation.get("负责人", ""),
                "受理时间": "",
                "附注": f"偏差第{round_no}轮处置回执",
            })
            entry["status"] = self.STATUS_ORDER[0]
            entry["pending"] = True
            entry["abnormal"] = False
            rows.append(entry)
            created = entry

        store.mutate(self.MODULE, _issue)
        message = f"回执 {number} 已存在" if existed else f"处置回执 {number} 已开出"
        return created, message

    def round_receipt(self, deviation_id: int, round_no: int) -> dict[str, Any] | None:
        number = self.number_for(deviation_id, round_no)
        return self.find_by_number(number)

    def find_by_number(self, number: str) -> dict[str, Any] | None:
        return next(
            (row for row in store.rows(self.MODULE) if row.get("回执编号") == number),
            None,
        )

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        context = context or {}
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        deviation = store.find("deviation", int(entry["关联偏差"]))
        if deviation is None:
            return None, "关联偏差不存在或已归档，回执无法办理"
        current_round = int(deviation.get("办理轮次", 1))
        receipt_round = int(entry.get("办理轮次", 1))
        if receipt_round != current_round:
            # 上一轮回执只保留查阅，迟到的回包不能再受理，也不能推动当前轮次。
            return None, (
                f"回执 {entry.get('回执编号')} 属于第{receipt_round}轮，"
                f"偏差当前为第{current_round}轮，旧回执仅可按原编号查阅"
            )

        if action == "受理回执":
            if entry.get("status") != "待受理":
                return None, f"回执当前为「{entry.get('status')}」，不能重复受理"
        elif action == "暂停办理":
            if entry.get("status") != "已受理":
                return None, "仅已受理的回执可以暂停办理"
        elif action == "恢复办理":
            if entry.get("status") != "已暂停":
                return None, "仅已暂停的回执可以恢复办理"
        elif action == "撤回回执":
            if entry.get("status") in ("已撤回",):
                return None, "回执已撤回"

        result, message = super().run_action(entry_id, action, context)
        if result is None:
            return None, message
        if action == "受理回执":
            accepted_at = context.get("受理时间", "2026-12-03")

            def _stamp(rows):
                latest = next((row for row in rows if row.get("id") == entry_id), None)
                if latest is not None:
                    latest["受理时间"] = accepted_at
                    result["受理时间"] = accepted_at

            store.mutate(self.MODULE, _stamp)

        # 回执的受理/暂停/恢复都同步进偏差处置台账；受理与暂停都不会关闭偏差。
        from app.services.deviation import DeviationService
        DeviationService.append_ledger(
            int(entry["关联偏差"]),
            action,
            deviation.get("status", ""),
            f"回执 {entry.get('回执编号')} {action}，回执状态「{result['status']}」",
        )
        return result, message
