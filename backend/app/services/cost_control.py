"""费用管控领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

升级后，带旧凭据的存量支出记录（``legacy=True`` 且关联合同编号）的
「核销支出」动作改走应付精度凭单 + 合法余额核销链路；普通样例记录仍走
基类的状态流转，保持原有接口行为不变。
"""
from __future__ import annotations

from typing import Any

from app.domain.money import FEN_PROTOCOL
from app.services.base import BaseModuleService
from app.store import store


class CostControlService(BaseModuleService):
    MODULE = "cost_control"
    ENTITY = "支出记录"
    OPERATION_TERM = "核销支出"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "费用项目", "预算额度", "实际支出", "差额分析", "登记编号", "负责人",
        "生效版本", "备注说明",
        # 存量迁移与整数分精度字段
        "合同编号", "收件批号", "币种", "金额分", "金额状态", "核验状态",
        "支付状态", "旧凭据号", "关联凭单", "核销状态",
    ]
    REQUIRED_FIELDS = ["费用项目", "预算额度", "实际支出"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核销支出": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    @staticmethod
    def is_precision_legacy(entry: dict[str, Any]) -> bool:
        return bool(entry.get("legacy")) or entry.get("金额协议") == FEN_PROTOCOL

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        if action == "核销支出":
            entry = store.find(self.MODULE, entry_id)
            if entry is not None and self.is_precision_legacy(entry) and entry.get("合同编号"):
                return self._writeoff_legacy(entry)
        return super().run_action(entry_id, action, remark)

    def _writeoff_legacy(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        # 延迟导入避免服务注册表循环。
        from app.services.reconciliation import reconciliation_service

        code = str(entry.get("合同编号"))
        result = reconciliation_service.writeoff_contract(code)
        if not result.get("ok"):
            # 业务阻断（如 K2 金额歧义待补证）：返回 None 使动作回执 ok=False。
            return None, result.get("message", "旧支出核销被阻断")
        refreshed = store.find(self.MODULE, int(entry["id"])) or entry
        return refreshed, result.get("message", "旧支出已按应付精度凭单核销")


cost_control_service = CostControlService()
