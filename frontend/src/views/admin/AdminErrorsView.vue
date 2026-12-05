<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { getErrorDetail, getErrors } from '@/api/admin'
import type { ErrorDetail, ErrorFilter, ErrorItem, ErrorKind } from '@/api/adminTypes'
import { useApiError } from '@/utils/apiError'

const KIND_LABEL: Record<ErrorKind, string> = {
  server_error: '服务端异常',
  timeout: '超时',
  rate_limited: '限流',
  degraded: '降级',
  unhandled: '未捕获异常',
}

const items = ref<ErrorItem[]>([])
const total = ref(0)
const loading = ref(false)
const detail = ref<ErrorDetail | null>(null)
const drawer = ref(false)
const page = ref(1)
const pageSize = ref(20)
const filter = reactive({
  code: '',
  request_id: '',
  http_status: undefined as number | undefined,
  /** `[from, to]`，格式 YYYY-MM-DDTHH:mm:ss；后端按 ts 过滤 */
  range: null as [string, string] | null,
})

const fail = useApiError()

async function load(): Promise<void> {
  loading.value = true
  try {
    const payload: ErrorFilter = {
      limit: pageSize.value,
      offset: (page.value - 1) * pageSize.value,
    }
    if (filter.code) payload.code = filter.code
    if (filter.request_id) payload.request_id = filter.request_id
    if (filter.http_status) payload.http_status = filter.http_status
    if (filter.range?.length === 2) {
      payload.from = filter.range[0]
      payload.to = filter.range[1]
    }
    const result = await getErrors(payload)
    items.value = result.items
    total.value = result.total
  } catch (exc) {
    fail(exc, '加载错误流水失败')
  } finally {
    loading.value = false
  }
}

function search(): void {
  page.value = 1
  void load()
}

function onSizeChange(): void {
  page.value = 1
  void load()
}

async function open(row: ErrorItem): Promise<void> {
  drawer.value = true
  detail.value = null
  try {
    detail.value = await getErrorDetail(row.request_id)
  } catch (exc) {
    fail(exc, '加载错误详情失败')
  }
}

function reset(): void {
  filter.code = ''
  filter.request_id = ''
  filter.http_status = undefined
  filter.range = null
  page.value = 1
  void load()
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>错误流水（只收真异常：5xx / 429 / 504 / 未捕获异常）</template>
      <el-form inline>
        <el-form-item label="时间">
          <el-date-picker
            v-model="filter.range"
            type="datetimerange"
            value-format="YYYY-MM-DDTHH:mm:ss"
            range-separator="至"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            style="width: 360px"
          />
        </el-form-item>
        <el-form-item label="业务码"><el-input v-model="filter.code" style="width: 160px" clearable /></el-form-item>
        <el-form-item label="request_id"><el-input v-model="filter.request_id" style="width: 240px" clearable /></el-form-item>
        <el-form-item label="HTTP"><el-input v-model.number="filter.http_status" style="width: 100px" clearable /></el-form-item>
        <el-form-item>
          <el-button type="primary" @click="search">查询</el-button>
          <el-button @click="reset">重置</el-button>
        </el-form-item>
      </el-form>
      <p class="hint">共 {{ total }} 条；「无结果 / 依据不足」属正常业务态，不在本列表，只在指标里统计。</p>

      <el-table :data="items" size="small">
        <el-table-column prop="ts" label="时间" min-width="180" />
        <el-table-column prop="request_id" label="request_id" min-width="220" show-overflow-tooltip />
        <el-table-column label="类型" width="120">
          <template #default="{ row }">{{ KIND_LABEL[row.kind as ErrorKind] ?? row.kind }}</template>
        </el-table-column>
        <el-table-column prop="code" label="业务码" width="160" />
        <el-table-column prop="http_status" label="HTTP" width="80" />
        <el-table-column prop="elapsed_ms" label="耗时(ms)" width="100" />
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button text size="small" @click="open(row as ErrorItem)">详情</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        class="pager"
        :total="total"
        :page-sizes="[20, 50, 100]"
        layout="total, sizes, prev, pager, next"
        @current-change="() => load()"
        @size-change="onSizeChange"
      />
    </el-card>

    <el-drawer v-model="drawer" title="错误详情" size="42%">
      <template v-if="detail">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="request_id" :span="2">{{ detail.request_id }}</el-descriptions-item>
          <el-descriptions-item label="时间">{{ detail.ts }}</el-descriptions-item>
          <el-descriptions-item label="类型">{{ KIND_LABEL[detail.kind] }}</el-descriptions-item>
          <el-descriptions-item label="异常类型">{{ detail.error_type ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="业务码">{{ detail.code }}</el-descriptions-item>
          <el-descriptions-item label="HTTP">{{ detail.http_status }}</el-descriptions-item>
          <el-descriptions-item label="意图">{{ detail.query_type ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="可靠性">{{ detail.reliability ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="降级">{{ detail.degraded ? '是' : '否' }}</el-descriptions-item>
          <el-descriptions-item label="降级原因">{{ detail.degraded_reason ?? '-' }}</el-descriptions-item>
        </el-descriptions>
        <el-divider content-position="left">分段耗时</el-divider>
        <pre class="json">{{ JSON.stringify(detail.stages, null, 2) }}</pre>
        <el-divider content-position="left">来源分布</el-divider>
        <pre class="json">{{ JSON.stringify(detail.sources, null, 2) }}</pre>
        <p class="hint">按方案约定：不展示堆栈、异常文本、问题原文与连接串。</p>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.hint {
  margin: 8px 0 12px;
  font-size: 12px;
  color: #7b8b84;
}

.json {
  margin: 0;
  padding: 10px;
  background: #f6f8f7;
  border-radius: 6px;
  font-size: 12px;
}

.pager {
  margin-top: 12px;
  justify-content: flex-end;
}
</style>
