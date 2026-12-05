<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'

import {
  applyConfigRequest,
  clearCache,
  createConfigRequest,
  getConfig,
  getConfigChanges,
  writeConfig,
} from '@/api/admin'
import { useAuthStore } from '@/stores/auth'
import type { ConfigChange, ConfigSnapshot } from '@/api/adminTypes'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()
const fail = useApiError()
const snapshot = ref<ConfigSnapshot | null>(null)
const changes = ref<ConfigChange[]>([])
const loading = ref(false)
const form = reactive({ key: '', requested_value: '', reason: '' })
const applyDialog = ref(false)
const applying = ref<ConfigChange | null>(null)
const note = ref('')
const writeDialog = ref(false)
const writeForm = reactive({ key: '', value: '' })
const writing = ref(false)

const editableItems = computed(() => (snapshot.value?.items ?? []).filter((item) => item.editable))
const maskedRows = computed(() =>
  Object.entries(snapshot.value?.masked ?? {}).map(([key, value]) => ({ key, value })),
)

async function load(): Promise<void> {
  loading.value = true
  try {
    snapshot.value = await getConfig()
    changes.value = (await getConfigChanges()).changes
    if (!form.key && snapshot.value.items.length) form.key = snapshot.value.items[0].key
  } catch (exc) {
    fail(exc, '加载配置失败')
  } finally {
    loading.value = false
  }
}

async function submitRequest(): Promise<void> {
  if (!form.key || !form.requested_value || !form.reason.trim()) {
    ElMessage.warning('请填写配置项、目标值与原因')
    return
  }
  try {
    await createConfigRequest({ ...form })
    ElMessage.success('已提交申请；回填「已执行」后才会写入覆盖层')
    form.requested_value = ''
    form.reason = ''
    await load()
  } catch (exc) {
    fail(exc, '提交申请失败')
  }
}

function openApply(row: ConfigChange): void {
  applying.value = row
  note.value = ''
  applyDialog.value = true
}

async function confirmApply(): Promise<void> {
  if (!applying.value) return
  try {
    await applyConfigRequest(applying.value.id, { applied_note: note.value || '已应用' })
    ElMessage.success('已回填并写入覆盖层（重启后生效）')
    applyDialog.value = false
    await load()
  } catch (exc) {
    fail(exc, '回填失败')
  }
}

function openWrite(): void {
  if (!snapshot.value?.config_write_enabled) {
    ElMessage.warning('后端未开启配置直写（config_write_enabled=false），请走「申请 → 回填」流程')
    return
  }
  if (!editableItems.value.length) {
    ElMessage.warning('没有可直写的白名单配置项')
    return
  }
  writeForm.key = editableItems.value[0].key
  writeForm.value = String(editableItems.value[0].current ?? '')
  writeDialog.value = true
}

function onWriteKeyChange(): void {
  const item = editableItems.value.find((entry) => entry.key === writeForm.key)
  writeForm.value = String(item?.current ?? '')
}

async function confirmWrite(): Promise<void> {
  if (!writeForm.key) {
    ElMessage.warning('请选择配置项')
    return
  }
  writing.value = true
  try {
    await writeConfig({ values: { [writeForm.key]: writeForm.value } })
    ElMessage.success('已写入（重启后生效）')
    writeDialog.value = false
    await load()
  } catch (exc) {
    fail(exc, '直接写入失败')
  } finally {
    writing.value = false
  }
}

