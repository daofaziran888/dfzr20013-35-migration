<template>
  <section class="migration-console" data-testid="migration-console">
    <header class="mc-head">
      <div>
        <h3>存量合同整数分迁移 · 应付精度凭单核销</h3>
        <p class="mc-desc">
          旧合同金额允许数字或文本，迁移后一律以<strong>整数分</strong>记账并核验币种；
          上线先留存原数据库内容，旧凭据记录可凭原登记编号接续核销。
          K1「1500.50 元」凭证齐备可当场结清；K2「1.500」分隔符歧义，补证前不生成正式应付；
          P07（500 元人民币）重复导入按流水号去重，只扣一次；核销严格限定本合同，不跨合同垫账。
        </p>
      </div>
      <span class="protocol-badge">integer-fen/v1</span>
    </header>

    <div v-if="message" class="mc-message" :class="message.type" role="status" data-testid="mc-message">
      {{ message.text }}
    </div>

    <div class="mc-actions">
      <button class="btn" data-testid="migration-archive" type="button" :disabled="!!busy" @click="doArchive">
        {{ busy === 'archive' ? '归档中…' : '① 留存原库归档' }}
      </button>
      <button class="btn primary" data-testid="migration-run" type="button" :disabled="!!busy" @click="doRun">
        {{ busy === 'run' ? '迁移核对中…' : '② 一键迁移并核对 K1/K2/P07' }}
      </button>
      <button class="btn" data-testid="migration-restore" type="button" :disabled="!!busy" @click="doRestore">
        {{ busy === 'restore' ? '恢复中…' : '③ 从费用页恢复旧收件批' }}
      </button>
      <button class="btn" data-testid="migration-dup-p07" type="button" :disabled="!!busy" @click="doDupP07">
        {{ busy === 'dup' ? '导入中…' : '④ 重复导入 P07 两次' }}
      </button>
      <button class="btn ghost" data-testid="migration-refresh" type="button" :disabled="!!busy" @click="refreshAll">
        ⑤ 刷新余额与审计
      </button>
    </div>

    <!-- 场景核对结论 -->
    <div v-if="report?.verdict" class="verdict-grid" data-testid="verdict-grid">
      <article class="verdict-card" :class="report.verdict.K1_final_writeoff?.settled ? 'ok' : 'warn'" data-testid="verdict-k1">
        <span class="verdict-title">K1 尾款核销</span>
        <strong class="verdict-state">
          {{ report.verdict.K1_final_writeoff?.settled ? '当场核销 · 全额结清' : '尚未结清' }}
        </strong>
        <p>{{ report.verdict.K1_final_writeoff?.message }}</p>
        <dl class="verdict-nums">
          <div><dt>应付</dt><dd>{{ yuan(report.verdict.K1_final_writeoff?.payable_fen) }}</dd></div>
          <div><dt>已核销</dt><dd>{{ yuan(report.verdict.K1_final_writeoff?.applied_fen) }}</dd></div>
          <div><dt>P07 尾款</dt><dd>{{ yuan(report.verdict.K1_final_writeoff?.final_payment?.amount_fen) }}</dd></div>
        </dl>
      </article>

      <article class="verdict-card warn" data-testid="verdict-k2">
        <span class="verdict-title">K2 出处待补</span>
        <strong class="verdict-state">{{ report.verdict.K2_source_pending?.blocked ? '歧义阻断 · 待经办人补证' : '已解除阻断' }}</strong>
        <p>{{ report.verdict.K2_source_pending?.message }}</p>
        <ul v-if="report.verdict.K2_source_pending?.candidates?.length" class="candidate-list">
          <li v-for="c in report.verdict.K2_source_pending.candidates" :key="c.label">
            原文「1.500」{{ c.label }}：{{ c.meaning }} → <code>{{ yuan(c.amount_fen) }}</code>
          </li>
        </ul>
      </article>

      <article class="verdict-card" :class="report.verdict.P07_single_deduction?.deducted_once ? 'ok' : 'err'" data-testid="verdict-p07">
        <span class="verdict-title">P07 重复导入</span>
        <strong class="verdict-state">
          {{ report.verdict.P07_single_deduction?.deducted_once ? '500 元只扣一次' : '去重异常' }}
        </strong>
        <p>
          原始导入行 {{ report.verdict.P07_single_deduction?.received_raw_rows }} 行；
          首次入账 {{ report.verdict.P07_single_deduction?.imported }} 笔，
          判重 {{ report.verdict.P07_single_deduction?.duplicates }} 笔。
        </p>
        <dl class="verdict-nums">
          <div><dt>实际金额</dt><dd>{{ yuan(report.verdict.P07_single_deduction?.actual_amount_fen) }}</dd></div>
          <div><dt>Canonical 流水</dt><dd>{{ report.verdict.P07_single_deduction?.canonical_flow?.流水号 ?? '—' }}</dd></div>
        </dl>
      </article>
    </div>

    <!-- 余额核对 -->
    <div class="mc-block">
      <h4>合同应付精度余额（按合同隔离，币种一致才累计）</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>合同编号</th><th>原金额（原样）</th><th>解析状态</th><th>币种</th>
              <th>应付（分）</th><th>应付</th><th>凭单号</th><th>凭单核验</th>
              <th>已核销</th><th>待核销</th><th>阻断原因</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in balances?.contracts ?? []" :key="c.contract_code" :data-testid="`balance-${c.contract_code}`">
              <td><strong>{{ c.contract_code }}</strong></td>
              <td>{{ c.raw_amount ?? '—' }}</td>
              <td>
                <span class="tag" :class="`tag-${c.amount_status}`">{{ statusLabel(c.amount_status) }}</span>
              </td>
              <td>{{ c.currency ?? '—' }}</td>
              <td class="mono">{{ c.payable_fen ?? '—' }}</td>
              <td>{{ c.payable_yuan ?? (c.payable_fen === null ? '不得入正式应付' : '—') }}</td>
              <td class="mono small">{{ c.voucher_no ?? '—' }}</td>
              <td>{{ c.voucher_verify_status ?? '—' }}</td>
              <td>{{ yuan(c.applied_fen) }}</td>
              <td>{{ c.outstanding_fen === null ? '—' : yuan(c.outstanding_fen) }}</td>
              <td :class="{ 'error-text': c.blocked }">{{ c.block_reason ?? '—' }}</td>
            </tr>
            <tr v-if="!(balances?.contracts?.length)">
              <td colspan="11" class="empty-state">尚未迁移，点击「② 一键迁移并核对」生成 K1/K2 台账</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="mc-block">
      <h4>银行流水去重台账</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>流水号</th><th>合同</th><th>金额（分）</th><th>金额</th><th>币种</th><th>重复导入次数</th><th>原始尝试</th><th>状态</th><th>核销状态</th></tr>
          </thead>
          <tbody>
            <tr v-for="f in balances?.bank_flows ?? []" :key="f.流水号">
              <td><strong>{{ f.流水号 }}</strong></td>
              <td>{{ f.合同编号 ?? '—' }}</td>
              <td class="mono">{{ f.金额分 }}</td>
              <td>{{ yuan(f.金额分, f.币种) }}</td>
              <td>{{ f.币种 }}</td>
              <td>{{ f.重复导入次数 }}</td>
              <td>{{ f.导入尝试数 }}</td>
              <td>{{ f.状态 }}</td>
              <td>{{ f.核销状态 ?? '—' }}</td>
            </tr>
            <tr v-if="!(balances?.bank_flows?.length)">
              <td colspan="9" class="empty-state">暂无流水，迁移或导入后显示</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- K2 补证 -->
    <div class="mc-block supplement-block" data-testid="supplement-block">
      <h4>歧义金额补证（留给合同经办人；原金额文本永不改写）</h4>
      <form class="supplement-form" @submit.prevent="submitSupplement">
        <label>合同编号
          <input v-model="supp.code" data-testid="supp-code" placeholder="K2" />
        </label>
        <label>补证确认金额（元）
          <input v-model="supp.amount" data-testid="supp-amount" placeholder="例如 1500.00" />
        </label>
        <label>币种
          <input v-model="supp.currency" data-testid="supp-currency" placeholder="CNY" />
        </label>
        <label>补证凭证号
          <input v-model="supp.evidenceNo" data-testid="supp-evidence" placeholder="SUPP-K2-AMT-01" />
        </label>
        <label>经办人
          <input v-model="supp.operator" data-testid="supp-operator" />
        </label>
        <label class="checkbox-line">
          <input type="checkbox" v-model="supp.includeExpense" data-testid="supp-include-expense" />
          同时按原登记编号补证旧费用 COST-OLD-K2-01（不换号）
        </label>
        <label class="wide">补证说明
          <input v-model="supp.note" data-testid="supp-note" placeholder="例如：核对签署页与报价单，确认圆点为千分位，实为 1500.00 元" />
        </label>
        <button class="btn primary" data-testid="k2-supplement-submit" type="submit" :disabled="!!busy">
          {{ busy === 'supp' ? '补证提交中…' : '提交补证并重建凭单核验' }}
        </button>
      </form>
      <p v-if="suppResult" class="mc-message ok" data-testid="supp-result">
        {{ suppResult.message }}
      </p>
    </div>

    <!-- 归档与审计 -->
    <div class="mc-block mc-two-col">
      <div>
        <h4>上线留存的原数据库内容（只读）</h4>
        <ul class="snapshot-list">
          <li v-for="s in snapshots" :key="s.id">
            <div>
              <code>{{ s.id }}</code>
              <span class="snap-reason">{{ s.reason }}</span>
              <span class="snap-time">{{ s.created_at }}</span>
            </div>
            <button class="link" type="button" :data-testid="`archive-view-${s.id}`" @click="viewSnapshot(s.id)">查看原文</button>
          </li>
          <li v-if="!snapshots.length" class="empty-state">尚未归档</li>
        </ul>
        <pre v-if="archiveDetail" class="json-view" data-testid="archive-json">{{ JSON.stringify(archiveDetail.payload, null, 2) }}</pre>
      </div>
      <div>
        <h4>迁移 / 核销审计事件（最近 {{ events.length }} 条）</h4>
        <ul class="event-list">
          <li v-for="(e, i) in events" :key="i" :class="{ 'event-fail': !e.ok }">
            <span class="event-time">{{ e.created_at?.replace('T', ' ').replace('Z', '') }}</span>
            <span class="event-action">{{ e.action }}</span>
            <span class="event-code">{{ e.code }}</span>
            <span class="event-msg">{{ e.message }}</span>
          </li>
          <li v-if="!events.length" class="empty-state">暂无事件</li>
        </ul>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { migrationApi, type Json } from '@/api/migration'

