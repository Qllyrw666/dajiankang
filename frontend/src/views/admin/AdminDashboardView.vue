<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { getHealthHistory, getMetricsSummary, getOverview } from '@/api/admin'
import { FALLBACK_RELIABILITY, FALLBACK_SOURCES } from '@/api/labels'
import type {
  HealthCurrent,
  MetricsHour,
  MetricsRange,
  MetricsSummary,
  OverviewResponse,
} from '@/api/adminTypes'
import { useApiError } from '@/utils/apiError'

const RANGES: Array<{ value: MetricsRange; label: string }> = [
  { value: '24h', label: '近 24h' },
  { value: '7d', label: '近 7 天' },
  { value: '30d', label: '近 30 天' },
]

const overview = ref<OverviewResponse | null>(null)
const metrics = ref<MetricsSummary | null>(null)
const samples = ref<HealthCurrent[]>([])
const range = ref<MetricsRange>('24h')
const loading = ref(false)
const metricsLoading = ref(false)
const error = ref('')

const deps = computed(() => Object.entries(overview.value?.dependencies ?? {}))
const fail = useApiError()

function rate(value: number): string {
  return `${(value * 100).toFixed(1)}%`
}

/** 把每小时的分桶值（reliability / sources）累加成范围合计，按数量倒序 */
function totals(hours: MetricsHour[] | undefined, pick: (hour: MetricsHour) => Record<string, number>) {
  const acc: Record<string, number> = {}
  for (const hour of hours ?? []) {
    for (const [key, value] of Object.entries(pick(hour))) {
      acc[key] = (acc[key] ?? 0) + value
    }
  }
  return Object.entries(acc)
    .map(([key, value]) => ({ key, value }))
    .sort((left, right) => right.value - left.value)
}

const reliabilityTotals = computed(() => totals(metrics.value?.hours, (hour) => hour.reliability))
const sourceTotals = computed(() => totals(metrics.value?.hours, (hour) => hour.sources))

function reliabilityLabel(key: string): string {
  return FALLBACK_RELIABILITY[key] ?? key
}

function sourceLabel(key: string): string {
  return FALLBACK_SOURCES[key] ?? key
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [ov, mt, history] = await Promise.all([
      getOverview(),
      getMetricsSummary(range.value),
      getHealthHistory('24h'),
    ])
    overview.value = ov
    metrics.value = mt
    samples.value = history.samples.slice(-12).reverse()
  } catch (exc) {
    // 401/403 由统一收口跳转；其余错误同时保留页内提示
    fail(exc, '加载总览失败')
    error.value = exc instanceof Error ? exc.message : '加载失败'
  } finally {
    loading.value = false
  }
}

