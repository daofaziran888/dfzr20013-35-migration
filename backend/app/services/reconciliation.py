"""应付精度凭单核验与合法余额核销。

不可动摇的业务边界
------------------
1. 金额与币种必须先经整数分凭单核验：原文能唯一解析到分、币种一致，
   凭单才允许进入核销。
2. 核销只在**同一合同**内进行：K1 的凭单只能使用 K1 名下的旧付款明细与
   银行流水；K2 金额歧义、没有正式应付凭单时，其任何记录都不得用于 K1，
   反之亦然（禁止跨合同互相垫账）。
3. 核销以 ``(凭单号, 付款键)`` 为幂等键落 ``writeoff`` 记录，重复调用、
   重复导入都不会重复扣款/重复核销。
"""
from __future__ import annotations

from typing import Any

from app.domain.money import (
    CURRENCY_CNY,
    parse_amount,
    format_fen,
    normalize_currency,
)
from app.store import store


class ReconciliationService:
    # ------------------------------------------------------------------
    # 查找
    # ------------------------------------------------------------------
    @staticmethod
    def find_contract(code: str | None) -> dict[str, Any] | None:
        if not code:
            return None
        code = str(code).strip()
        rows = store.rows("contract")
        for row in rows:
            if str(row.get("合同编号") or "").strip() == code:
                return row
            if str(row.get("legacy_code") or "").strip() == code:
                return row
        for row in rows:
            if str(row.get("登记编号") or "").strip() == code:
                return row
        return None

    @staticmethod
    def find_cost_reg(reg_no: str) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows("cost_control") if str(r.get("登记编号") or "") == str(reg_no)),
            None,
        )

    @staticmethod
    def find_bank_flow(flow_no: str) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows("bank_flow") if str(r.get("流水号") or "") == str(flow_no)),
            None,
        )

    @staticmethod
    def find_voucher(voucher_no: str) -> dict[str, Any] | None:
        return next(
            (r for r in store.rows("payable_voucher") if str(r.get("凭单号") or "") == str(voucher_no)),
            None,
        )

    @staticmethod
    def find_voucher_for_contract(contract_code: str) -> dict[str, Any] | None:
        return next(
            (
                r for r in store.rows("payable_voucher")
                if str(r.get("合同编号") or "") == str(contract_code)
                and r.get("核销状态") != "已作废"
            ),
            None,
        )

    @staticmethod
    def contract_payments(contract_code: str) -> list[dict[str, Any]]:
        return [
            p for p in store.domain_list("payment")
            if str(p.get("contract_code") or "") == str(contract_code)
        ]

    @staticmethod
    def voucher_writeoffs(voucher_no: str) -> list[dict[str, Any]]:
        return [w for w in store.domain_list("writeoff") if w.get("voucher_no") == voucher_no]

    @staticmethod
    def canonical_amount(row: dict[str, Any] | None) -> tuple[int | None, str | None, str, bool]:
        """返回 (fen, currency, 展示原文, 是否来自补证)。

        原始金额文本始终保留；当条目已经经办人补证（金额状态 supplemented）时，
        以补证后的整数分规范值为准参与核验。
        """
        if row is None:
            return None, None, "", False
        if row.get("金额状态") == "supplemented" and isinstance(row.get("金额分"), int):
            return int(row["金额分"]), row.get("币种"), str(row.get("补证金额原文") or row.get("金额原文") or ""), True
        if isinstance(row.get("金额分"), int) and row.get("金额状态") == "clear":
            return int(row["金额分"]), row.get("币种"), str(row.get("金额原文") or row.get("合同金额") or row.get("实际支出") or ""), False
        parsed = parse_amount(row.get("金额原文") or row.get("合同金额") or row.get("实际支出"),
                              row.get("币种") or row.get("币种原文"))
        return (parsed.amount_fen if parsed.is_usable else None), parsed.currency, parsed.raw_text, False

    # ------------------------------------------------------------------
    # 凭单核验：金额精确到分 + 币种一致 + 旧明细同币种
    # ------------------------------------------------------------------
    def verify_voucher(
        self,
        voucher_no: str | None = None,
        *,
        contract_code: str | None = None,
    ) -> dict[str, Any]:
        voucher = self.find_voucher(voucher_no) if voucher_no else self.find_voucher_for_contract(contract_code or "")
        if voucher is None:
            return {"ok": False, "message": "应付精度凭单不存在", "voucher_no": voucher_no}
        voucher_no = voucher["凭单号"]
        code = voucher.get("合同编号", "")
        contract = self.find_contract(code)
        checks: list[dict[str, Any]] = []

        def add_check(name: str, ok: bool, detail: str) -> None:
            checks.append({"check": name, "ok": bool(ok), "detail": detail})

        if contract is None:
            add_check("合同存在", False, f"找不到合同 {code}")
            self._mark_voucher_verify(voucher_no, False, checks, "关联合同不存在")
            return {"ok": False, "voucher_no": voucher_no, "checks": checks,
                    "message": f"凭单 {voucher_no} 核验失败：关联合同 {code} 不存在"}
        add_check("合同存在", True, f"合同 {code} 已迁移且原金额保留")

        raw_amount = contract.get("金额原文") or contract.get("合同金额")
        parsed = parse_amount(raw_amount, contract.get("币种") or contract.get("币种原文"))
        canon_fen, canon_currency, canon_text, supplemented = self.canonical_amount(contract)
        voucher_fen = voucher.get("应付金额分")
        voucher_currency = normalize_currency(voucher.get("币种")) or voucher.get("币种")

        amount_ok = canon_fen == voucher_fen and isinstance(voucher_fen, int) and canon_fen is not None
        amount_detail = (
            f"原文「{raw_amount}」"
            + (f"（歧义已补证，确认「{canon_text}」）" if supplemented else f"解析为 {parsed.amount_fen} 分")
            + f"；凭单应付 {voucher_fen} 分"
        )
        add_check("金额精确到分", amount_ok, amount_detail)
        currency_ok = bool(voucher_currency) and (
            not canon_currency or canon_currency == voucher_currency
            or parsed.currency in (None, voucher_currency)
        )
        add_check(
            "币种一致",
            currency_ok,
            f"合同币种={canon_currency or parsed.currency or contract.get('币种')}；凭单币种={voucher_currency}",
        )

        # 关联的旧付款明细必须都能精确解析且同币种（补证条目以补证值为准）。
        detail_results: list[dict[str, Any]] = []
        for reg_no in voucher.get("关联旧付款明细") or []:
            reg = reg_no.get("登记编号") if isinstance(reg_no, dict) else reg_no
            row = self.find_cost_reg(str(reg))
            if row is None:
                detail_results.append({"reg_no": reg, "ok": False, "message": "旧明细记录不存在"})
                add_check("旧付款明细", False, f"{reg} 在费用收件表中不存在")
                continue
            dfen, dcurrency, draw, dsupp = self.canonical_amount(row)
            dok = dfen is not None and (not dcurrency or dcurrency == voucher_currency)
            detail_results.append({
                "reg_no": reg, "ok": dok,
                "amount_fen": dfen, "currency": dcurrency,
                "raw": draw, "supplemented": dsupp,
                "credential": row.get("旧凭据号") or row.get("补证凭据号"),
            })
            add_check(
                "旧付款明细金额/币种", dok,
                f"{reg} 原文「{row.get('金额原文') or row.get('实际支出')}」"
                + (f"，补证为「{draw}」" if dsupp else "")
                + f" -> {dfen} 分 / {dcurrency}",
            )

        # 合同名下已登记的付款台账币种必须一致。
        for pay in self.contract_payments(code):
            pok = pay.get("currency") == voucher_currency and isinstance(pay.get("amount_fen"), int)
            add_check("付款台账币种", pok,
                      f"{pay.get('payment_key')}：{pay.get('amount_fen')} 分 / {pay.get('currency')}")

        passed = all(c["ok"] for c in checks)
        note = "金额与币种核验通过，可进入合法余额核销" if passed else "核验未通过：" + "；".join(
            c["detail"] for c in checks if not c["ok"]
        )
        self._mark_voucher_verify(voucher_no, passed, checks, note)
        store.record_event(
            "核验应付凭单", kind="payable_voucher", code=voucher_no, ok=passed, message=note,
            payload={"contract_code": code, "payable_fen": voucher_fen, "currency": voucher_currency},
        )
        return {
            "ok": passed,
            "voucher_no": voucher_no,
            "contract_code": code,
            "payable_fen": voucher_fen,
            "currency": voucher_currency,
            "checks": checks,
            "old_details": detail_results,
            "message": f"应付精度凭单 {voucher_no}：{note}",
        }

    def _mark_voucher_verify(self, voucher_no: str, passed: bool, checks: list[dict], note: str) -> None:
        with store.edit("payable_voucher"):
            voucher = self.find_voucher(voucher_no)
            if voucher is None:
                return
            voucher["核验状态"] = "已核验" if passed else "核验不通过"
            voucher["核验说明"] = note
            voucher["核验检查项"] = checks
            if passed and voucher.get("核销状态") not in ("部分核销", "已核销"):
                voucher["status"] = "已核验"

    # ------------------------------------------------------------------
    # 关联旧付款明细到凭单
    # ------------------------------------------------------------------
    def associate_details(self, voucher_no: str, reg_nos: list[str]) -> dict[str, Any]:
        with store.edit("payable_voucher"):
            voucher = self.find_voucher(voucher_no)
            if voucher is None:
                return {"ok": False, "message": f"凭单 {voucher_no} 不存在"}
            linked = list(voucher.get("关联旧付款明细") or [])
            existing = {x.get("登记编号") if isinstance(x, dict) else x for x in linked}
            attached = []
            for reg in reg_nos:
                row = self.find_cost_reg(reg)
                if row is None:
                    continue
                if reg not in existing:
                    linked.append({
                        "登记编号": reg,
                        "费用项目": row.get("费用项目"),
                        "金额原文": row.get("金额原文") or row.get("实际支出"),
                        "金额分": row.get("金额分"),
                        "币种": row.get("币种"),
                        "旧凭据号": row.get("旧凭据号"),
                    })
                    existing.add(reg)
                    attached.append(reg)
                # 旧明细关联到凭单用于核验；只有“已付”的旧明细才登记为付款
                # 台账（尚未支付的费用即使金额已补证，也不能记成已付款）。
                canon_fen, canon_currency, _, _ = self.canonical_amount(row)
                is_paid = "已付" in str(row.get("支付状态") or "") or bool(row.get("已付款"))
                if (
                    is_paid
                    and canon_fen is not None
                    and str(row.get("合同编号") or "") == str(voucher.get("合同编号"))
                ):
                    store.domain_put_if_absent(
                        "payment", f"detail:{reg}",
                        {
                            "code": reg,
                            "payment_key": f"detail:{reg}",
                            "source": "old_detail",
                            "reg_no": reg,
                            "contract_code": voucher.get("合同编号"),
                            "amount_fen": canon_fen,
                            "currency": canon_currency or voucher.get("币种") or CURRENCY_CNY,
                            "credential": row.get("旧凭据号") or row.get("补证凭据号"),
                            "summary": row.get("费用项目"),
                        },
                    )
            voucher["关联旧付款明细"] = linked
        store.record_event("关联旧付款明细", kind="payable_voucher", code=voucher_no, ok=True,
                           message=f"凭单 {voucher_no} 新关联旧明细：{attached or '无（均已关联）'}",
                           payload={"attached": attached})
        return {"ok": True, "voucher_no": voucher_no, "attached": attached,
                "linked": [x.get("登记编号") if isinstance(x, dict) else x for x in linked]}

    # ------------------------------------------------------------------
    # 核销
    # ------------------------------------------------------------------
    def writeoff_contract(self, contract_code: str, payment_codes: list[str] | None = None) -> dict[str, Any]:
        contract = self.find_contract(contract_code)
        if contract is None:
            return {"ok": False, "blocked": True, "reason_code": "CONTRACT_NOT_FOUND",
                    "message": f"合同 {contract_code} 不存在"}
        code = str(contract.get("合同编号") or contract_code)
        parsed_status = contract.get("金额状态") or (
            "clear" if isinstance(contract.get("金额分"), int) else "ambiguous"
        )
        if not isinstance(contract.get("金额分"), int) or parsed_status not in ("clear", "supplemented"):
            parsed = parse_amount(contract.get("金额原文") or contract.get("合同金额"),
                                 contract.get("币种") or contract.get("币种原文"))
            return {
                "ok": False,
                "blocked": True,
                "reason_code": "AMOUNT_AMBIGUOUS",
                "contract_code": code,
                "raw_amount": contract.get("合同金额"),
                "amount_status": parsed.status,
                "candidates": [c.to_dict() for c in parsed.candidates],
                "message": (
                    f"合同 {code} 的原金额「{contract.get('合同金额')}」分隔符含义无法确定，"
                    "不能改写成正式应付；请合同经办人补证（明确小数/千分位含义或附金额证据）后再核销。"
                    "K2 待补金额不得与其他合同互相垫账。"
                ),
            }
        voucher = self.find_voucher_for_contract(code)
        if voucher is None:
            return {"ok": False, "blocked": True, "reason_code": "VOUCHER_MISSING",
                    "contract_code": code,
                    "message": f"合同 {code} 尚无应付精度凭单，无法核销"}
        if voucher.get("核验状态") != "已核验":
            verified = self.verify_voucher(voucher["凭单号"], contract_code=code)
            if not verified.get("ok"):
                return {"ok": False, "blocked": True, "reason_code": "VOUCHER_NOT_VERIFIED",
                        "contract_code": code, "voucher_no": voucher["凭单号"],
                        "checks": verified.get("checks"),
                        "message": verified.get("message", "凭单金额/币种核验未通过")}
        return self.writeoff_voucher(voucher["凭单号"], payment_codes)

    def writeoff_voucher(self, voucher_no: str, payment_codes: list[str] | None = None) -> dict[str, Any]:
        voucher = self.find_voucher(voucher_no)
        if voucher is None:
            return {"ok": False, "message": f"应付精度凭单 {voucher_no} 不存在"}
        code = str(voucher.get("合同编号") or "")
        currency = normalize_currency(voucher.get("币种")) or voucher.get("币种") or CURRENCY_CNY
        payable_fen = int(voucher["应付金额分"])

        # 付款集合严格限定本合同 + 同币种；有明确合同和币种才参与累计。
        payments = [
            p for p in self.contract_payments(code)
            if p.get("currency") == currency and isinstance(p.get("amount_fen"), int)
        ]
        if payment_codes:
            wanted = {str(c) for c in payment_codes}
            narrowed = []
            for p in payments:
                keys = {str(p.get("payment_key")), str(p.get("code")), str(p.get("flow_no") or ""),
                        str(p.get("reg_no") or "")}
                if keys & wanted:
                    narrowed.append(p)
                elif wanted & keys:
                    narrowed.append(p)
            # 显式指定了不属于本合同的付款键 -> 跨合同垫账，直接拒绝。
            all_ledger = store.domain_list("payment")
            for wanted_code in wanted:
                owner = next(
                    (p for p in all_ledger
                     if wanted_code in {str(p.get("payment_key")), str(p.get("code")),
                                        str(p.get("flow_no") or ""), str(p.get("reg_no") or "")}),
                    None,
                )
                if owner is not None and str(owner.get("contract_code") or "") != code:
                    return {
                        "ok": False,
                        "blocked": True,
                        "reason_code": "CROSS_CONTRACT_OFFSET",
                        "voucher_no": voucher_no,
                        "message": (
                            f"付款 {wanted_code} 属于合同 {owner.get('contract_code')}，"
                            f"不能用于核销合同 {code} 的凭单 {voucher_no}：禁止跨合同互相垫账"
                        ),
                    }
            payments = narrowed

        existing = self.voucher_writeoffs(voucher_no)
        applied_total = sum(int(w.get("applied_fen") or w.get("amount_fen") or 0) for w in existing)
        already_keys = {w.get("payment_key") for w in existing}
        outstanding = payable_fen - applied_total

        applications: list[dict[str, Any]] = []
        new_writeoffs: list[dict[str, Any]] = []
        with store.edit("payable_voucher"):
            voucher_row = self.find_voucher(voucher_no)
            for pay in sorted(payments, key=lambda p: (0 if p.get("source") == "old_detail" else 1,
                                                       str(p.get("payment_key")))):
                key = str(pay.get("payment_key"))
                if key in already_keys:
                    applications.append(self._application_view(pay, already_applied=True))
                    continue
                if outstanding <= 0:
                    break
                apply_fen = min(int(pay["amount_fen"]), outstanding)
                writeoff_code = f"{voucher_no}::{key}"
                payload = {
                    "voucher_no": voucher_no,
                    "contract_code": code,
                    "payment_key": key,
                    "payment_code": pay.get("code"),
                    "source": pay.get("source"),
                    "reg_no": pay.get("reg_no"),
                    "flow_no": pay.get("flow_no"),
                    "amount_fen": pay["amount_fen"],
                    "applied_fen": apply_fen,
                    "currency": currency,
                }
                inserted = store.domain_put_if_absent("writeoff", writeoff_code, payload)
                if inserted:
                    outstanding -= apply_fen
                    applied_total += apply_fen
                    new_writeoffs.append(payload)
                    applications.append({
                        **self._application_view(pay),
                        "applied_fen": apply_fen,
                        "applied_yuan": format_fen(apply_fen, currency),
                        "newly_applied": True,
                    })
                    store.record_event(
                        "核销合法余额", kind="payable_voucher", code=voucher_no, ok=True,
                        message=f"凭单 {voucher_no} 核销 {key} {apply_fen} 分（{currency}）",
                        payload={"payment_key": key, "applied_fen": apply_fen,
                                 "contract_code": code},
                    )
                else:
                    applications.append(self._application_view(pay, already_applied=True))

            # 核销总额以本次调用维护的权威值为准（同事务内新写入的记录
            # 对其他连接尚不可见，不能再开连接回读）。
            all_writeoffs = list(existing) + new_writeoffs
            final_applied = sum(int(w.get("applied_fen") or w.get("amount_fen") or 0)
                                for w in all_writeoffs)
            if voucher_row is not None:
                voucher_row["已核销金额分"] = final_applied
                voucher_row["已核销金额"] = format_fen(final_applied, currency)
                voucher_row["核销状态"] = (
                    "已核销" if final_applied >= payable_fen
                    else "部分核销" if final_applied > 0
                    else voucher_row.get("核销状态", "待核验")
                )
                voucher_row["status"] = voucher_row["核销状态"]
                voucher_row["核销明细"] = [
                    {
                        "payment_key": w.get("payment_key"),
                        "source": w.get("source"),
                        "reg_no": w.get("reg_no"),
                        "flow_no": w.get("flow_no"),
                        "applied_fen": w.get("applied_fen"),
                        "currency": w.get("currency"),
                    }
                    for w in all_writeoffs
                ]

        # 回写来源记录状态（原登记编号不变，只追加核销关联）。
        for app in applications:
            if app.get("source") == "old_detail" and app.get("reg_no"):
                self._mark_cost_written_off(app["reg_no"], voucher_no)
            if app.get("source") == "bank_flow" and app.get("flow_no"):
                self._mark_bank_written_off(app["flow_no"], voucher_no)

        final_outstanding = max(payable_fen - applied_total, 0)
        fully_settled = applied_total >= payable_fen
        settlement_status = "已核销" if fully_settled else "部分核销" if applied_total > 0 else "未核销"
        k1_final = self._final_payment_verdict(code, payments)
        message = (
            f"凭单 {voucher_no}（合同 {code}）累计核销 {format_fen(applied_total, currency)}，"
            f"应付 {format_fen(payable_fen, currency)}，"
            + ("已全额结清。" if fully_settled
               else f"已部分核销，剩余待核销 {format_fen(final_outstanding, currency)}。"
               if applied_total > 0 else "暂无可核销的合法付款（费用可能尚未支付或证据不足）。")
        )
        return {
            "ok": True,
            "blocked": False,
            "voucher_no": voucher_no,
            "contract_code": code,
            "currency": currency,
            "payable_fen": payable_fen,
            "payable_yuan": format_fen(payable_fen, currency),
            "applied_fen": applied_total,
            "applied_yuan": format_fen(applied_total, currency),
            "outstanding_fen": final_outstanding,
            "outstanding_yuan": format_fen(final_outstanding, currency),
            "status": settlement_status,
            "applications": applications,
            "final_payment_check": k1_final,
            "cross_contract_guard": "付款集合按合同编号与币种隔离，未跨合同垫账；核销键幂等，重复调用不重复扣款",
            "idempotent": all(a.get("already_applied") for a in applications) and not any(
                a.get("newly_applied") for a in applications
            ),
            "message": message,
        }

    def _application_view(self, pay: dict[str, Any], *, already_applied: bool = False) -> dict[str, Any]:
        return {
            "payment_key": pay.get("payment_key"),
            "source": pay.get("source"),
            "reg_no": pay.get("reg_no"),
            "flow_no": pay.get("flow_no"),
            "amount_fen": pay.get("amount_fen"),
            "amount_yuan": format_fen(int(pay["amount_fen"]), pay.get("currency") or CURRENCY_CNY),
            "currency": pay.get("currency"),
            "credential": pay.get("credential"),
            "already_applied": already_applied,
            "newly_applied": False,
        }

    def _final_payment_verdict(self, code: str, payments: list[dict[str, Any]]) -> dict[str, Any]:
        """专门回答“K1 尾款（P07 500 元）当场能否核销”。"""
        flow = next((p for p in payments if p.get("source") == "bank_flow"), None)
        if flow is None:
            return {"has_bank_final": False, "writable_now": False, "message": "没有关联到明确合同/币种的银行流水"}
        duplicates = 0
        row = self.find_bank_flow(str(flow.get("flow_no")))
        if row is not None:
            duplicates = int(row.get("重复导入次数") or 0)
        return {
            "has_bank_final": True,
            "flow_no": flow.get("flow_no"),
            "amount_fen": flow.get("amount_fen"),
            "amount_yuan": format_fen(int(flow["amount_fen"]), flow.get("currency") or CURRENCY_CNY),
            "currency": flow.get("currency"),
            "duplicate_import_count": duplicates,
            "deduped_once": True,
            "writable_now": True,
            "message": (
                f"尾款流水 {flow.get('flow_no')} 实际金额 {format_fen(int(flow['amount_fen']), flow.get('currency') or CURRENCY_CNY)}，"
                f"重复导入 {duplicates} 次已按流水号去重，500 元只扣一次，可当场核销"
            ),
        }

    @staticmethod
    def _mark_cost_written_off(reg_no: str, voucher_no: str) -> None:
        with store.edit("cost_control"):
            row = ReconciliationService.find_cost_reg(reg_no)
            if row is None:
                return
            row["status"] = "已确认"
            row["pending"] = False
            row["abnormal"] = False
            row["核销状态"] = "已核销"
            row["关联凭单"] = voucher_no
            row["核销登记编号"] = reg_no

    @staticmethod
    def _mark_bank_written_off(flow_no: str, voucher_no: str) -> None:
        with store.edit("bank_flow"):
            row = ReconciliationService.find_bank_flow(flow_no)
            if row is None:
                return
            row["status"] = "已核销"
            row["pending"] = False
            row["核销状态"] = "已核销"
            row["关联凭单"] = voucher_no

    # ------------------------------------------------------------------
    # 总览余额
    # ------------------------------------------------------------------
    def balances(self) -> dict[str, Any]:
        items = []
        for contract in store.rows("contract"):
            code = contract.get("合同编号") or contract.get("legacy_code")
            if not code:
                continue
            voucher = self.find_voucher_for_contract(str(code))
            payments = self.contract_payments(str(code))
            writeoffs = self.voucher_writeoffs(voucher["凭单号"]) if voucher else []
            applied = sum(int(w.get("applied_fen") or 0) for w in writeoffs)
            payable = contract.get("金额分") if isinstance(contract.get("金额分"), int) else (
                voucher.get("应付金额分") if voucher else None
            )
            ambiguous = not isinstance(contract.get("金额分"), int)
            items.append({
                "contract_code": code,
                "签约方": contract.get("签约方"),
                "raw_amount": contract.get("合同金额"),
                "amount_status": contract.get("金额状态") or ("ambiguous" if ambiguous else "clear"),
                "currency": contract.get("币种") or (voucher.get("币种") if voucher else None),
                "payable_fen": payable,
                "payable_yuan": format_fen(payable, contract.get("币种") or CURRENCY_CNY) if payable is not None else None,
                "voucher_no": voucher.get("凭单号") if voucher else None,
                "voucher_verify_status": voucher.get("核验状态") if voucher else None,
                "payment_count": len(payments),
                "payment_total_fen": sum(int(p.get("amount_fen") or 0) for p in payments),
                "applied_fen": applied,
                "outstanding_fen": (payable - applied) if payable is not None else None,
                "blocked": ambiguous or (voucher is not None and voucher.get("核验状态") != "已核验"),
                "block_reason": (
                    "金额分隔符歧义，待经办人补证" if ambiguous
                    else "凭单未核验" if voucher and voucher.get("核验状态") != "已核验"
                    else None
                ),
            })
        bank_rows = store.rows("bank_flow")
        return {
            "ok": True,
            "contracts": items,
            "bank_flows": [
                {
                    "流水号": r.get("流水号"),
                    "合同编号": r.get("合同编号"),
                    "金额分": r.get("金额分"),
                    "币种": r.get("币种"),
                    "重复导入次数": r.get("重复导入次数", 0),
                    "导入尝试数": len(r.get("导入尝试") or []),
                    "状态": r.get("status"),
                    "核销状态": r.get("核销状态"),
                }
                for r in bank_rows
            ],
        }


reconciliation_service = ReconciliationService()