const busy = ref<string | null>(null)
const message = ref<{ type: 'ok' | 'err'; text: string } | null>(null)
const report = ref<Json | null>(null)
const balances = ref<Json | null>(null)
const events = ref<Json[]>([])
const snapshots = ref<Json[]>([])
const archiveDetail = ref<Json | null>(null)
const suppResult = ref<Json | null>(null)

const supp = reactive({
  code: 'K2',
  amount: '1500.00',
  currency: 'CNY',
  evidenceNo: 'SUPP-K2-AMT-01',
  operator: '周砚',
  note: '经办人核对签署页大小写与花艺报价单，确认「1.500」中的圆点是千分位，K2 实为 1500.00 元',
  includeExpense: true,
})

function yuan(fen: unknown, currency = 'CNY'): string {
  if (typeof fen !== 'number' || !Number.isFinite(fen)) return '—'
  const sign = fen < 0 ? '-' : ''
  const abs = Math.abs(Math.trunc(fen))
  const text = `${sign}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, '0')}`
  return currency === 'CNY' ? `${text} 元` : `${currency} ${text}`
}

function statusLabel(status: string): string {
  return { clear: '金额明确', ambiguous: '歧义待补证', supplemented: '已补证', invalid: '无法识别', unrepresentable: '超分精度' }[status] ?? status
}

