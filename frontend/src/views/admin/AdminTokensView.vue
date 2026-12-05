<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { createToken, getTokens, revokeToken } from '@/api/admin'
import type { TokenCreateResult, TokenItem } from '@/api/adminTypes'
import { useAuthStore } from '@/stores/auth'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()

const tokens = ref<TokenItem[]>([])
const total = ref(0)
const loading = ref(false)
const saving = ref(false)
const dialog = ref(false)
const created = ref<TokenCreateResult | null>(null)
const resultDialog = ref(false)
const form = reactive({ name: '', scope: 'ask:read', expires_at: '' })

function fmt(ts: string | null): string {
  return ts ? ts.replace('T', ' ').slice(0, 19) : '-'
}

function statusOf(row: TokenItem): { label: string; type: 'success' | 'info' | 'danger' } {
  if (row.revoked_at) return { label: '已吊销', type: 'danger' }
  if (row.expires_at && new Date(row.expires_at).getTime() <= Date.now()) {
    return { label: '已过期', type: 'info' }
  }
  return { label: '有效', type: 'success' }
}

const fail = useApiError()

async function load(): Promise<void> {
  loading.value = true
  try {
    const page = await getTokens()
    tokens.value = page.tokens
    total.value = page.total
  } catch (exc) {
    fail(exc, '加载令牌失败')
  } finally {
    loading.value = false
  }
}

function openCreate(): void {
  form.name = ''
  form.scope = 'ask:read'
  form.expires_at = ''
  dialog.value = true
}

async function submit(): Promise<void> {
  if (!form.name.trim() || !form.scope.trim()) {
    ElMessage.warning('请填写令牌名与 scope')
    return
  }
  saving.value = true
  try {
    created.value = await createToken({
      name: form.name.trim(),
      scope: form.scope.trim(),
      expires_at: form.expires_at || null,
    })
    dialog.value = false
    resultDialog.value = true
    await load()
  } catch (exc) {
    fail(exc, '签发失败')
  } finally {
    saving.value = false
  }
}

async function copyToken(): Promise<void> {
  if (!created.value) return
  try {
    await navigator.clipboard.writeText(created.value.token)
    ElMessage.success('已复制')
  } catch {
    ElMessage.warning('浏览器拒绝写入剪贴板，请手动选择复制')
  }
}

async function doRevoke(row: TokenItem): Promise<void> {
  try {
    await ElMessageBox.confirm(`吊销后「${row.name}」立即失效且不可恢复。`, '确认吊销', {
      type: 'warning',
      confirmButtonText: '确认吊销',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await revokeToken(row.id)
    ElMessage.success('已吊销')
    await load()
  } catch (exc) {
    fail(exc, '吊销失败')
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>
        <div class="head">
          <span>API 令牌（共 {{ total }} 个）</span>
          <el-button v-if="auth.has('tokens:write')" size="small" type="primary" @click="openCreate">
            签发令牌
          </el-button>
        </div>
      </template>

      <p class="hint">
        库内只存 sha256，<strong>明文仅在签发响应中出现一次</strong>；scope 为逗号分隔的权限范围（如
        <code>ask:read</code>）。吊销不可逆。
      </p>

      <el-table :data="tokens" size="small">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column prop="name" label="名称" min-width="150" />
        <el-table-column prop="scope" label="scope" min-width="200" show-overflow-tooltip />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusOf(row as TokenItem).type" size="small">
              {{ statusOf(row as TokenItem).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="签发时间" min-width="170">
          <template #default="{ row }">{{ fmt(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="过期时间" min-width="170">
          <template #default="{ row }">{{ fmt(row.expires_at) }}</template>
        </el-table-column>
        <el-table-column label="最近使用" min-width="170">
          <template #default="{ row }">{{ fmt(row.last_used_at) }}</template>
        </el-table-column>
        <el-table-column prop="created_by" label="签发人" width="130" />
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button
              v-if="!row.revoked_at && auth.has('tokens:write')"
              text
              size="small"
              type="danger"
              @click="doRevoke(row as TokenItem)"
            >
              吊销
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="dialog" title="签发 API 令牌" width="480px">
      <el-form label-width="90px">
        <el-form-item label="名称">
          <el-input v-model="form.name" placeholder="如 示例-检验科只读" />
        </el-form-item>
        <el-form-item label="scope">
          <el-input v-model="form.scope" placeholder="逗号分隔，如 ask:read,documents:read" />
        </el-form-item>
        <el-form-item label="过期时间">
          <el-date-picker
            v-model="form.expires_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm:ss"
            placeholder="留空表示长期有效"
            style="width: 100%"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">签发</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="resultDialog" title="令牌已签发（仅显示一次）" width="560px">
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        title="关闭后无法再次查看明文"
        description="请立即复制并通过安全渠道交付；泄露后只能吊销重签。"
      />
      <div v-if="created" class="token-box">
        <code>{{ created.token }}</code>
      </div>
      <template #footer>
        <el-button @click="resultDialog = false">关闭</el-button>
        <el-button type="primary" @click="copyToken">复制</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.hint {
  margin: 0 0 12px;
  font-size: 12px;
  color: #7b8b84;
}

.hint code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.token-box {
  margin-top: 14px;
  padding: 12px;
  background: #f6f8f7;
  border: 1px solid #e3ebe7;
  border-radius: 6px;
  word-break: break-all;
}

.token-box code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
</style>
