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
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-if="meta.ledger"
              class="link"
              type="button"
              :data-testid="`ledger-${row.id}`"
              @click="openLedger(row)"
            >
              处置台账
            </button>
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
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
        <label v-for="field in createFields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="createFields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <div v-if="actionPrompt" class="modal-backdrop" data-testid="action-context-modal">
      <form class="modal" @submit.prevent="submitActionContext">
        <h3>{{ actionPrompt.action }} · {{ actionPrompt.row.id }}</h3>
        <label class="create-field">
          <span>{{ actionPrompt.label }}</span>
          <input
            v-model="actionContextValue"
            :data-testid="`context-${actionPrompt.field}`"
            :placeholder="`请输入${actionPrompt.label}`"
            required
          />
        </label>
        <p class="page-desc">仅当前办理轮次「已受理」的处置回执可作为本轮确认依据，旧回执会被拒绝。</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="actionPrompt = null">取消</button>
          <button class="btn primary" data-testid="submit-action-context" type="submit">确认执行</button>
        </div>
      </form>
    </div>

    <div v-if="ledgerState" class="modal-backdrop" data-testid="ledger-modal">
      <div class="modal ledger-modal">
        <h3>偏差处置台账 · #{{ ledgerState.deviation.id }}</h3>
        <p class="page-desc">
          状态：{{ ledgerState.deviation.status }} ｜ 当前办理轮次：第{{ ledgerState.deviation.办理轮次 }}轮
        </p>
        <h4>各轮次处置回执（旧回执按原编号保留）</h4>
        <div class="table-scroll"><table class="data-table">
          <thead>
            <tr><th>回执编号</th><th>办理轮次</th><th>状态</th><th>经办人</th><th>受理时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="receipt in ledgerState.receipts" :key="receipt.id">
              <td>{{ receipt.回执编号 }}</td>
              <td>第{{ receipt.办理轮次 }}轮</td>
              <td>{{ receipt.status }}</td>
              <td>{{ receipt.经办人 ?? '—' }}</td>
              <td>{{ receipt.受理时间 || '—' }}</td>
            </tr>
          </tbody>
        </table></div>
        <h4>关联观测</h4>
        <div class="table-scroll"><table class="data-table">
          <thead>
            <tr><th>观测</th><th>办理轮次</th><th>状态</th><th>关联回执</th></tr>
          </thead>
          <tbody>
            <tr v-for="observation in ledgerState.observations" :key="observation.id">
              <td>#{{ observation.id }} {{ observation.观测指标 ?? '' }}</td>
              <td>第{{ observation.办理轮次 }}轮</td>
              <td>{{ observation.status }}</td>
              <td>{{ observation.关联回执 || '—' }}</td>
            </tr>
          </tbody>
        </table></div>
        <h4>台账动作（只追加）</h4>
        <div class="table-scroll"><table class="data-table">
          <thead>
            <tr><th>序号</th><th>轮次</th><th>动作</th><th>状态</th><th>说明</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in ledgerState.ledger" :key="item.seq">
              <td>{{ item.seq }}</td>
              <td>第{{ item.round }}轮</td>
              <td>{{ item.action }}</td>
              <td>{{ item.status }}</td>
              <td>{{ item.detail }}</td>
            </tr>
          </tbody>
        </table></div>
        <div class="page-actions">
          <button class="btn primary" type="button" @click="ledgerState = null">关闭</button>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { fetchJson } from '@/api/client'
import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { ActionContextField, EntryRow } from '@/data/types'

type LedgerPayload = {
  deviation: { id: number; status: string; 办理轮次: number }
  receipts: EntryRow[]
  observations: EntryRow[]
  ledger: Array<{ seq: number; round: number; action: string; status: string; detail: string }>
}

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.filterFields ?? meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
// 系统维护字段（轮次、回执编号等）只在列表与台账中展示，不进入登记表单。
const createFields = computed(() =>
  meta.fields.filter((field) => !(meta.readonlyFields ?? []).includes(field)),
)
const actionPrompt = ref<(ActionContextField & { row: EntryRow }) | null>(null)
const actionContextValue = ref('')
const ledgerState = ref<LedgerPayload | null>(null)
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  {
    label: meta.metrics[1],
    value: rows.value.filter((row) => row.status === (meta.pendingStatus ?? meta.statuses[1])).length,
  },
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

function resetFilters() {
  filters.value = {}
  void reload()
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
  createValues.value = Object.fromEntries(createFields.value.map((field) => [field, '']))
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

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  const contextField = meta.actionContext?.find((item) => item.action === action)
  if (contextField) {
    actionContextValue.value = String(row[contextField.field] ?? '')
    actionPrompt.value = { ...contextField, row }
    return
  }
  await dispatchAction(action, row, {})
}

async function submitActionContext() {
  if (!actionPrompt.value) return
  const { action, row, field } = actionPrompt.value
  actionPrompt.value = null
  await dispatchAction(action, row, { [field]: actionContextValue.value.trim() })
}

async function dispatchAction(action: string, row: EntryRow, context: Record<string, string>) {
  try {
    const result = await applyAction(meta.key, Number(row.id), action, context)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function openLedger(row: EntryRow) {
  errorMessage.value = ''
  try {
    ledgerState.value = await fetchJson<LedgerPayload>(`/api/deviation/${row.id}/ledger`)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '偏差处置台账读取失败'
  }
}

let requestNumber = 0
async function reload() {
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