function flash(type: 'ok' | 'err', text: string) {
  message.value = { type, text }
}

async function withBusy(key: string, fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = key
  message.value = null
  try {
    await fn()
  } catch (error) {
    flash('err', error instanceof Error ? error.message : '操作失败')
  } finally {
    busy.value = null
  }
}

async function refreshBalances() {
  balances.value = await migrationApi.balances()
}

async function refreshEvents() {
  const data = await migrationApi.events(60)
  events.value = data.events ?? []
}

async function refreshSnapshots() {
  const data = await migrationApi.archiveList()
  snapshots.value = data.snapshots ?? []
}

async function refreshAll() {
  await Promise.all([refreshBalances(), refreshEvents(), refreshSnapshots()])
}

function doArchive() {
  void withBusy('archive', async () => {
    const data = await migrationApi.archive()
    await refreshSnapshots()
    flash('ok', `原数据库内容已留存：${data.archive?.length ?? ''} 个快照（含旧库导出包与迁移前库快照）`)
  })
}

function doRun() {
  void withBusy('run', async () => {
    report.value = await migrationApi.run(true)
    await refreshAll()
    flash('ok', report.value?.message ?? '迁移核对完成')
  })
}

function doRestore() {
  void withBusy('restore', async () => {
    const data = await migrationApi.restoreBatch()
    await refreshAll()
    flash('ok', data.message ?? '旧收件批已恢复')
  })
}

