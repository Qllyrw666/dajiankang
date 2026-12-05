<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { createUser, getUsers, resetUserPassword, updateUser } from '@/api/admin'
import type { AdminRole, UserItem } from '@/api/adminTypes'
import { useAuthStore } from '@/stores/auth'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()

const ROLES: AdminRole[] = ['admin', 'maintainer', 'employee']
const ROLE_LABEL: Record<AdminRole, string> = {
  admin: '系统管理员',
  maintainer: '系统维护员',
  employee: '员工',
}

const users = ref<UserItem[]>([])
const total = ref(0)
const loading = ref(false)
const saving = ref(false)
const dialog = ref(false)
const form = reactive({
  username: '',
  display_name: '',
  role: 'employee' as AdminRole,
  password: '',
})

function fmt(ts: string | null): string {
  return ts ? ts.replace('T', ' ').slice(0, 19) : '-'
}

const fail = useApiError()

async function load(): Promise<void> {
  loading.value = true
  try {
    const page = await getUsers()
    users.value = page.users
    total.value = page.total
  } catch (exc) {
    fail(exc, '加载账号失败')
  } finally {
    loading.value = false
  }
}

function openCreate(): void {
  form.username = ''
  form.display_name = ''
  form.role = 'employee'
  form.password = ''
  dialog.value = true
}

async function submit(): Promise<void> {
  if (!form.username.trim() || !form.display_name.trim() || !form.password) {
    ElMessage.warning('请填写账号、显示名与初始密码')
    return
  }
  saving.value = true
  try {
    await createUser({ ...form })
    ElMessage.success('已创建；该账号首次登录必须修改密码')
    dialog.value = false
    await load()
  } catch (exc) {
    fail(exc, '创建失败')
  } finally {
    saving.value = false
  }
}

async function changeRole(row: UserItem, value: unknown): Promise<void> {
  const role = value as AdminRole
  try {
    const next = await updateUser(row.id, { role })
    row.role = next.role
    ElMessage.success('角色已更新')
  } catch (exc) {
    fail(exc, '角色更新失败')
  }
}

async function changeActive(row: UserItem, value: unknown): Promise<void> {
  const active = Boolean(value)
  try {
    const next = await updateUser(row.id, { is_active: active })
    row.is_active = next.is_active
    ElMessage.success(active ? '账号已启用' : '账号已停用')
  } catch (exc) {
    // 停用最后一个可用管理员会被后端拒绝，保持原状态
    fail(exc, '状态更新失败')
  }
}

async function doReset(row: UserItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `重置后「${row.display_name}」的密码由系统随机生成，该账号下次登录必须改密。`,
      '确认重置密码',
      { type: 'warning', confirmButtonText: '确认重置', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await resetUserPassword(row.id)
    row.must_change_password = true
    ElMessage.success('已重置，请线下告知本人')
  } catch (exc) {
    fail(exc, '重置失败')
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>
        <div class="head">
          <span>账号（共 {{ total }} 个）</span>
          <el-button v-if="auth.has('users:write')" size="small" type="primary" @click="openCreate">
            新建账号
          </el-button>
        </div>
      </template>

      <p class="hint">
        密码规则：≥10 位、含字母与数字、不含用户名；新建与重置一律标记「首次登录必须改密」。
        不得停用最后一个可用管理员（后端 409）。
      </p>

      <el-table :data="users" size="small">
        <el-table-column prop="id" label="#" width="60" />
        <el-table-column prop="username" label="账号" min-width="150" />
        <el-table-column prop="display_name" label="显示名" min-width="120" />
        <el-table-column label="角色" width="160">
          <template #default="{ row }">
            <el-select
              :model-value="row.role"
              size="small"
              :disabled="!auth.has('users:write') || !row.is_active"
              @change="(value) => changeRole(row as UserItem, value)"
            >
              <el-option v-for="role in ROLES" :key="role" :label="ROLE_LABEL[role]" :value="role" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="90">
          <template #default="{ row }">
            <el-switch
              :model-value="row.is_active"
              size="small"
              :disabled="!auth.has('users:write')"
              @change="(value) => changeActive(row as UserItem, value)"
            />
          </template>
        </el-table-column>
        <el-table-column label="待改密" width="90">
          <template #default="{ row }">
            <el-tag :type="row.must_change_password ? 'warning' : 'info'" size="small">
              {{ row.must_change_password ? '是' : '否' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="最近登录" min-width="170">
          <template #default="{ row }">{{ fmt(row.last_login_at) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" min-width="170">
          <template #default="{ row }">{{ fmt(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-button
              v-if="auth.has('users:write')"
              text
              size="small"
              type="primary"
              @click="doReset(row as UserItem)"
            >
              重置密码
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="dialog" title="新建账号" width="480px">
      <el-form label-width="90px">
        <el-form-item label="账号">
          <el-input v-model="form.username" placeholder="如 demo-nurse01（不得含真实姓名）" />
        </el-form-item>
        <el-form-item label="显示名">
          <el-input v-model="form.display_name" placeholder="如 示例护士" />
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="form.role" style="width: 100%">
            <el-option v-for="role in ROLES" :key="role" :label="ROLE_LABEL[role]" :value="role" />
          </el-select>
        </el-form-item>
        <el-form-item label="初始密码">
          <el-input v-model="form.password" type="password" show-password autocomplete="new-password" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">创建</el-button>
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
</style>
