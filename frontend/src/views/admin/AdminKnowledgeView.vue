<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { checkGraphCatalog, getCapabilities, getGraphCatalog, getGraphPreview, getGraphSample } from '@/api/admin'
import { ApiError } from '@/api/client'
import type { CapabilityIntent, GraphPreview, GraphSample, GraphSchema } from '@/api/adminTypes'
import { useAuthStore } from '@/stores/auth'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()
const schema = ref<GraphSchema | null>(null)
const preview = ref<GraphPreview | null>(null)
const sample = ref<GraphSample | null>(null)
const intents = ref<CapabilityIntent[]>([])
const intentFallback = ref(false)
const queryType = ref('')
const subject = ref('')
const intent = ref('')
const loading = ref(false)
const checking = ref(false)
const fail = useApiError()

/**
 * 预览/抽样的 `query_type` 必须取后端的**意图目录**（`/admin/capabilities.intents`），
 * 关系名不是意图，用它去调 preview 只会拿到空结果并被误读成「数据缺口」。
 * 取不到意图目录时退回关系名，并在页面上明确标注降级。
 */
const intentOptions = computed<CapabilityIntent[]>(() => {
  if (intents.value.length) return intents.value
  return (schema.value?.relations ?? []).map((item) => ({ value: item.name, label: item.label }))
})

async function load(): Promise<void> {
  loading.value = true
  try {
    // 关系目录走 /graph/catalog（与 /graph/schema 同源），对齐 ADMIN_ROUTES
    schema.value = await getGraphCatalog()
  } catch (exc) {
    fail(exc, '加载关系目录失败')
  }

  try {
    intents.value = (await getCapabilities()).intents
    intentFallback.value = false
  } catch (exc) {
    intents.value = []
    intentFallback.value = true
    // 只有会话失效才需要打断页面；缺 capabilities:read 时静默降级为关系名
    if (exc instanceof ApiError && exc.httpStatus === 401) fail(exc, '加载意图目录失败')
  } finally {
    if (!queryType.value && intentOptions.value.length) {
      queryType.value = intentOptions.value[0].value
    }
    loading.value = false
  }
}

async function runPreview(): Promise<void> {
  if (!queryType.value) {
    ElMessage.warning('请选择意图')
    return
  }
  try {
    preview.value = await getGraphPreview(queryType.value, subject.value)
  } catch (exc) {
    fail(exc, '预览失败')
  }
}

async function runSample(): Promise<void> {
  try {
    sample.value = await getGraphSample(intent.value || queryType.value)
  } catch (exc) {
    fail(exc, '抽样失败')
  }
}

async function runCheck(): Promise<void> {
  checking.value = true
  try {
    const ref_ = await checkGraphCatalog()
    ElMessage.success(`自检任务已创建：${ref_.task_id}（去任务中心查看结果）`)
  } catch (exc) {
    fail(exc, '自检任务创建失败')
  } finally {
    checking.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="知识维护为只读"
      description="本页只做 schema / 关系目录 / 模板预览 / 漂移自检；后台不提供任何图谱写入操作（只读要求）。知识扩充请走「医学资料 → 入库」。"
    />

    <el-card shadow="never" class="block">
      <template #header>
        <div class="head">
          <span>关系目录（/graph/catalog，与 schema 同源）</span>
          <el-button
            size="small"
            :loading="checking"
            :disabled="!auth.has('graph:check')"
            @click="runCheck"
          >
            漂移自检（只读任务）
          </el-button>
        </div>
      </template>
      <el-space wrap>
        <el-tag v-for="label in schema?.node_labels ?? []" :key="label" effect="plain">{{ label }}</el-tag>
      </el-space>
      <el-table :data="schema?.relations ?? []" size="small" class="table">
        <el-table-column prop="name" label="关系" width="160" />
        <el-table-column prop="label" label="含义" width="160" />
        <el-table-column label="可用" width="90">
          <template #default="{ row }">
            <el-tag :type="row.available ? 'success' : 'warning'" size="small">
              {{ row.available ? '有数据' : '缺口' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="gap_note" label="说明" min-width="260" />
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>模板预览 / 实体抽样</template>
      <el-form inline>
        <el-form-item label="意图">
          <el-select v-model="queryType" style="width: 260px" placeholder="选择意图">
            <el-option
              v-for="item in intentOptions"
              :key="item.value"
              :label="`${item.label}（${item.value}）`"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="主体">
          <el-input v-model="subject" placeholder="如：高血压" style="width: 180px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="runPreview">预览</el-button>
          <el-button @click="runSample">抽样</el-button>
        </el-form-item>
      </el-form>

      <p v-if="intentFallback" class="hint">
        未能读取意图目录（缺 capabilities:read），已降级为关系名，预览可能为空；请以「能力与评测」页的意图列表为准。
      </p>

      <el-table :data="preview?.rows ?? []" size="small">
        <el-table-column prop="subject" label="主体" width="180" />
        <el-table-column prop="relation" label="关系" width="180" />
        <el-table-column prop="object" label="结果（截断 120 字）" min-width="320" />
      </el-table>
      <p v-if="preview && !preview.rows.length" class="hint">该意图暂无结果（可能是数据缺口）。</p>
      <p v-if="preview?.truncated" class="hint">结果超过上限，已截断。</p>

      <template v-if="sample">
        <el-divider content-position="left">抽样（{{ sample.intent }}）</el-divider>
        <p class="hint">{{ sample.question }}</p>
      </template>
    </el-card>
  </div>
</template>

<style scoped>
.block {
  margin-top: 16px;
}

.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.table {
  margin-top: 12px;
}

.hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: #7b8b84;
}
</style>