function doDupP07() {
  void withBusy('dup', async () => {
    const data = await migrationApi.importBankFlows([
      { flow_no: 'P07', amount: '500 元人民币', contract_code: 'K1', summary: 'K1 婚礼尾款 P07（重复导入演示 1）' },
      { flow_no: 'P07', amount: 500, currency: 'CNY', 合同编号: 'K1', summary: 'K1 婚礼尾款 P07（重复导入演示 2）' },
    ])
    await refreshBalances()
    await refreshEvents()
    flash('ok', `P07 导入完成：新入账 ${data.imported_count} 笔，判重 ${data.duplicate_count} 笔，500 元未重复扣款`)
  })
}

function viewSnapshot(id: string) {
  void withBusy(`archive-${id}`, async () => {
    archiveDetail.value = await migrationApi.archiveSnapshot(id)
  })
}

function submitSupplement() {
  void withBusy('supp', async () => {
    const payload: Json = {
      amount: supp.amount,
      currency: supp.currency || 'CNY',
      evidence_no: supp.evidenceNo || undefined,
      operator: supp.operator || undefined,
      note: supp.note || undefined,
    }
    if (supp.includeExpense && supp.code === 'K2') {
      payload.expense_supplements = [{
        reg_no: 'COST-OLD-K2-01',
        amount: supp.amount,
        currency: supp.currency || 'CNY',
        evidence_no: supp.evidenceNo || 'SUPP-K2-COST-01',
        note: '费用出处补证：花艺布置报价单',
      }]
    }
    const result = await migrationApi.supplementByCode(supp.code.trim() || 'K2', payload)
    suppResult.value = result
    report.value = null
    await refreshAll()
    flash('ok', result.message ?? '补证完成')
  })
}

onMounted(() => {
  void refreshAll().catch((error) => flash('err', error instanceof Error ? error.message : '状态加载失败'))
})
</script>