async function doClearCache(): Promise<void> {
  try {
    const result = await clearCache()
    ElMessage.success(`缓存已清理（${result.scope}，${result.cleared} 项）`)
  } catch (exc) {
    fail(exc, '清理缓存失败')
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
      title="配置为「申请 → 回填」流程"
      description="首期不允许直接改配置；回填「已执行」后才会写入 runtime/config_override.json，且必须重启进程生效。密钥与连接串只读且脱敏。"
    />

    <el-card shadow="never" class="block">
      <template #header>当前配置（白名单可申请）</template>
      <el-table :data="snapshot?.items ?? []" size="small">
        <el-table-column prop="key" label="配置项" min-width="220" />
        <el-table-column prop="current" label="当前值" min-width="160" />
        <el-table-column prop="override" label="覆盖值" min-width="140" />
        <el-table-column label="可改" width="80">
          <template #default="{ row }">
            <el-tag :type="row.editable ? 'success' : 'info'" size="small">{{ row.editable ? '可申请' : '只读' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="生效" width="110">
          <template #default="{ row }">{{ row.requires_restart ? '重启生效' : '即时' }}</template>
        </el-table-column>
        <el-table-column prop="source" label="来源" width="100" />
      </el-table>
      <div class="status-line">
        <span class="hint">覆盖层：{{ snapshot?.override_path }}</span>
        <el-tag :type="snapshot?.override_exists ? 'success' : 'info'" size="small">
          {{ snapshot?.override_exists ? '覆盖层已生成' : '未生成覆盖层' }}
        </el-tag>
        <el-tag :type="snapshot?.config_write_enabled ? 'warning' : 'info'" size="small">
          直写{{ snapshot?.config_write_enabled ? '已开启' : '未开启' }}
        </el-tag>
      </div>
    </el-card>

    <el-card v-if="maskedRows.length" shadow="never" class="block">
      <template #header>脱敏值（密钥与连接串只读，不回显明文）</template>
      <el-table :data="maskedRows" size="small">
        <el-table-column prop="key" label="配置项" min-width="260" />
        <el-table-column prop="value" label="脱敏值" min-width="200" />
      </el-table>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>提交变更申请</template>
      <el-form inline>
        <el-form-item label="配置项">
          <el-select v-model="form.key" style="width: 220px">
            <el-option v-for="item in snapshot?.items ?? []" :key="item.key" :label="item.key" :value="item.key" :disabled="!item.editable" />
          </el-select>
        </el-form-item>
        <el-form-item label="目标值">
          <el-input v-model="form.requested_value" style="width: 140px" />
        </el-form-item>
        <el-form-item label="原因">
          <el-input v-model="form.reason" style="width: 240px" />
        </el-form-item>
        <el-form-item>
          <el-button v-if="auth.has('config:request')" type="primary" @click="submitRequest">提交申请</el-button>
          <el-button
            v-if="auth.has('config:write')"
            :disabled="!snapshot?.config_write_enabled"
            @click="openWrite"
          >
            直接写入（需开启）
          </el-button>
          <el-button v-if="auth.has('cache:clear')" @click="doClearCache">清理缓存</el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>变更历史（未回填不落盘）</template>
      <el-table :data="changes" size="small">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column prop="key" label="配置项" min-width="180" />
        <el-table-column prop="current_value" label="原值" width="120" />
        <el-table-column prop="requested_value" label="目标值" width="120" />
        <el-table-column prop="reason" label="原因" min-width="160" />
        <el-table-column prop="status" label="状态" width="110" />
        <el-table-column prop="requested_at" label="申请时间" min-width="180" />
        <el-table-column prop="applied_at" label="回填时间" min-width="180" />
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-button
              v-if="row.status !== 'applied' && auth.has('config:write')"
              text
              size="small"
              type="primary"
              @click="openApply(row as ConfigChange)"
            >
              回填
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="applyDialog" title="回填「已执行」" width="460px">
      <el-form label-width="90px">
        <el-form-item label="执行说明">
          <el-input v-model="note" type="textarea" :rows="3" placeholder="如：2026-12-06 02:00 维护窗口重启后应用" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="applyDialog = false">取消</el-button>
        <el-button type="primary" @click="confirmApply">确认回填</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="writeDialog" title="直接写入配置（仅白名单）" width="480px">
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        title="直接写入会立即生成覆盖层"
        description="仅当后端 config_write_enabled=true 时可用；写入后仍需重启进程才生效。"
      />
      <el-form label-width="90px" class="write-form">
        <el-form-item label="配置项">
          <el-select v-model="writeForm.key" style="width: 100%" @change="onWriteKeyChange">
            <el-option v-for="item in editableItems" :key="item.key" :label="item.key" :value="item.key" />
          </el-select>
        </el-form-item>
        <el-form-item label="新值">
          <el-input v-model="writeForm.value" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="writeDialog = false">取消</el-button>
        <el-button type="primary" :loading="writing" @click="confirmWrite">写入</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.block {
  margin-top: 16px;
}

.hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: #7b8b84;
}

.status-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.status-line .hint {
  margin: 0;
}

.write-form {
  margin-top: 12px;
}
</style>
