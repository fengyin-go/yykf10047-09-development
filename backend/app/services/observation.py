"""观测记录领域服务：凭当前轮次已受理的处置回执继续复核，结果同步偏差处置台账。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ObservationService(BaseModuleService):
    MODULE = "observation"
    ENTITY = "观测记录"
    OPERATION_TERM = "记录确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["观测时间", "观测指标", "测量数值", "仪器编号", "负责人", "附注"]
    EXTRA_CREATE_FIELDS = ["关联偏差"]
    REQUIRED_FIELDS = ["观测时间", "观测指标", "测量数值"]
    STATUS_ORDER = ["草稿", "待确认", "处理中", "已确认", "已撤回"]
    ACTION_RULES = {
        "记录确认": "已确认",
        "提交确认": "待确认",
        "暂停办理": "处理中",
        "恢复办理": "待确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        from app.services.deviation import DeviationService
        inst_id = entry.get("仪器编号", "")
        for row in store.rows("instrument"):
            if row.get("仪器名称", "") == inst_id:
                if row.get("校准日期", "") < entry.get("观测时间", ""):
                    entry["abnormal"] = True
                    new_id = max((int(r.get("id", 0)) for r in store.rows("deviation")), default=0) + 1
                    new_deviation = {
                        "id": new_id,
                        "偏差描述": f"仪器{inst_id}校准过期后仍在使用",
                        "发现时间": entry.get("观测时间"),
                        "影响评估": "数据可信度下降",
                        "纠正措施": "重新校准后复测",
                        "负责人": entry.get("负责人", ""),
                        "附注": "",
                        "办理轮次": 1,
                        "处置台账": [],
                        "status": "草稿",
                        "pending": True,
                        "abnormal": False,
                    }

                    def _register(rows):
                        rows.append(dict(new_deviation))

                    # 跨模块写入复用当前事务连接，避免另开连接触发写锁。
                    store.mutate("deviation", _register)
                    DeviationService.append_ledger(new_id, "登记", "草稿", "观测异常自动登记偏差")
                break
        # 观测默认落在所关联偏差的当前办理轮次；未关联偏差的独立观测记为第 1 轮。
        deviation_id = entry.get("关联偏差")
        if deviation_id not in (None, ""):
            deviation_id = int(deviation_id)
            entry["关联偏差"] = deviation_id
            deviation = store.find("deviation", deviation_id)
            entry["办理轮次"] = int(deviation.get("办理轮次", 1)) if deviation else 1
        else:
            entry["关联偏差"] = ""
            entry["办理轮次"] = 1
        entry.setdefault("关联回执", "")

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

        deviation_id = entry.get("关联偏差")
        deviation = None
        if deviation_id not in (None, ""):
            deviation = store.find("deviation", int(deviation_id))
            if deviation is None:
                return None, "关联偏差不存在或已归档，观测无法办理"

        if action == "记录确认":
            if deviation is None:
                return None, "该观测未关联偏差，缺少处置回执，无法核验确认"
            number = str(context.get("receipt_no") or entry.get("关联回执") or "").strip()
            if not number:
                return None, "缺少处置回执编号，无法核验"
            from app.services.receipt import ReceiptService
            receipt = ReceiptService().find_by_number(number)
            if receipt is None:
                return None, f"处置回执 {number} 查无此号"
            if int(receipt.get("关联偏差", 0)) != int(deviation_id):
                return None, f"回执 {number} 不属于当前关联偏差"
            if receipt.get("status") != "已受理":
                return None, f"回执 {number} 当前为「{receipt.get('status')}」，需先受理才能确认观测"
            current_round = int(deviation.get("办理轮次", 1))
            if int(receipt.get("办理轮次", 1)) != current_round:
                # 重新开启后，未受理/新观测不能拿上一轮结论或旧回执办完本轮。
                return None, (
                    f"回执 {number} 是第{receipt.get('办理轮次')}轮旧回执，"
                    f"偏差已进入第{current_round}轮，不能作为本轮确认依据"
                )
            if int(entry.get("办理轮次", 1)) != current_round:
                return None, (
                    f"该观测形成于第{entry.get('办理轮次')}轮，"
                    f"当前为第{current_round}轮，请按新回执重新复核"
                )
            result, message = super().run_action(entry_id, action, context)
            if result is None:
                return None, message

            def _link_receipt(rows):
                latest = next((row for row in rows if row.get("id") == entry_id), None)
                if latest is not None:
                    latest["关联回执"] = number
                    result["关联回执"] = number

            store.mutate(self.MODULE, _link_receipt)
            from app.services.deviation import DeviationService
            DeviationService.append_ledger(
                int(deviation_id), "记录确认", "已确认",
                f"观测 {entry_id} 凭回执 {number} 完成确认",
            )
            # 本轮观测全部确认才会办结偏差；单张回执受理或暂停都不会关闭偏差。
            closed = DeviationService.sync_close(int(deviation_id))
            if closed is not None and closed.get("status") == "已确认":
                return result, f"{message}，本轮观测已齐，偏差已自动办结"
            return result, message

        if action in ("暂停办理", "恢复办理"):
            if deviation is None:
                return None, "该观测未关联偏差，不能按处置回执暂停/恢复"
            if action == "暂停办理" and entry.get("status") not in ("草稿", "待确认", "处理中"):
                return None, f"观测当前为「{entry.get('status')}」，无需暂停"
            if action == "恢复办理" and entry.get("status") != "处理中":
                return None, "仅暂停（处理中）的观测可以恢复办理"

        result, message = super().run_action(entry_id, action, context)
        if result is None:
            return None, message
        if deviation is not None and action in ("暂停办理", "恢复办理", "撤回记录"):
            # 暂停/恢复/撤回都保留为补证前的动作，同步进偏差处置台账。
            from app.services.deviation import DeviationService
            DeviationService.append_ledger(
                int(deviation_id), action, result.get("status", ""),
                f"观测 {entry_id} {action}，观测状态「{result.get('status')}」",
            )
        return result, message
