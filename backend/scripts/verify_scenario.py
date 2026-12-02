#!/usr/bin/env python3
"""存量迁移场景端到端核验（直接驱动服务层，无需 HTTP 依赖）。

覆盖任务书的全部硬不变量：
1. K1 原文「1500.50 元」+ 签署凭证原样可查，迁移为 150050 分 CNY；
2. K2「1.500」判定歧义，绝不生成正式应付，候选 150/150000 分；
3. 旧收件批从费用页恢复，K1 待确认记录 COST-OLD-K1-01 与 K2 未付费用
   COST-OLD-K2-01 保留原登记编号；
4. P07（500 元 CNY）重复导入只生成一条流水、台账只记一次、只扣一次；
5. K1：1000.50 旧明细 + 500.00 P07 = 1500.50，凭单核验金额币种后当场全额核销；
6. K2 阻断在待补证，且 K1 核销不使用 K2 任何记录（禁止跨合同垫账）；
7. 补证后 K2 同一登记编号继续办理，凭单可建可核验（费用未付则不核销）；
8. 全流程重跑幂等，核销/扣款不重复；
9. 归档快照可原样读取旧库内容。

用法：.venv/bin/python scripts/verify_scenario.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

# 必须在导入 app 之前指定独立数据库，避免污染默认 runtime 库。
_TMP = Path(tempfile.mkdtemp(prefix="wedding-verify-"))
os.environ["WORKBENCH_DB"] = str(_TMP / "verify.sqlite3")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.store import store  # noqa: E402
from app.services.migration import migration_service  # noqa: E402
from app.services.reconciliation import reconciliation_service  # noqa: E402
from app.services.bank_flow import bank_flow_service  # noqa: E402
from app.services import service_for  # noqa: E402
from app.legacy_data import LEGACY_SOURCE_ID  # noqa: E402

FAILURES: list[str] = []
CHECKS = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global CHECKS
    CHECKS += 1
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" :: {detail}" if detail not in ("", None) else ""))
    if not condition:
        FAILURES.append(f"{name} :: {detail}")


def main() -> int:
    # ---- 0. 启动即归档旧库导出包 ---------------------------------------
    migration_service.ensure_source_archived()
    snap = store.archive_get(LEGACY_SOURCE_ID)
    check("旧库导出包启动即原样归档", snap is not None, snap and snap["id"])
    if snap:
        bundle = snap["payload"]
        check("归档含 K1/K2/P07/收件批",
              {c["legacy_code"] for c in bundle["contracts"]} == {"K1", "K2"}
              and len(bundle["bank_raw_imports"]) == 2
              and bundle["bank_raw_imports"][0]["flow_no"] == "P07")

    # ---- 0.5 先从费用页恢复待确认旧收件批（run 内会幂等再恢复） --------
    pre_batch = migration_service.restore_intake_batch()
    check("费用页恢复旧收件批 2 条且均为新增",
          pre_batch["count"] == 2
          and set(pre_batch["restored"]) == {"COST-OLD-K1-01", "COST-OLD-K2-01"},
          pre_batch["message"])
    pre_k1 = reconciliation_service.find_cost_reg("COST-OLD-K1-01")
    pre_k2 = reconciliation_service.find_cost_reg("COST-OLD-K2-01")
    check("恢复瞬间 K1 记录为待确认、原登记编号/金额/旧凭据齐全",
          pre_k1 is not None and pre_k1["status"] == "待确认"
          and pre_k1["登记编号"] == "COST-OLD-K1-01"
          and pre_k1["金额分"] == 100050
          and pre_k1["旧凭据号"] == "OLD-CRED-K1-100050")
    check("恢复瞬间 K2 未付费用为待确认且金额歧义",
          pre_k2 is not None and pre_k2["status"] == "待确认"
          and pre_k2["支付状态"] == "尚未支付"
          and pre_k2["金额状态"] == "ambiguous" and pre_k2["金额分"] is None)

    # ---- 1. 一键迁移 + 恢复 + 核销 -------------------------------------
    report = migration_service.run(writeoff=True)
    check("迁移编排 ok", report["ok"] is True)

    contracts = {c["contract_code"]: c for c in report["steps"]["contracts"]}
    k1 = contracts["K1"]
    k2 = contracts["K2"]
    check("K1 解析为 150050 分", k1["amount_fen"] == 150050 and k1["currency"] == "CNY", k1)
    check("K1 可生成正式应付", k1["can_formal_payable"] is True)
    check("K2 判定歧义且无分额", k2["parse_status"] == "ambiguous" and k2["amount_fen"] is None, k2["parse_status"])
    cand = {c["label"]: c["amount_fen"] for c in k2["candidates"]}
    check("K2 候选包含 150 与 150000", cand.get("小数解释") == 150 and cand.get("千分位解释") == 150000, cand)
    check("K2 不可生成正式应付", k2["can_formal_payable"] is False)

    k1_row = reconciliation_service.find_contract("K1")
    k2_row = reconciliation_service.find_contract("K2")
    check("K1 原金额文本原样保留", k1_row["合同金额"] == "1500.50 元", k1_row["合同金额"])
    check("K2 原金额文本原样保留", k2_row["合同金额"] == "1.500", k2_row["合同金额"])
    check("K1 签署凭证原样可查",
          len(k1_row.get("签署凭证") or []) == 1
          and k1_row["签署凭证"][0]["凭证号"] == "SIGN-K1-20260518-01")
    check("K2 签署记录原样可查",
          len(k2_row.get("签署凭证") or []) == 1
          and k2_row["签署凭证"][0]["凭证号"] == "SIGN-K2-20260602-01")
    check("K2 被标记异常待补证", k2_row["abnormal"] is True and "待补证" in k2_row["金额核验状态"])

    # ---- 2. 旧收件批恢复，原登记编号保留（run 已顺带核销 K1） -----------
    batch = report["steps"]["intake_batch"]
    check("收件批两条记录均在", batch["count"] == 2, batch["message"])
    k1_cost = reconciliation_service.find_cost_reg("COST-OLD-K1-01")
    k2_cost = reconciliation_service.find_cost_reg("COST-OLD-K2-01")
    check("K1 旧费用保留原登记编号/1000.50 分/旧凭据（核销状态见第 4 节）",
          k1_cost is not None and k1_cost["登记编号"] == "COST-OLD-K1-01"
          and k1_cost["金额分"] == 100050 and k1_cost["旧凭据号"] == "OLD-CRED-K1-100050")
    check("K2 未付费用保留原登记编号且仍歧义待补",
          k2_cost is not None and k2_cost["登记编号"] == "COST-OLD-K2-01"
          and k2_cost["支付状态"] == "尚未支付"
          and k2_cost["金额状态"] == "ambiguous" and k2_cost["金额分"] is None
          and k2_cost["status"] == "待确认")

    # ---- 3. P07 重复导入去重 -------------------------------------------
    bank = report["steps"]["bank_import"]
    check("原始两行 P07 只导入一笔", bank["imported_count"] == 1 and bank["duplicate_count"] == 1,
          {k: bank[k] for k in ("received", "imported_count", "duplicate_count")})
    p07 = reconciliation_service.find_bank_flow("P07")
    check("P07 唯一流水 50000 分 CNY",
          p07 is not None and p07["金额分"] == 50000 and p07["币种"] == "CNY"
          and p07["重复导入次数"] == 1 and len(p07["导入尝试"]) == 2)
    payments = reconciliation_service.contract_payments("K1")
    p07_ledger = [p for p in payments if p["payment_key"] == "flow:P07"]
    check("P07 付款台账只有一条", len(p07_ledger) == 1 and p07_ledger[0]["amount_fen"] == 50000)

    # 再直接重复导入两次 P07，仍不得新增。
    again = bank_flow_service.import_flows([
        {"flow_no": "P07", "amount": "500 元人民币", "contract_code": "K1"},
        {"flow_no": "P07", "amount": 500, "contract_code": "K1"},
    ])
    check("再次重复导入全部判重", again["imported_count"] == 0 and again["duplicate_count"] == 2)
    p07_after = reconciliation_service.find_bank_flow("P07")
    check("P07 仍只有一条流水且金额不变",
          p07_after["金额分"] == 50000 and p07_after["重复导入次数"] == 3)
    check("P07 台账仍只有一条",
          len([p for p in reconciliation_service.contract_payments("K1") if p["payment_key"] == "flow:P07"]) == 1)

    # ---- 4. K1 凭单核验 + 当场全额核销 ---------------------------------
    vno = "PAY-K1-CNY-150050"
    voucher = reconciliation_service.find_voucher(vno)
    check("K1 应付精度凭单建立 150050 分",
          voucher is not None and voucher["应付金额分"] == 150050 and voucher["币种"] == "CNY")
    verify = report["steps"]["verification"][vno]
    check("K1 凭单核验金额与币种通过", verify["ok"] is True,
          [c for c in verify["checks"] if not c["ok"]])
    k1_recon = report["reconciliation"]["K1"]
    check("K1 核销成功且全额结清",
          k1_recon["ok"] is True and k1_recon["status"] == "已核销"
          and k1_recon["applied_fen"] == 150050 and k1_recon["outstanding_fen"] == 0,
          k1_recon.get("message"))
    app_keys = {a["payment_key"] for a in k1_recon["applications"]}
    check("K1 核销覆盖旧明细与 P07 两笔合法付款",
          {"detail:COST-OLD-K1-01", "flow:P07"} <= app_keys, app_keys)
    final_check = k1_recon["final_payment_check"]
    check("K1 尾款 P07 当场可核销且 500 只扣一次",
          final_check["writable_now"] is True and final_check["amount_fen"] == 50000
          and final_check["deduped_once"] is True, final_check)
    k1_cost_after = reconciliation_service.find_cost_reg("COST-OLD-K1-01")
    check("K1 旧费用记录回写已核销且登记编号不变",
          k1_cost_after["status"] == "已确认" and k1_cost_after["核销状态"] == "已核销"
          and k1_cost_after["关联凭单"] == vno and k1_cost_after["登记编号"] == "COST-OLD-K1-01")
    p07_after_writeoff = reconciliation_service.find_bank_flow("P07")
    check("P07 流水回写已核销", p07_after_writeoff["status"] == "已核销" and p07_after_writeoff["关联凭单"] == vno)
    writeoffs = reconciliation_service.voucher_writeoffs(vno)
    check("核销记录恰好两条（旧明细+P07）", len(writeoffs) == 2,
          [(w["payment_key"], w["applied_fen"]) for w in writeoffs])

    # ---- 5. K2 阻断 + 禁止跨合同垫账 -----------------------------------
    k2_recon = report["reconciliation"]["K2"]
    check("K2 核销被阻断（歧义待补证）",
          k2_recon["ok"] is False and k2_recon["blocked"] is True
          and k2_recon["reason_code"] == "AMOUNT_AMBIGUOUS", k2_recon.get("reason_code"))
    check("K2 没有正式应付凭单", reconciliation_service.find_voucher_for_contract("K2") is None)

    # 显式尝试用一笔属于 K2 的付款键核销 K1 凭单 -> 跨合同拒绝
    # （使用独立守卫键，避免与 K2 真实的未付费用登记号混淆）。
    store.domain_put("payment", "guard:K2-CROSS-001", {
        "code": "GUARD-K2-CROSS-001", "payment_key": "guard:K2-CROSS-001",
        "source": "guard_fixture", "reg_no": None, "flow_no": None,
        "contract_code": "K2", "amount_fen": 150000, "currency": "CNY",
    })
    cross = reconciliation_service.writeoff_voucher(vno, ["guard:K2-CROSS-001"])
    check("跨合同垫账被拒绝", cross["ok"] is False and cross.get("reason_code") == "CROSS_CONTRACT_OFFSET",
          cross.get("message"))
    k1_voucher_after = reconciliation_service.find_voucher(vno)
    check("拒绝后 K1 核销额未被污染（仍 150050）", k1_voucher_after["已核销金额分"] == 150050)
    # 移除守卫夹具，避免它成为 K2 自己的合法付款候选。
    store.domain_delete("payment", "guard:K2-CROSS-001")

    # ---- 6. 幂等重跑 ----------------------------------------------------
    report2 = migration_service.run(writeoff=True)
    k1_recon2 = report2["reconciliation"]["K1"]
    check("重跑 K1 仍全额结清且无新增核销",
          k1_recon2["applied_fen"] == 150050 and k1_recon2["status"] == "已核销"
          and all(a.get("already_applied") for a in k1_recon2["applications"]),
          {a["payment_key"]: (a.get("already_applied"), a.get("newly_applied")) for a in k1_recon2["applications"]})
    check("重跑后核销记录仍为两条", len(reconciliation_service.voucher_writeoffs(vno)) == 2)
    p07_final = reconciliation_service.find_bank_flow("P07")
    check("重跑后 P07 仍唯一", p07_final is not None and p07_final["金额分"] == 50000)
    check("重跑后 K2 仍阻断", report2["reconciliation"]["K2"]["reason_code"] == "AMOUNT_AMBIGUOUS")

    # ---- 7. K2 经办人补证，原登记编号接着办 -----------------------------
    supp = migration_service.supplement_contract(
        "K2", "1500.00",
        evidence_no="SUPP-K2-AMT-001",
        note="经办人核对签署页与报价单，确认圆点为千分位，实为 1500.00 元",
        operator="周砚",
        expense_supplements=[{
            "reg_no": "COST-OLD-K2-01", "amount": "1500.00",
            "evidence_no": "SUPP-K2-COST-001", "note": "费用出处补证：花艺布置报价单",
        }],
    )
    check("K2 补证成功", supp["ok"] is True and supp["supplemented"]["amount_fen"] == 150000, supp.get("message"))
    k2_row2 = reconciliation_service.find_contract("K2")
    check("K2 原金额 1.500 仍原样保留", k2_row2["合同金额"] == "1.500"
          and k2_row2["金额分"] == 150000 and k2_row2["金额状态"] == "supplemented")
    k2_cost2 = reconciliation_service.find_cost_reg("COST-OLD-K2-01")
    check("K2 旧费用仍用原登记编号且已补证",
          k2_cost2["登记编号"] == "COST-OLD-K2-01" and k2_cost2["金额分"] == 150000
          and k2_cost2["金额状态"] == "supplemented" and k2_cost2["支付状态"] == "尚未支付")
    k2_vno = "PAY-K2-CNY-150000"
    k2_voucher = reconciliation_service.find_voucher(k2_vno)
    check("K2 补证后凭单建立并核验通过",
          k2_voucher is not None and k2_voucher["核验状态"] == "已核验"
          and supp["verification"]["ok"] is True,
          [c for c in (supp.get("verification") or {}).get("checks", []) if not c["ok"]])
    k2_recon_after = reconciliation_service.writeoff_contract("K2")
    check("K2 费用尚未支付 -> 不产生核销、余额仍挂账",
          k2_recon_after["ok"] is True and k2_recon_after["status"] == "未核销"
          and k2_recon_after["applied_fen"] == 0 and k2_recon_after["outstanding_fen"] == 150000,
          k2_recon_after.get("message"))

    # 补证后同一登记编号可走通用动作「提交确认」（服务层）。
    cost_svc = service_for("cost_control")
    cost_id = k2_cost2["id"]
    entry, msg = cost_svc.run_action(cost_id, "提交确认")
    check("补证后的 K2 旧费用能从原登记编号继续办理（提交确认）",
          entry is not None and entry["登记编号"] == "COST-OLD-K2-01" and entry["status"] == "待确认", msg)

    # 歧义金额补成仍歧义的值应被拒绝且不改写。
    bad = migration_service.supplement_contract("K2", "1.500")
    check("仍歧义的补证被拒绝", bad["ok"] is False and bad.get("reason_code") == "STILL_AMBIGUOUS")
    check("被拒后规范金额保持 150000", reconciliation_service.find_contract("K2")["金额分"] == 150000)

    # 补证之后再跑一遍完整迁移编排：补证结论不得被原始歧义文本覆盖。
    report3 = migration_service.run(writeoff=True)
    k2_rerun = reconciliation_service.find_contract("K2")
    k2_cost_rerun = reconciliation_service.find_cost_reg("COST-OLD-K2-01")
    check("补证后重跑迁移保留 K2 规范金额与补证状态",
          k2_rerun["金额分"] == 150000 and k2_rerun["金额状态"] == "supplemented"
          and k2_rerun["合同金额"] == "1.500")
    check("补证后重跑保留 K2 旧费用补证且登记编号不变",
          k2_cost_rerun["金额分"] == 150000 and k2_cost_rerun["金额状态"] == "supplemented"
          and k2_cost_rerun["登记编号"] == "COST-OLD-K2-01")
    check("补证后重跑 K1 仍全额结清、K2 仍无付款不核销",
          report3["reconciliation"]["K1"]["status"] == "已核销"
          and report3["reconciliation"]["K2"]["status"] == "未核销"
          and report3["reconciliation"]["K2"]["outstanding_fen"] == 150000)

    # ---- 8. 余额总览与归档 API 数据 ------------------------------------
    balances = reconciliation_service.balances()
    bk = {b["contract_code"]: b for b in balances["contracts"]}
    check("余额总览 K1 结清、K2 挂账",
          bk["K1"]["payable_fen"] == 150050 and bk["K1"]["applied_fen"] == 150050
          and bk["K1"]["outstanding_fen"] == 0
          and bk["K2"]["payable_fen"] == 150000 and bk["K2"]["outstanding_fen"] == 150000)
    check("银行流水总览仅 P07 一笔 canonical",
          len(balances["bank_flows"]) == 1 and balances["bank_flows"][0]["流水号"] == "P07"
          and balances["bank_flows"][0]["金额分"] == 50000)

    archive_list = store.archive_list()
    check("归档清单含两个快照", {a["id"] for a in archive_list} >= {LEGACY_SOURCE_ID, "legacy-pre-upgrade-baseline"},
          [a["id"] for a in archive_list])
    baseline = store.archive_get("legacy-pre-upgrade-baseline")
    check("基线快照留存了迁移前 modules 内容", baseline is not None and "modules" in baseline["payload"])

    # ---- 9. 通用资源接口仍可用（回归） ---------------------------------
    contract_svc = service_for("contract")
    items, total = contract_svc.list_entries(keyword="K1", size=50)
    check("合同关键字 K1 可检索到迁移记录", total >= 1 and any(r.get("合同编号") == "K1" for r in items), total)
    normal, normal_total = service_for("cost_control").list_entries(status="草稿", size=50)
    check("原有示例费用记录不受影响", normal_total >= 1 and any(r["登记编号"] == "COST-0001" for r in normal))
    health_modules = len(store.module_names())
    check("模块注册表含新增两个精度模块", health_modules == 20, health_modules)

    print("\n" + "=" * 72)
    print(f"核验项 {CHECKS} 条，失败 {len(FAILURES)} 条")
    if FAILURES:
        print("失败明细：")
        for f in FAILURES:
            print(" -", f)
        return 1
    print("全部场景不变量核验通过 ✅")
    print(f"临时数据库：{os.environ['WORKBENCH_DB']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
