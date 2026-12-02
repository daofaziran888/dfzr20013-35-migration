/** 存量迁移 / 整数分协议 / 精度核销接口封装。 */
import { request } from './client'

export type Json = Record<string, any>

async function send<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  const data = text ? (JSON.parse(text) as T) : ({} as T)
  if (!response.ok) {
    const detail = (data as Json)?.detail
    const message =
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object'
          ? (detail as Json).message ?? '接口请求失败'
          : `接口返回 ${response.status}`
    throw new Error(String(message))
  }
  return data
}

function post<T>(path: string, body?: unknown): Promise<T> {
  return send<T>(path, {
    method: 'POST',
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}

function get<T>(path: string): Promise<T> {
  return send<T>(path, { method: 'GET' })
}

export const migrationApi = {
  status: () => get<Json>('/api/migration/status'),
  archive: () => post<Json>('/api/migration/archive', {}),
  archiveList: () => get<Json>('/api/migration/archive'),
  archiveSnapshot: (id: string) => get<Json>(`/api/migration/archive/${encodeURIComponent(id)}`),
  run: (writeoff = true) => post<Json>('/api/migration/run', { writeoff }),
  restoreBatch: () => post<Json>('/api/cost_control/restore-batch'),
  intakeBatch: () => get<Json>('/api/cost_control/intake-batch'),
  supplementByCode: (code: string, payload: Json) =>
    post<Json>(`/api/contract/by-code/${encodeURIComponent(code)}/supplement`, payload),
  supplementById: (id: number, payload: Json) =>
    post<Json>(`/api/contract/${id}/supplement`, payload),
  importBankFlows: (flows: Json[], batchId?: string) =>
    post<Json>('/api/bank_flow/import', { batch_id: batchId ?? null, flows }),
  verifyVoucher: (payload: Json) => post<Json>('/api/payable_voucher/verify', payload),
  writeoffVoucher: (voucherNo: string, paymentCodes?: string[]) =>
    post<Json>(`/api/payable_voucher/${encodeURIComponent(voucherNo)}/writeoff`, {
      payment_codes: paymentCodes ?? null,
    }),
  writeoffContract: (code: string, paymentCodes?: string[]) =>
    post<Json>(`/api/reconciliation/writeoff/${encodeURIComponent(code)}`, {
      payment_codes: paymentCodes ?? null,
    }),
  balances: () => get<Json>('/api/reconciliation/balances'),
  events: (limit = 50) => get<Json>(`/api/reconciliation/events?limit=${limit}`),
}
