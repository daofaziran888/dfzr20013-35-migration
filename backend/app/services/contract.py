"""合同管理领域服务：存量金额文本/数字迁移到整数分协议后的合同台账。"""
from __future__ import annotations

import json
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ContractService(BaseModuleService):
    MODULE = "contract"
    ENTITY = "服务合同"
    OPERATION_TERM = "签署合同"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "签约方", "服务内容", "合同金额", "签署日期", "登记编号", "负责人",
        "生效版本", "备注说明",
        # 整数分迁移后的规范字段（与原始字段并列，原文不改写）
        "合同编号", "币种", "金额分", "金额状态", "金额核验状态",
        "金额解析说明", "签署凭证号", "补证金额原文",
    ]
    REQUIRED_FIELDS = ["签约方", "服务内容", "合同金额"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"签署合同": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 经统一动作入口触发的补证动作：remark 可为 JSON 或直接是确认金额。
    SUPPLEMENT_ACTIONS = {"补证金额", "补充金额证据", "金额补证"}

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        # 补证编排自带事务，不能再套基类的 edit（同库嵌套写事务会锁库）。
        if action in self.SUPPLEMENT_ACTIONS:
            return self._supplement_via_action(entry_id, remark)
        return super().run_action(entry_id, action, remark)

    def _supplement_via_action(
        self, entry_id: int, remark: str | None
    ) -> tuple[dict[str, Any] | None, str]:
        from app.services.migration import migration_service

        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        amount: Any = remark
        evidence_no = None
        note = None
        operator = None
        if remark:
            stripped = remark.strip()
            if stripped.startswith("{"):
                try:
                    payload = json.loads(stripped)
                    amount = payload.get("amount") or payload.get("金额")
                    evidence_no = payload.get("evidence_no") or payload.get("凭证号")
                    note = payload.get("note") or payload.get("说明")
                    operator = payload.get("operator") or payload.get("经办人")
                except json.JSONDecodeError:
                    amount = stripped
        if not amount or not str(amount).strip():
            return None, "补证需要提供经办人确认后的金额（remark 传金额文本或 JSON）"

        code = entry.get("合同编号") or entry_id
        result = migration_service.supplement_contract(
            code, amount, evidence_no=evidence_no, note=note, operator=operator
        )
        if not result.get("ok"):
            return None, result.get("message", "金额补证失败")
        refreshed = store.find(self.MODULE, entry_id) or entry
        return refreshed, result.get("message", f"合同 {code} 金额补证完成")


contract_service = ContractService()
