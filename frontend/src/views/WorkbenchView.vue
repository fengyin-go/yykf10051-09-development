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

    <div
      v-if="meta.key === 'roughness' || meta.key === 'grade'"
      class="coverage-panel"
      data-testid="coverage-panel"
    >
      <form class="filter-bar" @submit.prevent="loadCoverage">
        <label class="filter-item">
          <span>路段编号</span>
          <input v-model="coverageQuery['路段编号']" data-testid="coverage-segment" placeholder="如 K7" />
        </label>
        <label class="filter-item">
          <span>方向</span>
          <input v-model="coverageQuery['方向']" data-testid="coverage-direction" placeholder="如 东行" />
        </label>
        <button class="btn" data-testid="coverage-query" type="submit">核算有效覆盖</button>
      </form>
      <p v-if="coverageError" class="error-text">{{ coverageError }}</p>
      <template v-if="coverage">
        <p class="coverage-summary" data-testid="coverage-summary">
          {{ coverage['路段编号'] }} {{ coverage['方向'] }}：应测 {{ coverage['应测长度'] }} 米，
          有效连续覆盖 {{ coverage['有效覆盖长度'] }} 米，缺口 {{ coverage['缺口长度'] }} 米；
          {{ coverage['连续覆盖'] ? '连续覆盖达标' : '仍有缺段' }}
          <span v-if="coverage['补测回执编号']">
            （回执 {{ coverage['补测回执编号'] }} {{ coverage['回执状态'] }}）
          </span>
        </p>
        <p v-if="coverage['签字要求']" class="coverage-hint">{{ coverage['签字要求'] }}</p>
        <table class="data-table coverage-table">
          <thead><tr><th>缺口起点</th><th>缺口终点</th><th>缺口长度（米）</th><th>补测入口</th></tr></thead>
          <tbody>
            <tr v-for="gap in coverage['缺口区间']" :key="String(gap['起点']) + String(gap['终点'])">
              <td>{{ gap['起点'] }}</td>
              <td>{{ gap['终点'] }}</td>
              <td>{{ gap['长度'] }}</td>
              <td>按本次办理续派补测</td>
            </tr>
            <tr v-if="!coverage['缺口区间'].length">
              <td colspan="4" class="empty-state">应测路段已连续覆盖</td>
            </tr>
          </tbody>
        </table>
      </template>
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

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  fetchCoverage,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { CoverageReport, EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const coverageQuery = ref<Record<string, string>>({ 路段编号: '', 方向: '东行' })
const coverage = ref<CoverageReport | null>(null)
const coverageError = ref('')

async function loadCoverage() {
  coverageError.value = ''
  try {
    coverage.value = await fetchCoverage(
      meta.key === 'grade' ? 'grade' : 'roughness',
      coverageQuery.value['路段编号'],
      coverageQuery.value['方向'],
    )
  } catch (error) {
    coverage.value = null
    coverageError.value = error instanceof Error ? error.message : '覆盖核算失败'
  }
}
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

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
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
