<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import { cancelTask, getTask, getTaskEvents, getTasks } from '@/api/admin'
import type { TaskDetail, TaskEvent, TaskItem } from '@/api/adminTypes'
import { useAuthStore } from '@/stores/auth'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()

const tasks = ref<TaskItem[]>([])
const total = ref(0)
const status = ref('')
const loading = ref(false)
const detail = ref<TaskDetail | null>(null)
const events = ref<TaskEvent[]>([])
const drawer = ref(false)
const fail = useApiError()
let timer: number | undefined

async function load(): Promise<void> {
  loading.value = true
  try {
    const page = await getTasks()
    tasks.value = status.value ? page.tasks.filter((item) => item.status === status.value) : page.tasks
    total.value = page.total
  } catch (exc) {
    fail(exc, '加载任务失败')
  } finally {
    loading.value = false
  }
}

async function open(row: TaskItem): Promise<void> {
  drawer.value = true
  detail.value = null
  events.value = []
  try {
    detail.value = await getTask(row.id)
    await pullEvents(row.id)
  } catch (exc) {
    fail(exc, '加载任务详情失败')
  }
}

async function pullEvents(taskId: string): Promise<void> {
  try {
    const last = events.value.length ? events.value[events.value.length - 1].seq : 0
    const page = await getTaskEvents(taskId, last)
    if (page.events.length) events.value = [...events.value, ...page.events]
  } catch (exc) {
    fail(exc, '加载任务事件失败')
  }
}

async function doCancel(row: TaskItem): Promise<void> {
  try {
    await cancelTask(row.id)
    ElMessage.success('已请求取消（写入阶段将拒绝取消）')
    await load()
  } catch (exc) {
    // 已进入 inserting/manifest 时后端返回 409，统一收口给冲突提示
    fail(exc, '取消失败')
  }
}

onMounted(() => {
  void load()
  timer = window.setInterval(() => {
    if (drawer.value && detail.value) void pullEvents(detail.value.id)
    else void load()
  }, 4000)
})

onUnmounted(() => {
  if (timer) window.clearInterval(timer)
})
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>
        <div class="head">
          <span>任务（共 {{ total }} 条）</span>
          <el-space>
            <el-select v-model="status" clearable placeholder="状态筛选" style="width: 160px" @change="load">
              <el-option v-for="s in ['queued', 'running', 'succeeded', 'failed', 'canceled', 'interrupted']" :key="s" :label="s" :value="s" />
            </el-select>
            <el-button size="small" @click="load">刷新</el-button>
          </el-space>
        </div>
      </template>

      <el-table :data="tasks" size="small">
        <el-table-column prop="id" label="任务" width="150" show-overflow-tooltip />
        <el-table-column prop="type" label="类型" width="120" />
        <el-table-column prop="lane" label="车道" width="90" />
        <el-table-column prop="status" label="状态" width="110" />
        <el-table-column prop="progress" label="进度" width="90">
          <template #default="{ row }">{{ row.progress }}%</template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" min-width="180" />
        <el-table-column prop="error_message" label="错误" min-width="180" show-overflow-tooltip />
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button text size="small" @click="open(row as TaskItem)">详情</el-button>
            <el-button
              v-if="['queued', 'running'].includes(row.status) && auth.has('tasks:cancel')"
              text
              size="small"
              type="danger"
              @click="doCancel(row as TaskItem)"
            >
              取消
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-drawer v-model="drawer" title="任务详情" size="46%">
      <template v-if="detail">
        <el-descriptions :column="2" border>
          <el-descriptions-item label="状态">{{ detail.status }}</el-descriptions-item>
          <el-descriptions-item label="检查点">{{ detail.checkpoint ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="进度">{{ detail.progress }}%</el-descriptions-item>
          <el-descriptions-item label="取消请求">{{ detail.cancel_requested_at ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="错误码">{{ detail.error_code ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="错误信息">{{ detail.error_message ?? '-' }}</el-descriptions-item>
        </el-descriptions>

        <el-divider content-position="left">参数</el-divider>
        <pre class="json">{{ JSON.stringify(detail.params, null, 2) }}</pre>

        <el-divider content-position="left">结果</el-divider>
        <pre class="json">{{ JSON.stringify(detail.result, null, 2) }}</pre>

        <el-divider content-position="left">事件（增量轮询）</el-divider>
        <el-empty v-if="!events.length" description="暂无事件" />
        <el-timeline v-else>
          <el-timeline-item
            v-for="event in events"
            :key="event.seq"
            :timestamp="`#${event.seq} ${event.ts}`"
            :type="event.level === 'error' ? 'danger' : event.level === 'warn' ? 'warning' : 'primary'"
          >
            {{ event.event }}
          </el-timeline-item>
        </el-timeline>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.json {
  margin: 0;
  padding: 10px;
  background: #f6f8f7;
  border-radius: 6px;
  font-size: 12px;
  max-height: 220px;
  overflow: auto;
}
</style>
