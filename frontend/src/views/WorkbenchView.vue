<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div v-if="activeChips.length" class="chip-bar" data-testid="active-filters">
      <span class="chip-bar-label">来源核对：</span>
      <button
        v-for="chip in activeChips"
        :key="chip.key"
        class="filter-chip"
        type="button"
        :data-testid="`chip-${chip.key}`"
        @click="removeChip(chip.key)"
      >
        {{ chip.label }}：{{ chip.value }} ✕
      </button>
    </div>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column" :class="sourceColumnClass(column)">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-if="meta.key === 'human_review'"
              class="link receipt-link"
              type="button"
              :data-testid="`receipt-open-${row.id}`"
              @click="openReceipt(row)"
            >
              回流回执
            </button>
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              :disabled="isBusy(row.id, action)"
              @click="runAction(action, row)"
            >
              {{ isBusy(row.id, action) ? '处理中…' : action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="showReceipt" class="modal-backdrop" data-testid="backflow-receipt-modal" @click.self="closeReceipt">
      <div class="modal receipt-modal" role="dialog" aria-modal="true" aria-label="复核回流回执">
        <div class="receipt-head">
          <h3>复核回流回执<span v-if="receipt"> {{ receipt.回执编号 }}</span></h3>
          <button class="link receipt-close" type="button" data-testid="receipt-close" @click="closeReceipt">关闭 ✕</button>
        </div>

        <p v-if="receiptLoading" class="muted-text" data-testid="receipt-loading">正在读取回流回执…</p>
        <p v-else-if="receiptError" class="error-text" data-testid="receipt-error">{{ receiptError }}</p>

        <template v-else-if="receipt">
          <div class="receipt-status-row">
            <span
              class="receipt-badge"
              :class="receiptStatusClass(receipt.回流状态)"
              data-testid="receipt-status"
            >{{ receipt.回流状态 }}</span>
            <span class="muted-text">{{ receipt.状态说明 }}</span>
          </div>

          <dl class="receipt-grid" data-testid="receipt-verdict">
            <dt>复核编号</dt><dd>{{ receipt.复核编号 }}（#{{ receipt.复核ID }}）</dd>
            <dt>原预测分类</dt><dd>{{ receipt.原预测分类 || '—' }}</dd>
            <dt>人工判定</dt><dd class="verdict-now">{{ receipt.人工判定 || '—' }}</dd>
            <dt>修正原因</dt><dd>{{ receipt.修正原因 || '—' }}</dd>
            <dt>复核人</dt><dd>{{ receipt.复核人 || receipt.负责人 || '—' }}</dd>
          </dl>

          <section class="receipt-sample" data-testid="receipt-sample-panel">
            <h4>关联标注样本</h4>
            <template v-if="receipt.样本">
              <dl class="receipt-grid">
                <dt>样本编号</dt><dd data-testid="receipt-sample-no">{{ receipt.样本编号 }}</dd>
                <dt>标注类别</dt><dd>{{ receipt.样本.标注类别 ?? '—' }}</dd>
                <dt>样本状态</dt><dd data-testid="receipt-sample-status">{{ receipt.样本状态 }}</dd>
                <dt>原始文本</dt><dd>{{ receipt.样本.原始文本 ?? '—' }}</dd>
                <dt>来源模块</dt><dd>{{ receipt.样本.来源模块 || 'human_review' }}</dd>
                <dt>来源复核</dt><dd>{{ receipt.样本.来源复核编号 || receipt.复核编号 }}</dd>
                <dt>回流回执</dt><dd>{{ receipt.样本.回流回执编号 || receipt.回执编号 }}</dd>
              </dl>
            </template>
            <p v-else class="error-text" data-testid="receipt-sample-missing">
              标注工具中尚未保存这条改判样本，可执行「重试恢复回流」凭回执幂等补写。
            </p>
            <p v-if="receipt.错误" class="error-text" data-testid="receipt-error-detail">回流错误：{{ receipt.错误 }}</p>
          </section>

          <div class="receipt-actions">
            <button
              class="btn primary"
              type="button"
              data-testid="receipt-open-label"
              @click="openLabelList"
            >在标注工具核对来源（{{ receipt.来源查询 }}）</button>
            <button
              v-if="receipt.可恢复"
              class="btn"
              type="button"
              data-testid="receipt-recover"
              :disabled="receiptBusy"
              @click="recoverReceipt"
            >{{ receiptBusy ? '恢复中…' : '重试恢复回流' }}</button>
            <button
              v-if="receipt.可确认样本"
              class="btn"
              type="button"
              data-testid="receipt-confirm-sample"
              :disabled="receiptBusy"
              @click="confirmReceiptSample"
            >{{ receiptBusy ? '提交中…' : '确认样本并生效' }}</button>
          </div>
        </template>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="noticeMessage" class="notice-text" data-testid="notice">{{ noticeMessage }}</span>
      <span v-else-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  createEntry,
  downloadEntries,
  getBackflowReceipt,
  listEntries,
  moduleMeta,
  recoverBackflow,
  runAction as applyAction,
} from '@/api/backend-service'
import type { BackflowReceipt, EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const route = useRoute()
const router = useRouter()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const noticeMessage = ref('')
const filters = ref<Record<string, string>>({})
const sourceFilter = ref('')
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
// 行内动作进行中的标记，防止回包中断后重复点击造成重复写入
const busyKeys = ref<Set<string>>(new Set())

// 复核回流回执弹层
const showReceipt = ref(false)
const receipt = ref<BackflowReceipt | null>(null)
const receiptLoading = ref(false)
const receiptBusy = ref(false)
const receiptError = ref('')
const receiptReviewId = ref<number | null>(null)

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

const activeChips = computed(() => {
  const chips: { key: string; label: string; value: string }[] = []
  for (const [key, value] of Object.entries(filters.value)) {
    if (value && meta.fields.includes(key)) chips.push({ key: `field:${key}`, label: key, value })
  }
  if (sourceFilter.value) chips.push({ key: 'source', label: '来源关联', value: sourceFilter.value })
  return chips
})

function queryString(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

/** 从路由 query 恢复跨页核对条件，例如 /label_tool?source=H31 或 ?回流回执编号=H31。 */
function applyRouteQuery() {
  const nextFilters: Record<string, string> = {}
  for (const field of meta.fields) {
    const value = queryString(route.query[field])
    if (value.trim()) nextFilters[field] = value.trim()
  }
  filters.value = nextFilters
  sourceFilter.value = queryString(route.query.source).trim()
}

function syncRouteQuery() {
  const query: Record<string, string> = {}
  for (const [field, value] of Object.entries(filters.value)) {
    if (value.trim() && meta.fields.includes(field)) query[field] = value.trim()
  }
  if (sourceFilter.value) query.source = sourceFilter.value
  void router.replace({ path: route.path, query })
}

function resetFilters() {
  filters.value = {}
  sourceFilter.value = ''
  void router.replace({ path: route.path, query: {} })
  void reload()
}

function removeChip(key: string) {
  if (key === 'source') {
    sourceFilter.value = ''
  } else if (key.startsWith('field:')) {
    delete filters.value[key.slice(6)]
  }
  syncRouteQuery()
  void reload()
}

function sourceColumnClass(column: string): string {
  return ['来源模块', '来源复核编号', '回流回执编号'].includes(column) ? 'source-cell' : ''
}

function isBusy(id: number, action: string): boolean {
  return busyKeys.value.has(`${id}:${action}`)
}

function setBusy(id: number, action: string, busy: boolean) {
  const key = `${id}:${action}`
  const next = new Set(busyKeys.value)
  if (busy) next.add(key)
  else next.delete(key)
  busyKeys.value = next
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

/** 同一条记录的同一动作使用稳定业务幂等键；后端再按复核身份去重，重复点击只给同一份结果。 */
function idempotencyKeyFor(row: EntryRow, action: string): string {
  return `wb-${meta.key}-${Number(row.id)}-${action}`
}

async function runAction(action: string, row: EntryRow) {
  if (isBusy(Number(row.id), action)) return
  setBusy(Number(row.id), action, true)
  errorMessage.value = ''
  noticeMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action, idempotencyKeyFor(row, action))
    if (!result.ok) throw new Error(result.message)
    noticeMessage.value = result.message
    await reload()
    // 复核提交后若回执弹层正打开（例如从弹层触发的动作不会走到这里），同步刷新
    if (showReceipt.value && receiptReviewId.value === Number(row.id)) {
      await loadReceipt(Number(row.id))
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  } finally {
    setBusy(Number(row.id), action, false)
  }
}

// ------------------------------------------------------------- 复核回流回执

async function openReceipt(row: EntryRow) {
  receiptReviewId.value = Number(row.id)
  receipt.value = null
  receiptError.value = ''
  showReceipt.value = true
  await loadReceipt(Number(row.id))
}

async function loadReceipt(reviewId: number) {
  receiptLoading.value = true
  receiptError.value = ''
  try {
    receipt.value = await getBackflowReceipt(reviewId)
  } catch (error) {
    receiptError.value = error instanceof Error ? error.message : '回流回执读取失败'
  } finally {
    receiptLoading.value = false
  }
}

function closeReceipt() {
  showReceipt.value = false
  receipt.value = null
  receiptError.value = ''
  receiptReviewId.value = null
}

async function recoverReceipt() {
  if (receiptReviewId.value == null || receiptBusy.value) return
  receiptBusy.value = true
  receiptError.value = ''
  try {
    const result = await recoverBackflow(receiptReviewId.value)
    if (!result.ok || !result.entry) throw new Error(result.message)
    receipt.value = result.entry as BackflowReceipt
    noticeMessage.value = result.message
    await reload()
  } catch (error) {
    receiptError.value = error instanceof Error ? error.message : '回流恢复失败'
  } finally {
    receiptBusy.value = false
  }
}

async function confirmReceiptSample() {
  const sample = receipt.value?.样本
  if (!sample || receiptBusy.value) return
  receiptBusy.value = true
  receiptError.value = ''
  try {
    const result = await applyAction('label_tool', Number(sample.id), '提交标注', `wb-label_tool-${Number(sample.id)}-提交标注`)
    if (!result.ok) throw new Error(result.message)
    noticeMessage.value = result.message
    if (receiptReviewId.value != null) await loadReceipt(receiptReviewId.value)
    await reload()
  } catch (error) {
    receiptError.value = error instanceof Error ? error.message : '样本确认失败'
  } finally {
    receiptBusy.value = false
  }
}

function openLabelList() {
  const term = receipt.value?.来源查询 || receipt.value?.回执编号 || ''
  closeReceipt()
  if (!term) {
    void router.push({ path: '/label_tool' })
    return
  }
  // 带 source 跨来历检索跳转标注工具列表，核对与回执编号（如 H31）关联的实际来源
  void router.push({ path: '/label_tool', query: { source: term } })
}

function receiptStatusClass(state: string): string {
  if (state === '样本已生效') return 'badge-effective'
  if (state === '回流失败') return 'badge-failed'
  if (state === '样本处理中' || state === '回流处理中') return 'badge-pending'
  return 'badge-plain'
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value, sourceFilter.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

watch(
  () => route.query,
  () => {
    applyRouteQuery()
    void reload()
  },
)

onMounted(() => {
  applyRouteQuery()
  void reload()
})
</script>

<style scoped>
.chip-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: -4px 0 12px;
}
.chip-bar-label {
  font-size: 12px;
  color: var(--muted);
}
.filter-chip {
  border: 1px solid #b9cdc2;
  background: #e6ede7;
  color: #163e32;
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 12px;
  cursor: pointer;
}
.filter-chip:hover {
  background: #dce9cc;
}
.source-cell {
  color: #175849;
  white-space: nowrap;
}
.notice-text {
  color: #175849;
}
.receipt-link {
  font-weight: 600;
}
.receipt-modal {
  width: min(640px, 100%);
}
.receipt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}
.receipt-head h3 {
  margin: 0;
  font-size: 18px;
}
.receipt-close {
  font-size: 13px;
}
.muted-text {
  color: var(--muted);
  font-size: 13px;
  margin: 6px 0;
}
.receipt-status-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.receipt-badge {
  display: inline-block;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  white-space: nowrap;
}
.badge-effective {
  background: #dce9cc;
  color: #163e32;
}
.badge-pending {
  background: #fdf0d5;
  color: #8a5a00;
}
.badge-failed {
  background: #fde2e0;
  color: #b42318;
}
.badge-plain {
  background: #e6ede7;
  color: #344e40;
}
.receipt-grid {
  display: grid;
  grid-template-columns: 96px 1fr;
  gap: 6px 12px;
  margin: 0 0 12px;
}
.receipt-grid dt {
  font-size: 12px;
  color: var(--muted);
}
.receipt-grid dd {
  margin: 0;
  font-size: 13px;
  word-break: break-all;
}
.verdict-now {
  font-weight: 700;
  color: #175849;
}
.receipt-sample {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  background: #fafbfc;
  margin-bottom: 14px;
}
.receipt-sample h4 {
  margin: 0 0 8px;
  font-size: 14px;
}
.receipt-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: flex-end;
}
</style>