<style scoped>
.migration-console {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 18px;
  margin: 14px 0 22px;
}
.mc-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.mc-head h3 { margin: 0 0 6px; font-size: 17px; }
.mc-desc { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.7; max-width: 900px; }
.protocol-badge {
  flex: none; font-family: 'IBM Plex Mono', monospace; font-size: 12px;
  background: #e6ede7; color: #173c32; border: 1px solid var(--border);
  border-radius: 999px; padding: 5px 12px;
}
.mc-actions { display: flex; flex-wrap: wrap; gap: 10px; margin: 14px 0; }
.mc-message { border-radius: 8px; padding: 10px 12px; font-size: 13px; margin: 10px 0; line-height: 1.6; }
.mc-message.ok { background: #eaf6ec; border: 1px solid #bfe3c6; color: #166534; }
.mc-message.err { background: #fdeceb; border: 1px solid #f3c2bd; color: #b42318; }
.verdict-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 12px; margin: 12px 0 18px; }
.verdict-card { border: 1px solid var(--border); border-radius: 10px; padding: 14px; background: #fbfdfb; display: flex; flex-direction: column; gap: 6px; }
.verdict-card.ok { border-left: 4px solid #22c55e; }
.verdict-card.warn { border-left: 4px solid #d97706; }
.verdict-card.err { border-left: 4px solid #ef4444; }
.verdict-title { font-size: 12px; color: var(--muted); }
.verdict-state { font-size: 16px; }
.verdict-card p { margin: 0; font-size: 12.5px; line-height: 1.65; color: #374151; }
.verdict-nums { display: flex; gap: 14px; margin: 6px 0 0; flex-wrap: wrap; }
.verdict-nums div { display: flex; flex-direction: column; }
.verdict-nums dt { font-size: 11px; color: var(--muted); }
.verdict-nums dd { margin: 0; font-weight: 700; font-size: 14px; font-family: 'IBM Plex Mono', monospace; }
.candidate-list { margin: 4px 0 0; padding-left: 16px; font-size: 12px; color: #92400e; line-height: 1.7; }
.mc-block { margin-top: 18px; }
.mc-block h4 { margin: 0 0 10px; font-size: 14px; }
.mono { font-family: 'IBM Plex Mono', monospace; }
.small { font-size: 12px; }
.tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; white-space: nowrap; }
.tag-clear { background: #eaf6ec; color: #166534; }
.tag-ambiguous { background: #fef3c7; color: #92400e; }
.tag-supplemented { background: #e0e7ff; color: #3730a3; }
.tag-invalid, .tag-unrepresentable { background: #fdeceb; color: #b42318; }
.supplement-block { background: #f8faf7; border: 1px dashed var(--border); border-radius: 10px; padding: 14px; }
.supplement-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px 14px; align-items: end; }
.supplement-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.supplement-form input { font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; }
.supplement-form .wide { grid-column: 1 / -1; }
.checkbox-line { flex-direction: row !important; align-items: center; gap: 8px !important; color: #374151 !important; font-size: 13px !important; }
.checkbox-line input { width: auto; }
.supplement-form .btn { grid-column: 1 / -1; justify-self: start; }
.mc-two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; }
.snapshot-list, .event-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.snapshot-list li { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; justify-content: space-between; gap: 8px; align-items: center; font-size: 12.5px; }
.snap-reason { display: block; color: #374151; }
.snap-time { color: var(--muted); font-size: 11px; }
.json-view { background: #1e293b; color: #e2e8f0; border-radius: 8px; padding: 12px; font-size: 11.5px; max-height: 320px; overflow: auto; margin-top: 10px; }
.event-list li { border-bottom: 1px solid #eef2ee; padding: 6px 0; font-size: 12px; line-height: 1.5; display: grid; grid-template-columns: 132px 110px 150px 1fr; gap: 8px; align-items: baseline; }
.event-time { color: var(--muted); font-family: 'IBM Plex Mono', monospace; }
.event-action { font-weight: 700; color: #173c32; }
.event-code { font-family: 'IBM Plex Mono', monospace; color: #334155; word-break: break-all; }
.event-msg { color: #475569; }
.event-list li.event-fail .event-action, .event-list li.event-fail .event-msg { color: #b42318; }
@media (max-width: 900px) {
  .mc-two-col { grid-template-columns: 1fr; }
  .event-list li { grid-template-columns: 1fr; gap: 2px; }
}
</style>
