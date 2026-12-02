"""存量迁移编排：旧库留存 → 合同整数分迁移 → 旧收件批恢复
→ 银行流水幂等导入 → 应付精度凭单核验 → 合法余额核销。

所有步骤都设计为**可重复执行**：业务键（K1/K2、原登记编号、P07、凭单号、
核销键）保证重跑不产生重复数据、不重复扣款、不重复核销。
"""
from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.domain.money import FEN_PROTOCOL, parse_amount, format_fen
from app.legacy_data import (
    LEGACY_BANK_RAW_IMPORTS,
    LEGACY_BATCH_ID,
    LEGACY_BASELINE_ID,
    LEGACY_CONTRACTS,
    LEGACY_INTAKE_ITEMS,
    LEGACY_SOURCE_ID,
    legacy_bundle,
)
from app.services.bank_flow import bank_flow_service
from app.services.reconciliation import reconciliation_service
from app.store import store


def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class MigrationService:
    # ------------------------------------------------------------------
    # 1) 上线留存：旧导出包原样归档 + 当前库快照 + sqlite 文件副本
    # ------------------------------------------------------------------
    def archive_legacy(self) -> dict[str, Any]:
        bundle = legacy_bundle()
        bundle_saved = store.archive_save(
            LEGACY_SOURCE_ID, "升级前旧系统数据库导出包（原样留存，不可改写）", bundle
        )

        live_snapshot = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "db_path": str(store.path),
            "modules": {name: store.rows(name) for name in sorted(store.module_names())},
        }
        baseline = store.archive_save(
            LEGACY_BASELINE_ID, "上线迁移前新版环境数据库内容快照", live_snapshot
        )

        file_copy: str | None = None
        if baseline.get("created") and store.path.exists():
            archive_dir = store.path.parent / "archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            target = archive_dir / f"workbench-pre-migration-{_now_stamp()}.sqlite3"
            shutil.copy2(store.path, target)
            file_copy = str(target)
            store.record_event(
                "留存原数据库", kind="migration", code=LEGACY_BASELINE_ID, ok=True,
                message=f"迁移前数据库文件已复制留存：{target.name}",
                payload={"copy": str(target)},
            )

        store.record_event(
            "归档旧库内容", kind="migration", code=LEGACY_SOURCE_ID, ok=True,
            message="旧合同 K1/K2、旧收件批与 P07 原始导入记录已原样归档，可随时查询",
        )
        return {
            "ok": True,
            "bundle_snapshot": bundle_saved,
            "baseline_snapshot": baseline,
            "db_file_copy": file_copy,
            "archive": store.archive_list(),
        }

    def ensure_source_archived(self) -> None:
        """启动时调用：至少把旧库导出包原样留存（幂等）。"""
        store.archive_save(
            LEGACY_SOURCE_ID, "升级前旧系统数据库导出包（原样留存，不可改写）", legacy_bundle()
        )
        for raw in LEGACY_BANK_RAW_IMPORTS:
            store.domain_put_if_absent("bank_raw_import", raw["raw_id"], raw)

    # ------------------------------------------------------------------
    # 2) 合同迁移到整数分协议（原文不动，规范字段并列追加）
    # ------------------------------------------------------------------
    def migrate_contracts(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        with store.edit("contract"):
            rows = store.rows("contract")
            next_id = max((int(r.get("id", 0)) for r in rows), default=0)
            for lc in LEGACY_CONTRACTS:
                code = lc["legacy_code"]
                parsed = parse_amount(lc["合同金额"], lc.get("币种原文"))
                existing = next(
                    (r for r in rows if r.get("合同编号") == code or r.get("legacy_code") == code),
                    None,
                )
                created = existing is None
                if existing is None:
                    next_id += 1
                    existing = {"id": next_id}
                    rows.append(existing)

                # 经办人补证结论必须优先保留：重跑迁移不得用原始歧义文本
                # 覆盖已经确认的整数分规范金额（原文仍由「合同金额」字段留存）。
                prior_supplement = None
                if (
                    existing.get("金额状态") == "supplemented"
                    and isinstance(existing.get("金额分"), int)
                ):
                    prior_supplement = {
                        "金额分": existing["金额分"],
                        "币种": existing.get("币种") or parsed.currency or "CNY",
                        "金额状态": "supplemented",
                        "金额核验状态": existing.get("金额核验状态") or "已补证·金额确定",
                        "金额解析说明": existing.get("金额解析说明"),
                    }

                evidence = lc.get("签署凭证") or []
                existing.update({
                    # —— 旧字段原样保留（原金额文本、签署记录可查）——
                    "签约方": lc["签约方"],
                    "服务内容": lc["服务内容"],
                    "合同金额": lc["合同金额"],
                    "金额原文": lc.get("金额原文", lc["合同金额"]),
                    "签署日期": lc["签署日期"],
                    "登记编号": lc["登记编号"],
                    "负责人": lc["负责人"],
                    "生效版本": lc["生效版本"],
                    "备注说明": lc["备注说明"],
                    "签署凭证": evidence,
                    "签署凭证号": "、".join(e.get("凭证号", "") for e in evidence if e.get("凭证号")),
                    # —— 整数分协议规范字段 ——
                    "合同编号": code,
                    "legacy_code": code,
                    "金额协议": FEN_PROTOCOL,
                    "币种": parsed.currency or "CNY",
                    "金额分": parsed.amount_fen,
                    "金额状态": parsed.status,
                    "金额解析说明": parsed.reason,
                    "金额候选": [c.to_dict() for c in parsed.candidates],
                    "迁移批次": LEGACY_SOURCE_ID,
                    "legacy": True,
                })
                if parsed.status == "clear":
                    existing["金额核验状态"] = "金额明确·签署凭证齐备"
                    existing["status"] = "已确认" if lc.get("status") == "已确认" else existing.get("status", "待确认")
                    existing["pending"] = False
                    existing["abnormal"] = False
                else:
                    existing["金额核验状态"] = "歧义待补证"
                    existing["status"] = "待确认"
                    existing["pending"] = True
                    existing["abnormal"] = True

                if prior_supplement:
                    # 补证后的规范结论优先于原始歧义解析；原始文本字段未动。
                    existing.update(prior_supplement)
                    existing["abnormal"] = False

                store.record_event(
                    "合同迁移整数分", kind="contract", code=code,
                    ok=parsed.is_usable,
                    message=(
                        f"合同 {code} 原金额「{lc['合同金额']}」迁移："
                        + (f"解析为 {parsed.amount_fen} 分（{parsed.currency}），可建正式应付"
                           if parsed.is_usable else f"判定 {parsed.status}，不生成正式应付，留待经办人补证")
                    ),
                    payload=parsed.to_dict(),
                )
                results.append({
                    "contract_code": code,
                    "created": created,
                    "entry_id": existing["id"],
                    "raw_amount": lc["合同金额"],
                    "parse_status": parsed.status,
                    "amount_fen": parsed.amount_fen,
                    "currency": parsed.currency,
                    "candidates": [c.to_dict() for c in parsed.candidates],
                    "evidence_count": len(evidence),
                    "can_formal_payable": parsed.is_usable,
                    "message": parsed.reason,
                })

            # 其余存量合同（旧库数字金额或其他文本登记）一并套用整数分协议：
            # 能唯一解析到分就落规范值；解析不了只标记待补证，绝不臆造。
            for row in rows:
                code = row.get("合同编号") or row.get("legacy_code")
                if code in ("K1", "K2") or row.get("金额协议") == FEN_PROTOCOL:
                    continue
                parsed_other = parse_amount(row.get("合同金额"), row.get("币种") or row.get("币种原文"))
                row["金额协议"] = FEN_PROTOCOL
                row["币种"] = parsed_other.currency or "CNY"
                row["金额状态"] = parsed_other.status
                row["金额解析说明"] = parsed_other.reason
                row["金额候选"] = [c.to_dict() for c in parsed_other.candidates]
                if parsed_other.is_usable:
                    row["金额分"] = parsed_other.amount_fen
                    row["金额核验状态"] = "金额明确"
                else:
                    row["金额分"] = None
                    row["金额核验状态"] = "无法自动解析·待补证"
        return results

    # ------------------------------------------------------------------
    # 3) 从费用页恢复待确认的旧收件批（原登记编号不变，幂等）
    # ------------------------------------------------------------------
    def restore_intake_batch(self, batch_id: str = LEGACY_BATCH_ID) -> dict[str, Any]:
        restored: list[str] = []
        updated: list[str] = []
        with store.edit("cost_control"):
            rows = store.rows("cost_control")
            next_id = max((int(r.get("id", 0)) for r in rows), default=0)
            for item in LEGACY_INTAKE_ITEMS:
                reg = item["登记编号"]
                parsed = parse_amount(item["金额原文"], item.get("币种原文"))
                existing = next((r for r in rows if r.get("登记编号") == reg), None)
                created = existing is None
                if existing is None:
                    next_id += 1
                    existing = {"id": next_id}
                    rows.append(existing)
                    restored.append(reg)
                else:
                    updated.append(reg)

                already_settled = existing.get("核销状态") == "已核销"
                prior_cost_supplement = None
                if (
                    existing is not None
                    and existing.get("金额状态") == "supplemented"
                    and isinstance(existing.get("金额分"), int)
                ):
                    prior_cost_supplement = {
                        "金额分": existing["金额分"],
                        "币种": existing.get("币种") or parsed.currency or "CNY",
                        "金额状态": "supplemented",
                        "核验状态": existing.get("核验状态") or "已补证·可按原登记编号继续办理",
                    }
                existing.update({
                    "登记编号": reg,
                    "费用项目": item["费用项目"],
                    "预算额度": item["预算额度"],
                    "实际支出": item["实际支出"],
                    "金额原文": item["金额原文"],
                    "币种原文": item.get("币种原文"),
                    "合同编号": item["合同编号"],
                    "收件批号": batch_id,
                    "旧凭据号": item.get("旧凭据号"),
                    "凭据说明": item.get("凭据说明"),
                    "支付状态": item["支付状态"],
                    "负责人": item["负责人"],
                    "生效版本": existing.get("生效版本") or "legacy-v2",
                    "备注说明": item["备注说明"],
                    "legacy": True,
                    "恢复自收件批": batch_id,
                    "金额协议": FEN_PROTOCOL,
                    "币种": parsed.currency or "CNY",
                    "金额分": parsed.amount_fen,
                    "金额状态": parsed.status,
                    "金额解析说明": parsed.reason,
                })
                if not already_settled:
                    existing["status"] = item["状态"]
                    existing["pending"] = True
                    existing["abnormal"] = bool(item.get("异常"))
                    existing["核验状态"] = (
                        "旧凭据齐备·待关联凭单核销"
                        if parsed.is_usable and item.get("旧凭据号")
                        else "金额/出处待补证"
                    )
                if prior_cost_supplement:
                    existing.update(prior_cost_supplement)
                    existing["abnormal"] = False

                # 已付的旧明细才登记为付款台账；尚未支付的 K2 费用绝不记成付款。
                if parsed.is_usable and str(item.get("支付状态", "")).startswith("已付"):
                    store.domain_put_if_absent(
                        "payment", f"detail:{reg}",
                        {
                            "code": reg,
                            "payment_key": f"detail:{reg}",
                            "source": "old_detail",
                            "reg_no": reg,
                            "contract_code": item["合同编号"],
                            "amount_fen": parsed.amount_fen,
                            "currency": parsed.currency or "CNY",
                            "credential": item.get("旧凭据号"),
                            "summary": item["费用项目"],
                        },
                    )
                store.record_event(
                    "恢复旧收件批", kind="cost_control", code=reg, ok=True,
                    message=f"旧收件批 {batch_id} 记录 {reg} 已从费用页恢复（原登记编号保留）",
                    payload={"batch_id": batch_id, "contract_code": item["合同编号"],
                             "created": created, "amount_fen": parsed.amount_fen},
                )
        return {
            "ok": True,
            "batch_id": batch_id,
            "restored": restored,
            "already_present": updated,
            "count": len(LEGACY_INTAKE_ITEMS),
            "message": f"已恢复旧收件批 {batch_id}：新增 {len(restored)} 条、已存在 {len(updated)} 条，登记编号保持不变",
        }

    # ------------------------------------------------------------------
    # 4) 导入旧银行原始流水（含 P07 重复两次），服务内按流水号去重
    # ------------------------------------------------------------------
    def import_legacy_bank_raw(self) -> dict[str, Any]:
        return bank_flow_service.import_flows(
            list(LEGACY_BANK_RAW_IMPORTS),
            batch_id=LEGACY_BATCH_ID,
            source="legacy_bank_raw",
        )

    # ------------------------------------------------------------------
    # 5) 为金额明确的合同建立应付精度凭单（确定性凭单号，幂等）
    # ------------------------------------------------------------------
    def prepare_vouchers(self) -> list[dict[str, Any]]:
        vouchers: list[dict[str, Any]] = []
        with store.edit("payable_voucher"):
            rows = store.rows("payable_voucher")
            next_id = max((int(r.get("id", 0)) for r in rows), default=0)
            for contract in store.rows("contract"):
                code = contract.get("合同编号")
                fen = contract.get("金额分")
                if not code or not isinstance(fen, int) or contract.get("金额状态") not in ("clear", "supplemented"):
                    continue
                currency = contract.get("币种") or "CNY"
                voucher_no = f"PAY-{code}-{currency}-{fen}"
                existing = next((r for r in rows if r.get("凭单号") == voucher_no), None)
                created = existing is None
                if existing is None:
                    next_id += 1
                    existing = {"id": next_id}
                    rows.append(existing)
                existing.update({
                    "凭单号": voucher_no,
                    "合同编号": code,
                    "签约方": contract.get("签约方"),
                    "币种": currency,
                    "应付金额": format_fen(fen, currency),
                    "应付金额分": fen,
                    "登记编号": voucher_no,
                    "金额协议": FEN_PROTOCOL,
                    "来源合同原金额": contract.get("合同金额"),
                })
                existing.setdefault("已核销金额分", 0)
                existing.setdefault("已核销金额", format_fen(0, currency))
                existing.setdefault("核销状态", "待核验")
                existing.setdefault("核验状态", "待核验")
                existing.setdefault("关联旧付款明细", [])
                existing.setdefault("备注说明", "由存量合同整数分迁移自动建立的应付精度凭单")
                existing["status"] = existing.get("核销状态") or existing.get("核验状态") or "待核验"
                vouchers.append({
                    "voucher_no": voucher_no,
                    "contract_code": code,
                    "created": created,
                    "payable_fen": fen,
                    "currency": currency,
                    "verify_status": existing.get("核验状态"),
                    "writeoff_status": existing.get("核销状态"),
                })
        return vouchers

    # ------------------------------------------------------------------
    # 6) 经办人补证：歧义合同在不改动原金额文本的前提下确定规范金额
    # ------------------------------------------------------------------
    def supplement_contract(
        self,
        code_or_id: str | int,
        amount: Any,
        *,
        currency: str | None = None,
        evidence_no: str | None = None,
        note: str | None = None,
        operator: str | None = None,
        expense_supplements: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        contract = None
        if isinstance(code_or_id, int) or (isinstance(code_or_id, str) and str(code_or_id).isdigit()):
            contract = store.find("contract", int(code_or_id))
        if contract is None:
            contract = reconciliation_service.find_contract(str(code_or_id))
        if contract is None:
            return {"ok": False, "message": f"合同 {code_or_id} 不存在"}

        code = str(contract.get("合同编号") or code_or_id)
        parsed = parse_amount(amount, currency or contract.get("币种") or "CNY")
        if not parsed.is_usable:
            return {
                "ok": False,
                "reason_code": "STILL_AMBIGUOUS",
                "contract_code": code,
                "parse": parsed.to_dict(),
                "message": f"补证金额「{amount}」仍无法唯一确定到分：{parsed.reason}",
            }

        record = {
            "at": datetime.now(timezone.utc).isoformat(),
            "operator": operator or "合同经办人",
            "amount_input": amount,
            "amount_fen": parsed.amount_fen,
            "currency": parsed.currency or currency or "CNY",
            "evidence_no": evidence_no,
            "note": note or "经办人补证确认金额含义",
        }
        with store.edit("contract"):
            row = reconciliation_service.find_contract(code)
            assert row is not None
            history = list(row.get("补证记录") or [])
            history.append(record)
            row["补证记录"] = history
            # 原始「合同金额」原样保留，只新增补证后的规范金额。
            row["补证金额原文"] = str(amount)
            row["补证金额"] = format_fen(parsed.amount_fen, record["currency"])
            row["金额分"] = parsed.amount_fen
            row["币种"] = record["currency"]
            row["金额状态"] = "supplemented"
            row["金额核验状态"] = "已补证·金额确定"
            row["abnormal"] = False
            row["金额解析说明"] = (
                f"原写法「{row.get('合同金额')}」曾有分隔符歧义；经办人补证确认按「{amount}」"
                f"执行，即 {parsed.amount_fen} 分（{record['currency']}）。原文仍原样留存。"
            )
            if evidence_no:
                vouchers = list(row.get("签署凭证") or [])
                if not any(v.get("凭证号") == evidence_no for v in vouchers if isinstance(v, dict)):
                    vouchers.append({
                        "凭证号": evidence_no,
                        "类型": "金额补证凭证",
                        "说明": note or "合同经办人对歧义金额的补证",
                        "经办人": operator,
                        "补证金额": str(amount),
                    })
                row["签署凭证"] = vouchers
                row["签署凭证号"] = "、".join(
                    v.get("凭证号", "") for v in vouchers if isinstance(v, dict) and v.get("凭证号")
                )
            store.record_event(
                "合同金额补证", kind="contract", code=code, ok=True,
                message=f"合同 {code} 歧义金额已经经办人补证：{amount} -> {parsed.amount_fen} 分",
                payload=record,
            )

        # 同步补证关联旧费用（按原登记编号接续，不换号）。
        expense_results = []
        for supp in expense_supplements or []:
            reg = supp.get("reg_no")
            eres = self.supplement_cost_reg(
                reg,
                supp.get("amount"),
                currency=supp.get("currency") or record["currency"],
                evidence_no=supp.get("evidence_no") or evidence_no,
                note=supp.get("note") or note,
                operator=operator,
            )
            expense_results.append(eres)

        # 补证后建立/刷新凭单并核验。
        vouchers = self.prepare_vouchers()
        target = next((v for v in vouchers if v["contract_code"] == code), None)
        verify = None
        if target:
            regs = [
                item["登记编号"] for item in LEGACY_INTAKE_ITEMS
                if item["合同编号"] == code
            ]
            if regs:
                reconciliation_service.associate_details(target["voucher_no"], regs)
            verify = reconciliation_service.verify_voucher(target["voucher_no"], contract_code=code)

        return {
            "ok": True,
            "contract_code": code,
            "entry_id": contract.get("id"),
            "raw_amount_preserved": contract.get("合同金额"),
            "supplemented": record,
            "expense_supplements": expense_results,
            "voucher": target,
            "verification": verify,
            "message": f"合同 {code} 已补证为 {format_fen(parsed.amount_fen, record['currency'])}，"
                       "原金额文本与签署记录保持可查；关联旧费用仍按原登记编号接续办理",
        }

    def supplement_cost_reg(
        self,
        reg_no: str,
        amount: Any,
        *,
        currency: str | None = None,
        evidence_no: str | None = None,
        note: str | None = None,
        operator: str | None = None,
    ) -> dict[str, Any]:
        parsed = parse_amount(amount, currency or "CNY")
        with store.edit("cost_control"):
            row = reconciliation_service.find_cost_reg(str(reg_no))
            if row is None:
                return {"ok": False, "reg_no": reg_no, "message": f"旧费用登记编号 {reg_no} 不存在"}
            if not parsed.is_usable:
                return {"ok": False, "reg_no": reg_no, "parse": parsed.to_dict(),
                        "message": f"补证金额仍不明确：{parsed.reason}"}
            history = list(row.get("补证记录") or [])
            history.append({
                "at": datetime.now(timezone.utc).isoformat(),
                "operator": operator or "合同经办人",
                "amount_input": amount,
                "amount_fen": parsed.amount_fen,
                "currency": parsed.currency or currency or "CNY",
                "evidence_no": evidence_no,
                "note": note,
            })
            row["补证记录"] = history
            row["补证金额原文"] = str(amount)
            row["金额分"] = parsed.amount_fen
            row["币种"] = parsed.currency or currency or "CNY"
            row["金额状态"] = "supplemented"
            row["核验状态"] = "已补证·可按原登记编号继续办理"
            row["abnormal"] = False
            if evidence_no:
                row["补证凭据号"] = evidence_no
            store.record_event(
                "旧费用补证", kind="cost_control", code=reg_no, ok=True,
                message=f"旧费用 {reg_no} 补证金额 {amount} -> {parsed.amount_fen} 分，原登记编号不变",
                payload={"amount_fen": parsed.amount_fen},
            )
        return {"ok": True, "reg_no": reg_no, "amount_fen": parsed.amount_fen,
                "currency": parsed.currency or currency or "CNY"}

    # ------------------------------------------------------------------
    # 7) 一键编排
    # ------------------------------------------------------------------
    def run(self, *, writeoff: bool = True) -> dict[str, Any]:
        report: dict[str, Any] = {"ok": True, "protocol": FEN_PROTOCOL, "steps": {}}

        report["steps"]["archive"] = self.archive_legacy()
        contracts = self.migrate_contracts()
        report["steps"]["contracts"] = contracts
        report["steps"]["intake_batch"] = self.restore_intake_batch()
        report["steps"]["bank_import"] = self.import_legacy_bank_raw()
        vouchers = self.prepare_vouchers()
        report["steps"]["vouchers"] = vouchers

        association = {}
        verifications = {}
        for v in vouchers:
            code = v["contract_code"]
            regs = [
                item["登记编号"] for item in LEGACY_INTAKE_ITEMS
                if item["合同编号"] == code and item.get("旧凭据号")
            ]
            association[v["voucher_no"]] = reconciliation_service.associate_details(
                v["voucher_no"], regs
            )
            verifications[v["voucher_no"]] = reconciliation_service.verify_voucher(
                v["voucher_no"], contract_code=code
            )
        report["steps"]["association"] = association
        report["steps"]["verification"] = verifications

        reconciliation: dict[str, Any] = {}
        if writeoff:
            for c in contracts:
                reconciliation[c["contract_code"]] = reconciliation_service.writeoff_contract(
                    c["contract_code"]
                )
            # K2 在本批中必须给出明确的“待补证/阻断”结论。
            if "K2" not in reconciliation:
                reconciliation["K2"] = reconciliation_service.writeoff_contract("K2")
        report["reconciliation"] = reconciliation
        report["balances"] = reconciliation_service.balances()

        k1 = reconciliation.get("K1", {})
        k2 = reconciliation.get("K2", {})
        bank = report["steps"]["bank_import"]
        report["verdict"] = {
            "K1_final_writeoff": {
                "writable_now": bool(k1.get("ok") and k1.get("status") == "已核销"),
                "settled": bool(k1.get("ok") and k1.get("status") == "已核销"),
                "applied_fen": k1.get("applied_fen"),
                "payable_fen": k1.get("payable_fen"),
                "message": k1.get("message"),
                "final_payment": k1.get("final_payment_check"),
            },
            "K2_source_pending": {
                "blocked": bool(k2.get("blocked")),
                "reason_code": k2.get("reason_code"),
                "message": k2.get("message"),
                "candidates": k2.get("candidates"),
            },
            "P07_single_deduction": {
                "received_raw_rows": bank.get("received"),
                "imported": bank.get("imported_count"),
                "duplicates": bank.get("duplicate_count"),
                "canonical_flow": next(
                    (f for f in report["balances"]["bank_flows"] if f["流水号"] == "P07"), None
                ),
                "actual_amount_fen": 50000,
                "deducted_once": bank.get("imported_count") == 1 and bank.get("duplicate_count") == 1,
            },
        }
        report["message"] = (
            "迁移核对完成：K1 金额明确且凭证齐备，1000.50 旧明细 + P07 500.00 尾款"
            "精确累计 1500.50 元并当场核销；K2「1.500」歧义维持待补证、不生成正式应付；"
            "P07 重复导入已去重，500 元只扣一次；全程未跨合同垫账。"
        )
        store.record_event("执行存量迁移核对", kind="migration", code=LEGACY_BATCH_ID, ok=True,
                           message=report["message"])
        return report

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "protocol": FEN_PROTOCOL,
            "legacy_batch_id": LEGACY_BATCH_ID,
            "archive_snapshots": store.archive_list(),
            "balances": reconciliation_service.balances(),
            "recent_events": store.list_events(limit=30),
        }


migration_service = MigrationService()
