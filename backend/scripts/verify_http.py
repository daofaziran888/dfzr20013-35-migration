#!/usr/bin/env python3
"""对运行中的后端做 HTTP 端到端核验（标准库 urllib，无需 httpx/pytest）。

用法：.venv/bin/python scripts/verify_http.py [base_url]
默认 http://127.0.0.1:8000
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import urllib.parse

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
FAILURES: list[str] = []
CHECKS = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if condition else 'FAIL'}] {name}" + (f" :: {detail}" if detail not in ("", None) else ""))
    if not condition:
        FAILURES.append(f"{name} :: {detail}")


def call(method: str, path: str, body: dict | None = None, *, expect_error: bool = False):
    # 对查询串里的中文做百分号编码（axios/URLSearchParams 在浏览器里本就会编码）。
    parsed = urllib.parse.urlsplit(path)
    encoded_path = urllib.parse.quote(parsed.path, safe="/")
    if parsed.query:
        encoded_path += "?" + urllib.parse.quote(parsed.query, safe="=&%")
    url = BASE + encoded_path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"detail": raw}
        if not expect_error:
            print(f"   ! HTTP {exc.code} on {path}: {raw[:200]}")
        return exc.code, payload


def wait_health(retries: int = 40) -> bool:
    for _ in range(retries):
        try:
            status, payload = call("GET", "/api/health")
            if status == 200 and payload.get("ok"):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    if not wait_health():
        print("后端未就绪：", BASE)
        return 2
    print("健康检查通过：", BASE)

    # 启动时旧库导出包已归档（main 导入即留存）。
    status, arc = call("GET", "/api/migration/archive/legacy-source-bundle-v1")
    check("GET 归档旧库导出包 200", status == 200 and arc.get("id") == "legacy-source-bundle-v1")
    k1_raw = next(c for c in arc["payload"]["contracts"] if c["legacy_code"] == "K1")
    check("归档中 K1 原金额与签署凭证原样",
          k1_raw["合同金额"] == "1500.50 元" and k1_raw["签署凭证"][0]["凭证号"] == "SIGN-K1-20260518-01")

    # 一键迁移核对（全新库）。
    status, run = call("POST", "/api/migration/run", {})
    check("POST /migration/run 200 且 ok", status == 200 and run.get("ok") is True, status)
    verdict = run.get("verdict", {})
    k1v = verdict.get("K1_final_writeoff", {})
    check("HTTP 场景：K1 尾款当场核销（150050/150050 结清）",
          k1v.get("writable_now") is True and k1v.get("settled") is True
          and k1v.get("payable_fen") == 150050 and k1v.get("applied_fen") == 150050,
          k1v.get("message"))
    k2v = verdict.get("K2_source_pending", {})
    check("HTTP 场景：K2 出处待补、阻断原因 AMOUNT_AMBIGUOUS",
          k2v.get("blocked") is True and k2v.get("reason_code") == "AMOUNT_AMBIGUOUS",
          k2v.get("message"))
    p07v = verdict.get("P07_single_deduction", {})
    check("HTTP 场景：P07 两行原始导入只扣一次（imported=1 dup=1, 50000 分）",
          p07v.get("imported") == 1 and p07v.get("duplicates") == 1
          and p07v.get("actual_amount_fen") == 50000 and p07v.get("deducted_once") is True,
          p07v)

    # 余额总览。
    status, bal = call("GET", "/api/reconciliation/balances")
    bmap = {c["contract_code"]: c for c in bal.get("contracts", [])}
    check("余额：K1 全额结清、K2 歧义挂起",
          bmap["K1"]["outstanding_fen"] == 0 and bmap["K1"]["applied_fen"] == 150050
          and bmap["K2"]["blocked"] is True and bmap["K2"]["payable_fen"] is None,
          {k: bmap.get(k) for k in ("K1", "K2")})
    check("余额：银行流水仅 P07 一笔 canonical",
          len(bal["bank_flows"]) == 1 and bal["bank_flows"][0]["流水号"] == "P07"
          and bal["bank_flows"][0]["金额分"] == 50000)

    # 通用列表接口能看到新模块与迁移记录。
    _, contracts = call("GET", "/api/contract?size=200")
    codes = {r.get("合同编号") for r in contracts["items"]}
    check("GET /api/contract 含 K1/K2 且保留原金额字段",
          {"K1", "K2"} <= codes
          and any(r.get("合同编号") == "K1" and r.get("合同金额") == "1500.50 元" for r in contracts["items"]),
          contracts.get("total"))
    _, banks = call("GET", "/api/bank_flow?size=200")
    check("GET /api/bank_flow 仅 P07", banks["total"] == 1 and banks["items"][0]["流水号"] == "P07")
    _, vouchers = call("GET", "/api/payable_voucher?size=200")
    check("GET /api/payable_voucher 有 K1 凭单且已核销",
          vouchers["total"] == 1 and vouchers["items"][0]["凭单号"] == "PAY-K1-CNY-150050"
          and vouchers["items"][0]["核销状态"] == "已核销")

    # 直接再调导入接口重复导入 P07 两次（HTTP 幂等）。
    status, imp = call("POST", "/api/bank_flow/import", {
        "flows": [
            {"flow_no": "P07", "amount": "500 元人民币", "contract_code": "K1"},
            {"flow_no": "P07", "amount": 500, "currency": "CNY", "合同编号": "K1"},
        ]
    })
    check("HTTP 重复导入 P07 全部判重",
          status == 200 and imp["imported_count"] == 0 and imp["duplicate_count"] == 2, imp)
    _, bal2 = call("GET", "/api/reconciliation/balances")
    p07 = bal2["bank_flows"][0]
    check("重复 HTTP 导入后 P07 金额仍 50000、流水仍一笔",
          p07["金额分"] == 50000 and len(bal2["bank_flows"]) == 1
          and p07["重复导入次数"] == 3, p07)

    # 通用动作入口：K1 旧费用行「核销支出」幂等成功。
    _, cost_list = call("GET", "/api/cost_control?keyword=COST-OLD-K1-01&size=200")
    k1_cost_id = next(r["id"] for r in cost_list["items"] if r.get("登记编号") == "COST-OLD-K1-01")
    status, act = call("POST", f"/api/cost_control/{k1_cost_id}/actions", {"action": "核销支出"})
    check("通用动作核销 K1 旧费用 -> ok 且仍结清",
          status == 200 and act.get("ok") is True and act["entry"]["核销状态"] == "已核销",
          act.get("message"))

    # K2 补证（HTTP 专用端点，含关联费用补证）。
    status, supp = call("POST", "/api/contract/by-code/K2/supplement", {
        "amount": "1500.00",
        "evidence_no": "HTTP-SUPP-K2-01",
        "operator": "周砚",
        "note": "HTTP 核验：确认圆点为千分位，K2 实为 1500.00 元",
        "expense_supplements": [{
            "reg_no": "COST-OLD-K2-01", "amount": "1500.00",
            "evidence_no": "HTTP-SUPP-K2-COST-01", "note": "花艺报价单佐证",
        }],
    })
    check("HTTP K2 补证成功（150000 分，原文保留）",
          status == 200 and supp.get("ok") is True and supp["supplemented"]["amount_fen"] == 150000
          and supp["raw_amount_preserved"] == "1.500", supp)
    check("K2 补证凭单核验通过",
          supp.get("verification", {}).get("ok") is True,
          [c for c in supp.get("verification", {}).get("checks", []) if not c.get("ok")])

    # K2 费用尚未支付 -> 核销不产生扣款，余额挂账。
    status, k2wo = call("POST", "/api/reconciliation/writeoff/K2", {})
    check("HTTP K2 核销：无付款可核销、outstanding=150000",
          status == 200 and k2wo.get("ok") is True and k2wo.get("status") == "未核销"
          and k2wo.get("applied_fen") == 0 and k2wo.get("outstanding_fen") == 150000,
          k2wo.get("message"))

    # 补证后的 K2 旧费用仍从原登记编号走通用「提交确认」。
    _, cost_k2 = call("GET", "/api/cost_control?keyword=COST-OLD-K2-01&size=200")
    k2_cost_id = next(r["id"] for r in cost_k2["items"] if r.get("登记编号") == "COST-OLD-K2-01")
    status, act2 = call("POST", f"/api/cost_control/{k2_cost_id}/actions", {"action": "提交确认"})
    check("K2 旧费用原登记编号继续办理（提交确认）",
          status == 200 and act2.get("ok") is True
          and act2["entry"]["登记编号"] == "COST-OLD-K2-01" and act2["entry"]["status"] == "待确认",
          act2.get("message"))

    # 歧义补证被拒（HTTP 422）。
    status, bad = call("POST", "/api/contract/by-code/K2/supplement", {"amount": "1.500"}, expect_error=True)
    check("仍歧义的补证返回 422", status == 422, status)

    # 审计事件可查。
    status, ev = call("GET", "/api/reconciliation/events?limit=50")
    actions = {e["action"] for e in ev.get("events", [])}
    check("审计事件覆盖迁移/导入/核验/核销/补证",
          {"执行存量迁移核对", "导入银行流水", "核验应付凭单", "核销合法余额", "合同金额补证"} <= actions,
          sorted(actions))

    # 原有模块回归：18 个通用模块仍可列表，示例数据完好。
    status, overview = call("GET", "/api/overview")
    names = {m["name"] for m in overview["modules"]}
    check("概览含原 18 模块与新 2 精度模块",
          {"contract", "cost_control", "proposal", "bank_flow", "payable_voucher"} <= names
          and len(names) == 20, len(names))
    _, seed_contract = call("GET", "/api/contract/CONT-0001" if False else "/api/contract?status=已确认&size=200")
    check("原有合同示例记录仍在", any(r.get("登记编号") == "CONT-0003" for r in seed_contract["items"]))

    print("\n" + "=" * 72)
    print(f"HTTP 核验项 {CHECKS} 条，失败 {len(FAILURES)} 条")
    if FAILURES:
        for f in FAILURES:
            print(" -", f)
        return 1
    print("HTTP 端到端场景全部通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
