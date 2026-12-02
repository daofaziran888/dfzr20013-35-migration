"""银行流水领域服务：按流水号幂等导入，重复导入不重复入账/扣款。"""
from __future__ import annotations

from typing import Any

from app.domain.money import parse_amount
from app.services.base import BaseModuleService
from app.store import store


class BankFlowService(BaseModuleService):
    MODULE = "bank_flow"
    ENTITY = "银行流水"
    LIST_FIELDS = [
        "流水号", "合同编号", "金额", "币种", "金额分", "收付方向",
        "交易日期", "导入批号", "状态", "登记编号", "凭据摘要", "备注说明",
    ]
    REQUIRED_FIELDS = ["流水号", "金额"]
    STATUS_ORDER = ["待核验", "已导入", "已核销", "已作废"]
    ACTION_RULES = {"确认流水": "已导入", "核销流水": "已核销", "作废流水": "已作废"}
    NEGATIVE_ACTIONS = ["作废流水"]

    def list_entries(self, *, filters=None, keyword=None, status=None, page=1, size=20):
        # 流水号/合同编号/摘要都参与关键字检索，方便按 P07、K1 核对。
        rows = list(store.rows(self.MODULE))
        if filters:
            for field, expected in filters.items():
                if field in self.LIST_FIELDS:
                    rows = [r for r in rows if expected.casefold() in str(r.get(field, "")).casefold()]
        if keyword:
            kw = keyword.casefold()
            rows = [
                r for r in rows
                if any(kw in str(v).casefold() for v in r.values() if isinstance(v, (str, int, float)))
            ]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    @staticmethod
    def _flow_key(row: dict[str, Any]) -> str:
        return str(row.get("流水号") or row.get("flow_no") or "").strip()

    def import_flows(
        self,
        flows: list[dict[str, Any]],
        *,
        batch_id: str | None = None,
        source: str = "bank_import",
    ) -> dict[str, Any]:
        """导入银行流水。

        幂等键是流水号（如 P07）：同一流水号第二次及以后导入只记录重复事件，
        不新建流水、不重复登记付款台账（实际金额只生效一次）。
        """
        imported: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            existing = {self._flow_key(r): r for r in rows if self._flow_key(r)}
            next_id = max((int(r.get("id", 0)) for r in rows), default=0)

            for index, item in enumerate(flows, start=1):
                flow_no = str(item.get("flow_no") or item.get("流水号") or "").strip()
                raw_amount = item.get("amount", item.get("金额"))
                currency_hint = item.get("currency") or item.get("currency_hint") or item.get("币种")
                parsed = parse_amount(raw_amount, str(currency_hint) if currency_hint else None)
                attempt = {
                    "batch_id": item.get("import_batch") or batch_id,
                    "raw_id": item.get("raw_id"),
                    "at_seq": item.get("导入序号", index),
                    "raw_amount": raw_amount,
                }

                if not flow_no:
                    errors.append({"flow_no": flow_no, "message": "缺少流水号"})
                    store.record_event("导入银行流水", kind=self.MODULE, code="?", ok=False,
                                       message="导入行缺少流水号", payload=attempt)
                    continue
                if not parsed.is_usable:
                    errors.append({
                        "flow_no": flow_no,
                        "status": parsed.status,
                        "message": parsed.reason,
                        "candidates": [c.to_dict() for c in parsed.candidates],
                    })
                    store.record_event("导入银行流水", kind=self.MODULE, code=flow_no, ok=False,
                                       message=f"金额无法精确入账：{parsed.reason}",
                                       payload={"raw_amount": raw_amount})
                    continue

                currency = parsed.currency or "CNY"
                prior = existing.get(flow_no)
                if prior is not None:
                    attempts = list(prior.get("导入尝试") or [])
                    attempts.append(attempt)
                    prior["导入尝试"] = attempts
                    prior["重复导入次数"] = int(prior.get("重复导入次数", 0)) + 1
                    store.record_event(
                        "导入银行流水", kind=self.MODULE, code=flow_no, ok=True,
                        message=f"流水 {flow_no} 重复导入，已按流水号去重，不重复扣款",
                        payload={"batch_id": attempt["batch_id"], "raw_id": attempt["raw_id"],
                                 "amount_fen": parsed.amount_fen},
                    )
                    duplicates.append({
                        "flow_no": flow_no,
                        "row_id": prior.get("id"),
                        "outcome": "duplicate",
                        "deduplicated": True,
                        "amount_fen": prior.get("金额分"),
                        "currency": prior.get("币种"),
                        "duplicate_import_count": prior.get("重复导入次数"),
                        "message": "同一银行流水重复导入，仅保留首笔，未重复扣款",
                    })
                    continue

                next_id += 1
                row = {
                    "id": next_id,
                    "status": "已导入",
                    "pending": False,
                    "abnormal": False,
                    "流水号": flow_no,
                    "合同编号": item.get("contract_code") or item.get("合同编号") or "",
                    "金额": parsed.yuan_text or str(raw_amount),
                    "金额原文": str(raw_amount),
                    "币种": currency,
                    "金额分": parsed.amount_fen,
                    "收付方向": item.get("direction") or item.get("收付方向") or "收",
                    "交易日期": item.get("trade_date") or item.get("交易日期") or "",
                    "导入批号": item.get("import_batch") or batch_id or "",
                    "登记编号": flow_no,
                    "凭据摘要": item.get("摘要") or item.get("凭据摘要") or "",
                    "对手方": item.get("counterparty") or item.get("对手方") or "",
                    "备注说明": item.get("备注说明") or "银行流水导入",
                    "来源": source,
                    "导入尝试": [attempt],
                    "重复导入次数": 0,
                }
                rows.append(row)
                existing[flow_no] = row

                # 付款台账按流水号幂等登记：重复导入在上面已被拦截，
                # 这里的 put-if-absent 是第二层保险。
                store.domain_put_if_absent(
                    "payment", f"flow:{flow_no}",
                    {
                        "code": flow_no,
                        "payment_key": f"flow:{flow_no}",
                        "source": "bank_flow",
                        "flow_no": flow_no,
                        "contract_code": row["合同编号"],
                        "amount_fen": parsed.amount_fen,
                        "currency": currency,
                        "reg_no": flow_no,
                        "credential": f"BANK-{flow_no}",
                        "summary": row["凭据摘要"],
                    },
                )
                store.record_event(
                    "导入银行流水", kind=self.MODULE, code=flow_no, ok=True,
                    message=f"流水 {flow_no} 首次导入并登记付款台账 {parsed.amount_fen} 分（{currency}）",
                    payload={"amount_fen": parsed.amount_fen, "currency": currency,
                             "contract_code": row["合同编号"], "batch_id": row["导入批号"]},
                )
                imported.append({
                    "flow_no": flow_no,
                    "row_id": next_id,
                    "outcome": "imported",
                    "deduplicated": False,
                    "amount_fen": parsed.amount_fen,
                    "currency": currency,
                    "message": f"流水 {flow_no} 已导入：{parsed.yuan_text} {currency}",
                })

        return {
            "ok": not errors,
            "batch_id": batch_id,
            "source": source,
            "received": len(flows),
            "imported": imported,
            "duplicates": duplicates,
            "errors": errors,
            "imported_count": len(imported),
            "duplicate_count": len(duplicates),
            "new_total_fen": sum(i["amount_fen"] or 0 for i in imported),
        }


bank_flow_service = BankFlowService()