/** 切换时间窗只重拉指标，不动健康采样 */
async function changeRange(): Promise<void> {
  metricsLoading.value = true
  try {
    metrics.value = await getMetricsSummary(range.value)
  } catch (exc) {
    fail(exc, '加载指标失败')
  } finally {
    metricsLoading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-alert v-if="error" type="error" :title="error" :closable="false" show-icon />

    <div class="cards">
      <el-card shadow="never">
        <div class="card-label">服务状态</div>
        <div class="card-value">
          <el-tag :type="overview?.health === 'ok' ? 'success' : overview?.health === 'degraded' ? 'warning' : 'danger'">
            {{ overview?.health ?? '-' }}
          </el-tag>
        </div>
      </el-card>
      <el-card shadow="never">
        <div class="card-label">近 24h 问答量</div>
        <div class="card-value">{{ overview?.ask_count_24h ?? 0 }}</div>
      </el-card>
      <el-card shadow="never">
        <div class="card-label">近 24h 错误 / 降级</div>
        <div class="card-value">
          {{ overview?.error_count_24h ?? 0 }} / {{ overview?.degraded_count_24h ?? 0 }}
        </div>
      </el-card>
      <el-card shadow="never">
        <div class="card-label">P95 延迟</div>
        <div class="card-value">
          {{ overview?.p95_ms_24h ? `${Math.round(overview.p95_ms_24h)} ms` : '-' }}
        </div>
      </el-card>
      <el-card shadow="never">
        <div class="card-label">活跃任务</div>
        <div class="card-value">{{ overview?.active_tasks ?? 0 }}</div>
      </el-card>
    </div>

    <el-card shadow="never" class="block">
      <template #header>依赖状态</template>
      <el-space wrap>
        <el-tag
          v-for="[name, ok] in deps"
          :key="name"
          :type="ok ? 'success' : 'info'"
          effect="plain"
        >
          {{ name }}：{{ ok ? '可用' : '不可用' }}
        </el-tag>
      </el-space>
      <p class="hint">cache 不可用属正常（本机无 Redis 时降级直查）。</p>
    </el-card>

    <el-card v-if="metrics" v-loading="metricsLoading" shadow="never" class="block">
      <template #header>
        <div class="head">
          <span>指标（{{ metrics.range }}）</span>
          <el-radio-group v-model="range" size="small" @change="changeRange">
            <el-radio-button v-for="item in RANGES" :key="item.value" :value="item.value">
              {{ item.label }}
            </el-radio-button>
          </el-radio-group>
        </div>
      </template>
      <el-descriptions :column="5" border>
        <el-descriptions-item label="问答量">{{ metrics.ask_count }}</el-descriptions-item>
        <el-descriptions-item label="错误率">{{ rate(metrics.error_rate) }}</el-descriptions-item>
        <el-descriptions-item label="降级率">{{ rate(metrics.degraded_rate) }}</el-descriptions-item>
        <el-descriptions-item label="缓存命中率">{{ rate(metrics.cache_hit_rate) }}</el-descriptions-item>
        <el-descriptions-item label="P50 / P95">
          {{ metrics.p50_ms ? `${Math.round(metrics.p50_ms)}ms` : '-' }} /
          {{ metrics.p95_ms ? `${Math.round(metrics.p95_ms)}ms` : '-' }}
        </el-descriptions-item>
      </el-descriptions>

      <div class="dists">
        <div class="dist">
          <div class="dist-title">可靠性分布</div>
          <el-space wrap>
            <el-tag v-for="item in reliabilityTotals" :key="item.key" effect="plain" size="small">
              {{ reliabilityLabel(item.key) }}：{{ item.value }}
            </el-tag>
            <span v-if="!reliabilityTotals.length" class="hint-inline">暂无数据</span>
          </el-space>
        </div>
        <div class="dist">
          <div class="dist-title">来源分布</div>
          <el-space wrap>
            <el-tag v-for="item in sourceTotals" :key="item.key" effect="plain" size="small" type="info">
              {{ sourceLabel(item.key) }}：{{ item.value }}
            </el-tag>
            <span v-if="!sourceTotals.length" class="hint-inline">暂无数据</span>
          </el-space>
        </div>
      </div>

      <el-table :data="metrics.hours" size="small" class="table">
        <el-table-column prop="hour" label="小时" min-width="180" />
        <el-table-column prop="ask_count" label="问答量" width="90" />
        <el-table-column prop="ok_count" label="成功" width="80" />
        <el-table-column prop="error_count" label="错误" width="80" />
        <el-table-column prop="degraded_count" label="降级" width="80" />
        <el-table-column prop="cache_hit_count" label="缓存命中" width="100" />
        <el-table-column prop="p50_ms" label="P50(ms)" width="100" />
        <el-table-column prop="p95_ms" label="P95(ms)" width="100" />
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>最近健康采样（最多 12 条）</template>
      <el-empty v-if="!samples.length" description="暂无采样（采样间隔 60s）" />
      <el-table v-else :data="samples" size="small">
        <el-table-column prop="ts" label="时间" min-width="190" />
        <el-table-column prop="status" label="状态" width="110" />
        <el-table-column label="kg / documents / cache" min-width="180">
          <template #default="{ row }">
            {{ row.kg ? '✓' : '✗' }} / {{ row.documents ? '✓' : '✗' }} / {{ row.cache ? '✓' : '✗' }}
          </template>
        </el-table-column>
        <el-table-column prop="latency_ms" label="耗时(ms)" width="110" />
      </el-table>
    </el-card>
  </div>
</template>

<style scoped>
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 12px;
}

.card-label {
  font-size: 12px;
  color: #6b7c74;
}

.card-value {
  margin-top: 6px;
  font-size: 20px;
  font-weight: 600;
}

.block {
  margin-top: 16px;
}

.table {
  margin-top: 12px;
}

.hint {
  margin: 10px 0 0;
  font-size: 12px;
  color: #7b8b84;
}

.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.dists {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
  gap: 12px;
  margin-top: 12px;
}

.dist {
  padding: 10px 12px;
  background: #f8faf9;
  border: 1px solid #e8efeb;
  border-radius: 6px;
}

.dist-title {
  margin-bottom: 8px;
  font-size: 12px;
  color: #5a6b64;
}

.hint-inline {
  font-size: 12px;
  color: #9aa8a2;
}
</style>
