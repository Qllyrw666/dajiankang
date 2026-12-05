<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { getCapabilities, getEvalReports, getPrompts, runEval } from '@/api/admin'
import { useAuthStore } from '@/stores/auth'
import type { Capabilities, EvalReport, PromptsInfo } from '@/api/adminTypes'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()
const caps = ref<Capabilities | null>(null)
const prompts = ref<PromptsInfo | null>(null)
const reports = ref<EvalReport[]>([])
const suite = ref('default')
const loading = ref(false)
const running = ref(false)

const fail = useApiError()

async function load(): Promise<void> {
  loading.value = true
  try {
    caps.value = await getCapabilities()
    prompts.value = await getPrompts()
    reports.value = (await getEvalReports()).reports
  } catch (exc) {
    fail(exc, '加载能力与评测信息失败')
  } finally {
    loading.value = false
  }
}

async function doEval(): Promise<void> {
  if (!suite.value.trim()) {
    ElMessage.warning('请填写 suite 名称')
    return
  }
  running.value = true
  try {
    const ref_ = await runEval({ suite: suite.value.trim() })
    ElMessage.success(`评测任务已创建：${ref_.task_id}（job 车道，不阻塞入库）`)
    try {
      reports.value = (await getEvalReports()).reports
    } catch {
      // 任务已入队，报告列表刷新失败不影响主流程
    }
  } catch (exc) {
    fail(exc, '评测任务创建失败')
  } finally {
    running.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>能力开关（只读）</template>
      <el-space wrap>
        <el-tag v-for="(value, key) in caps?.switches ?? {}" :key="key" :type="value ? 'success' : 'info'" effect="plain">
          {{ key }}：{{ value ? '开' : '关' }}
        </el-tag>
      </el-space>
      <p v-if="caps?.gaps.length" class="hint">已知缺口：{{ caps.gaps.join('；') }}</p>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>意图（{{ caps?.intents.length ?? 0 }} 类）</template>
      <el-space wrap>
        <el-tag v-for="intent in caps?.intents ?? []" :key="intent.value" effect="plain">
          {{ intent.label }}（{{ intent.value }}）
        </el-tag>
      </el-space>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>关系目录（{{ caps?.relations.length ?? 0 }} 条）</template>
      <el-table :data="caps?.relations ?? []" size="small">
        <el-table-column prop="name" label="关系" width="170" />
        <el-table-column prop="label" label="含义" width="170" />
        <el-table-column label="数据" width="100">
          <template #default="{ row }">
            <el-tag :type="row.available ? 'success' : 'warning'" size="small">{{ row.available ? '有' : '缺口' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="gap_note" label="说明" min-width="260" />
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>Prompt 指纹（只读，不回传全文）</template>
      <el-table :data="prompts?.prompts ?? []" size="small">
        <el-table-column prop="name" label="名称" width="200" />
        <el-table-column prop="sha256" label="sha256" min-width="340" />
        <el-table-column prop="length" label="长度" width="100" />
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="head">
          <span>离线评测</span>
          <el-space>
            <el-input v-model="suite" style="width: 160px" placeholder="suite 名称" />
            <el-button
              size="small"
              type="primary"
              :loading="running"
              :disabled="!auth.has('eval:run')"
              @click="doEval"
            >
              跑批
            </el-button>
          </el-space>
        </div>
      </template>
      <el-table :data="reports" size="small">
        <el-table-column prop="file" label="报告" min-width="280" />
        <el-table-column prop="created_at" label="生成时间" min-width="180" />
        <el-table-column prop="size_bytes" label="大小(Byte)" width="120" />
      </el-table>
      <p class="hint">评测在 job 车道执行，不与入库抢 worker；报告只读 eval/reports 白名单目录。</p>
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

.hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: #7b8b84;
}
</style>
