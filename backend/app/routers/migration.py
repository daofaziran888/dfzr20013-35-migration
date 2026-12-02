"""存量迁移与精度核销接口。

路径约定（均在 ``/api`` 下，且在通用资源路由之前注册，避免
``/api/{module}/{entry_id}`` 的整型校验抢先匹配）：

- ``POST /migration/archive``                上线留存原数据库内容
- ``GET  /migration/archive``                归档快照清单
- ``GET  /migration/archive/{snapshot_id}`` 原样查看归档旧数据
- ``GET  /migration/status``                 迁移状态与余额总览
- ``POST /migration/run``                   一键迁移 + 恢复批次 + 核销核对
- ``POST /cost_control/restore-batch``      从费用页恢复待确认旧收件批
- ``GET  /cost_control/intake-batch``       查看旧收件批
- ``POST /contract/{entry_id}/supplement``  按记录 id 补证歧义金额
- ``POST /contract/by-code/{code}/supplement`` 按合同编号 K1/K2 补证
- ``POST /bank_flow/import``                银行流水幂等导入（P07 重复只扣一次）
- ``POST /payable_voucher/verify``          应付精度凭单核验金额与币种
- ``POST /payable_voucher/{voucher_no}/writeoff`` 凭单核销合法余额
- ``POST /reconciliation/writeoff/{code}``  按合同核销（严格合同隔离）
- ``GET  /reconciliation/balances``         合同/凭单/流水余额核对
- ``GET  /reconciliation/events``           迁移核销审计事件
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.migration import migration_service
from app.services.reconciliation import reconciliation_service
from app.services.bank_flow import bank_flow_service
from app.store import store

router = APIRouter(prefix="/api", tags=["存量迁移与精度核销"])


class MigrationRunRequest(BaseModel):
    writeoff: bool = True


class ArchiveRequest(BaseModel):
    note: str | None = None


class SupplementRequest(BaseModel):
    amount: Any = Field(..., description="经办人确认后的金额，数字或文本均可")
    currency: str | None = None
    evidence_no: str | None = None
    note: str | None = None
    operator: str | None = None
    expense_supplements: list[dict[str, Any]] | None = None


class BankFlowItem(BaseModel):
    flow_no: str
    amount: Any
    currency: str | None = None
    currency_hint: str | None = None
    contract_code: str | None = None
    合同编号: str | None = None
    trade_date: str | None = None
    交易日期: str | None = None
    direction: str | None = None
    收付方向: str | None = None
    batch_id: str | None = None
    import_batch: str | None = None
    raw_id: str | None = None
    summary: str | None = None
    摘要: str | None = None
    counterparty: str | None = None
    对手方: str | None = None
    note: str | None = None
    备注说明: str | None = None


class BankImportRequest(BaseModel):
    batch_id: str | None = None
    flows: list[BankFlowItem]


class VoucherVerifyRequest(BaseModel):
    voucher_no: str | None = None
    contract_code: str | None = None


class WriteoffRequest(BaseModel):
    payment_codes: list[str] | None = None


# ---------------------------------------------------------------------------
# 归档与编排
# ---------------------------------------------------------------------------
@router.post("/migration/archive")
def archive_legacy(_: ArchiveRequest | None = None) -> dict[str, Any]:
    return migration_service.archive_legacy()


@router.get("/migration/archive")
def list_archive() -> dict[str, Any]:
    return {"ok": True, "snapshots": store.archive_list()}


@router.get("/migration/archive/{snapshot_id}")
def get_archive(snapshot_id: str) -> dict[str, Any]:
    snapshot = store.archive_get(snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail=f"归档快照 {snapshot_id} 不存在")
    return {"ok": True, **snapshot}


@router.get("/migration/status")
def migration_status() -> dict[str, Any]:
    return migration_service.status()


@router.post("/migration/run")
def run_migration(payload: MigrationRunRequest | None = None) -> dict[str, Any]:
    writeoff = payload.writeoff if payload is not None else True
    return migration_service.run(writeoff=writeoff)


# 语义别名，方便按不同入口命名调用。
@router.post("/migration/migrate")
def migrate_alias(payload: MigrationRunRequest | None = None) -> dict[str, Any]:
    return run_migration(payload)


# ---------------------------------------------------------------------------
# 费用页旧收件批恢复
# ---------------------------------------------------------------------------
@router.post("/cost_control/restore-batch")
def restore_intake_batch() -> dict[str, Any]:
    return migration_service.restore_intake_batch()


@router.get("/cost_control/intake-batch")
def intake_batch() -> dict[str, Any]:
    bundle = store.archive_get("legacy-source-bundle-v1")
    items = []
    if bundle:
        items = bundle["payload"].get("intake_items", [])
    live = [
        r for r in store.rows("cost_control")
        if r.get("收件批号") or r.get("legacy")
    ]
    return {"ok": True, "batch_id": "BATCH-OLD-2026-11", "source_items": items, "restored_rows": live}


# ---------------------------------------------------------------------------
# 合同金额补证
# ---------------------------------------------------------------------------
@router.post("/contract/{entry_id}/supplement")
def supplement_by_id(entry_id: int, payload: SupplementRequest) -> dict[str, Any]:
    contract = store.find("contract", entry_id)
    if contract is None:
        raise HTTPException(status_code=404, detail=f"服务合同 {entry_id} 不存在")
    code = contract.get("合同编号") or entry_id
    result = migration_service.supplement_contract(
        code,
        payload.amount,
        currency=payload.currency,
        evidence_no=payload.evidence_no,
        note=payload.note,
        operator=payload.operator,
        expense_supplements=payload.expense_supplements,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=422, detail=result.get("message", "补证失败"))
    return result


@router.post("/contract/by-code/{code}/supplement")
def supplement_by_code(code: str, payload: SupplementRequest) -> dict[str, Any]:
    if reconciliation_service.find_contract(code) is None:
        raise HTTPException(status_code=404, detail=f"合同 {code} 不存在")
    result = migration_service.supplement_contract(
        code,
        payload.amount,
        currency=payload.currency,
        evidence_no=payload.evidence_no,
        note=payload.note,
        operator=payload.operator,
        expense_supplements=payload.expense_supplements,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=422, detail=result.get("message", "补证失败"))
    return result


# ---------------------------------------------------------------------------
# 银行流水导入（幂等）
# ---------------------------------------------------------------------------
@router.post("/bank_flow/import")
def import_bank_flows(payload: BankImportRequest) -> dict[str, Any]:
    flows = [item.model_dump(exclude_none=True) for item in payload.flows]
    result = bank_flow_service.import_flows(flows, batch_id=payload.batch_id)
    # 存在金额无法解析的行时返回 422，便于调用方感知；重复导入本身是正常结果。
    if result["errors"] and not result["imported"] and not result["duplicates"]:
        raise HTTPException(status_code=422, detail={"message": "流水导入存在无法入账的行", "errors": result["errors"]})
    return result


# ---------------------------------------------------------------------------
# 应付精度凭单
# ---------------------------------------------------------------------------
@router.post("/payable_voucher/verify")
def verify_voucher(payload: VoucherVerifyRequest) -> dict[str, Any]:
    result = reconciliation_service.verify_voucher(
        payload.voucher_no, contract_code=payload.contract_code
    )
    if not result.get("ok") and result.get("checks") is None:
        raise HTTPException(status_code=404, detail=result.get("message", "凭单不存在"))
    return result


@router.post("/payable_voucher/{voucher_no}/writeoff")
def writeoff_voucher(voucher_no: str, payload: WriteoffRequest | None = None) -> dict[str, Any]:
    codes = payload.payment_codes if payload is not None else None
    result = reconciliation_service.writeoff_voucher(voucher_no, codes)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message", "凭单不存在或核销失败"))
    return result


# ---------------------------------------------------------------------------
# 按合同核销 / 余额核对 / 审计
# ---------------------------------------------------------------------------
@router.post("/reconciliation/writeoff/{contract_code}")
def writeoff_contract(contract_code: str, payload: WriteoffRequest | None = None) -> dict[str, Any]:
    codes = payload.payment_codes if payload is not None else None
    return reconciliation_service.writeoff_contract(contract_code, codes)


@router.get("/reconciliation/balances")
def balances() -> dict[str, Any]:
    return reconciliation_service.balances()


@router.get("/reconciliation/events")
def reconciliation_events(kind: str | None = None, code: str | None = None, limit: int = 200) -> dict[str, Any]:
    return {"ok": True, "events": store.list_events(kind=kind, code=code, limit=limit)}
