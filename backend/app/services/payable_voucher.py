"""应付精度凭单服务：以整数分凭单核验合同应付的金额与币种。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PayableVoucherService(BaseModuleService):
    MODULE = "payable_voucher"
    ENTITY = "应付精度凭单"
    LIST_FIELDS = [
        "凭单号", "合同编号", "签约方", "币种", "应付金额", "应付金额分",
        "已核销金额分", "核销状态", "核验状态", "关联旧付款明细",
        "登记编号", "核验说明", "备注说明",
    ]
    REQUIRED_FIELDS = ["凭单号", "合同编号", "应付金额分", "币种"]
    STATUS_ORDER = ["待核验", "已核验", "部分核销", "已核销", "已作废"]
    ACTION_RULES = {
        "核验凭单": "已核验",
        "核销凭单": "已核销",
        "作废凭单": "已作废",
    }
    NEGATIVE_ACTIONS = ["作废凭单"]


payable_voucher_service = PayableVoucherService()
