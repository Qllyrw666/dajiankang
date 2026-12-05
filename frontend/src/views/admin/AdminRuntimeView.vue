<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { getHealthCurrent, getHealthHistory, getRuntimeInfo, getVersions, probeHealth } from '@/api/admin'
import type { HealthCurrent, RuntimeInfo, VersionsInfo } from '@/api/adminTypes'
import { useApiError } from '@/utils/apiError'

const info = ref<RuntimeInfo | null>(null)
const versions = ref<VersionsInfo | null>(null)
const current = ref<HealthCurrent | null>(null)
const samples = ref<HealthCurrent[]>([])
const probing = ref(false)
const loading = ref(false)
const fail = useApiError()

const healthType = computed(() => {
  const status = current.value?.status
  if (status === 'ok') return 'success'
  if (status === 'degraded') return 'warning'
  return 'danger'
})

/** 预热报告是自由结构（Record<string, 标量>），steps 仅在存在且为数组时才渲染 */
const warmupSteps = computed<Array<Record<string, any>>>(() => {
  const steps = info.value?.warmup.report?.['steps']
  return Array.isArray(steps) ? (steps as Array<Record<string, any>>) : []
})

async function load(): Promise<void> {
  loading.value = true
  try {
    const [runtime, ver, history, latest] = await Promise.all([
      getRuntimeInfo(),
      getVersions(),
      getHealthHistory('24h'),
      getHealthCurrent(),
    ])
    info.value = runtime
    versions.value = ver
    samples.value = history.samples.slice(-20).reverse()
    current.value = latest
  } catch (exc) {
    fail(exc, '加载运行环境失败')
  } finally {
    loading.value = false
  }
}

async function probe(): Promise<void> {
  probing.value = true
  try {
    const result = await probeHealth()
    current.value = result.result
    ElMessage.success(
      result.cached
        ? `冷却中（${result.cooldown_seconds.toFixed(1)}s），返回上次结果：${result.result.status}`
        : `探测完成：${result.result.status}`,
    )
    await load()
  } catch (exc) {
    fail(exc, '健康探测失败')
  } finally {
    probing.value = false
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>
        <div class="head">
          <span>进程与版本</span>
          <el-button size="small" :loading="probing" @click="probe">手动探测（10s 冷却）</el-button>
        </div>
      </template>
      <el-descriptions v-if="info" :column="3" border>
        <el-descriptions-item label="应用">{{ info.app_name }}（{{ info.app_env }}）</el-descriptions-item>
        <el-descriptions-item label="版本">{{ info.app_version }}</el-descriptions-item>
        <el-descriptions-item label="Python">{{ info.python_version }}</el-descriptions-item>
        <el-descriptions-item label="PID">{{ info.pid }}</el-descriptions-item>
        <el-descriptions-item label="启动于">{{ info.process_start_at }}</el-descriptions-item>
        <el-descriptions-item label="运行时长">{{ Math.round(info.uptime_seconds / 60) }} 分钟</el-descriptions-item>
        <el-descriptions-item label="kb_version">{{ info.kb_version }}</el-descriptions-item>
        <el-descriptions-item label="Milvus 集合">{{ info.milvus_collection }}</el-descriptions-item>
        <el-descriptions-item label="资料根目录">{{ info.documents_root }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>当前健康（GET /admin/health/current）</template>
      <el-empty v-if="!current" description="暂无健康快照" />
      <el-descriptions v-else :column="4" border>
        <el-descriptions-item label="状态">
          <el-tag :type="healthType" size="small">{{ current.status }}</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="采样时间">{{ current.ts }}</el-descriptions-item>
        <el-descriptions-item label="kg / documents / cache">
          {{ current.kg ? '✓' : '✗' }} / {{ current.documents ? '✓' : '✗' }} / {{ current.cache ? '✓' : '✗' }}
        </el-descriptions-item>
        <el-descriptions-item label="耗时">
          {{ current.latency_ms === null ? '-' : `${current.latency_ms} ms` }}
        </el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>依赖矩阵</template>
      <el-table :data="info?.dependency_matrix ?? []" size="small">
        <el-table-column prop="name" label="依赖" width="140" />
        <el-table-column prop="required" label="必需" width="80">
          <template #default="{ row }">
            <el-tag :type="row.required ? 'danger' : 'info'" size="small">{{ row.required ? '是' : '否' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="available" label="可用" width="80">
          <template #default="{ row }">
            <el-tag :type="row.available ? 'success' : 'info'" size="small">
              {{ row.available ? '可用' : '不可用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="note" label="说明" min-width="240" />
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>预热状态</template>
      <el-descriptions :column="2" border>
        <el-descriptions-item label="启用">{{ info?.warmup.enabled ? '是' : '否' }}</el-descriptions-item>
        <el-descriptions-item label="完成">{{ info?.warmup.done ? '是' : '否' }}</el-descriptions-item>
      </el-descriptions>
      <el-table v-if="warmupSteps.length" :data="warmupSteps" size="small" class="table">
        <el-table-column prop="name" label="步骤" min-width="180" />
        <el-table-column prop="ok" label="结果" width="90">
          <template #default="{ row }">{{ row.ok ? '成功' : '失败' }}</template>
        </el-table-column>
        <el-table-column prop="elapsed_ms" label="耗时(ms)" width="110" />
        <el-table-column prop="skipped" label="跳过" width="80" />
      </el-table>
    </el-card>

    <el-card v-if="versions" shadow="never" class="block">
      <template #header>版本信息</template>
      <el-descriptions :column="3" border>
        <el-descriptions-item label="pipeline">{{ versions.pipeline_version }}</el-descriptions-item>
        <el-descriptions-item label="manifest">v{{ versions.manifest_version }}</el-descriptions-item>
        <el-descriptions-item label="schema">v{{ versions.ops_schema_version }}</el-descriptions-item>
        <el-descriptions-item label="embedding">{{ versions.embedding_model }}</el-descriptions-item>
        <el-descriptions-item label="chunk">{{ versions.chunk_size }} / {{ versions.chunk_overlap }}</el-descriptions-item>
        <el-descriptions-item label="collection">{{ versions.collection }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>健康历史（24h，最多 20 条）</template>
      <el-empty v-if="!samples.length" description="暂无采样" />
      <el-table v-else :data="samples" size="small">
        <el-table-column prop="ts" label="时间" min-width="190" />
        <el-table-column prop="status" label="状态" width="110" />
        <el-table-column prop="latency_ms" label="耗时(ms)" width="110" />
      </el-table>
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
</style>
