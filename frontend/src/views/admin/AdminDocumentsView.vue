<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'

import {
  getDocumentChunks,
  getDocuments,
  ingestDocuments,
  preflightDocuments,
  registerArchiveCandidates,
  registerDocument,
  reindexDocuments,
} from '@/api/admin'
import type { ChunkItem, DocumentsList, IngestMode, PreflightResult } from '@/api/adminTypes'
import { useAuthStore } from '@/stores/auth'
import { useApiError } from '@/utils/apiError'

const auth = useAuthStore()
const data = ref<DocumentsList | null>(null)
const selected = ref<string[]>([])
const registerPath = ref('')
const mode = ref<IngestMode>('parse_only')
const preflight = ref<PreflightResult | null>(null)
const chunks = ref<ChunkItem[]>([])
const loading = ref(false)
const fail = useApiError()

async function load(): Promise<void> {
  loading.value = true
  try {
    data.value = await getDocuments()
  } catch (exc) {
    fail(exc, '加载资料清单失败')
  } finally {
    loading.value = false
  }
}

async function doRegister(): Promise<void> {
  if (!registerPath.value.trim()) return
  try {
    const result = await registerDocument({ path: registerPath.value.trim() })
    ElMessage[result.duplicate ? 'warning' : 'success'](
      result.duplicate ? `已存在同内容文档：${result.duplicate_of}` : `登记成功：${result.file}`,
    )
    registerPath.value = ''
    await load()
  } catch (exc) {
    fail(exc, '登记失败')
  }
}

async function doPreflight(): Promise<void> {
  if (!selected.value.length) {
    ElMessage.warning('请先选择文档')
    return
  }
  try {
    preflight.value = await preflightDocuments({ doc_ids: selected.value, mode: mode.value })
  } catch (exc) {
    fail(exc, '预检失败')
  }
}

async function doIngest(): Promise<void> {
  if (!preflight.value) return
  try {
    const ref_ = await ingestDocuments({
      doc_ids: preflight.value.doc_ids,
      mode: preflight.value.mode,
      confirm_token: preflight.value.confirm_token,
    })
    ElMessage.success(`任务已创建：${ref_.task_id}（去任务中心查看进度）`)
    preflight.value = null
  } catch (exc) {
    // confirm_token 过期或 doc_ids/mode 变更后 token 失效，都走这里
    fail(exc, '入库任务创建失败')
  }
}

async function doReindex(): Promise<void> {
  try {
    const ref_ = await reindexDocuments()
    ElMessage.success(`重建任务已创建：${ref_.task_id}`)
  } catch (exc) {
    fail(exc, '重建任务创建失败')
  }
}

async function doArchive(): Promise<void> {
  try {
    const result = await registerArchiveCandidates()
    ElMessage.info(result.registered.length ? `待删清单 ${result.registered.length} 项（不删除文件）` : '暂无待删登记')
  } catch (exc) {
    fail(exc, '生成待删清单失败')
  }
}

async function openChunks(docId: string): Promise<void> {
  try {
    const page = await getDocumentChunks(docId, 10)
    chunks.value = page.chunks
    ElMessage.info(`共 ${page.total} 个 chunk，展示前 ${page.chunks.length} 条`)
  } catch (exc) {
    fail(exc, '加载 chunk 失败')
  }
}

onMounted(load)
</script>

<template>
  <div v-loading="loading">
    <el-card shadow="never">
      <template #header>库状态</template>
      <el-descriptions v-if="data" :column="5" border>
        <el-descriptions-item label="manifest 篇数">{{ data.manifest_document_count }}</el-descriptions-item>
        <el-descriptions-item label="库内篇数">{{ data.store_document_count }}</el-descriptions-item>
        <el-descriptions-item label="库内 chunk">{{ data.store_chunk_count }}</el-descriptions-item>
        <el-descriptions-item label="一致性">
          <el-tag :type="data.consistent ? 'success' : 'danger'" size="small">
            {{ data.consistent ? '一致' : '不一致' }}
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="待删登记">{{ data.archived_candidates.length }}</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>路径登记（服务端路径，不上传文件）</template>
      <el-form inline>
        <el-form-item label="PDF 路径">
          <el-input v-model="registerPath" placeholder="runtime/documents/xxx.pdf 或相对该目录的路径" style="width: 460px" />
        </el-form-item>
        <el-form-item>
          <el-button v-if="auth.has('documents:register')" type="primary" @click="doRegister">登记</el-button>
          <el-button @click="doArchive">生成待删清单</el-button>
          <el-button v-if="auth.has('documents:reindex')" @click="doReindex">重建索引</el-button>
        </el-form-item>
      </el-form>
      <p class="hint">只接受 documents_root 之下的 .pdf；登记只做 sha256 判重，不入库。</p>
    </el-card>

    <el-card shadow="never" class="block">
      <template #header>
        <div class="head">
          <span>文档清单</span>
          <el-space>
            <el-select v-model="mode" style="width: 170px">
              <el-option label="预检（不编码，推荐）" value="parse_only" />
              <el-option label="高成本预演（全量向量化）" value="dry_run" />
              <el-option label="正式入库" value="ingest" />
            </el-select>
            <el-button size="small" @click="doPreflight">预检所选</el-button>
            <el-button
              v-if="auth.has('documents:ingest')"
              size="small"
              type="primary"
              :disabled="!preflight"
              @click="doIngest"
            >
              确认入库
            </el-button>
          </el-space>
        </div>
      </template>

      <el-table :data="data?.documents ?? []" size="small" @selection-change="(rows: any[]) => (selected = rows.map((r) => r.doc_id))">
        <el-table-column type="selection" width="46" />
        <el-table-column prop="doc_id" label="doc_id" width="130" />
        <el-table-column prop="file" label="文件" min-width="260" show-overflow-tooltip />
        <el-table-column prop="pages" label="页" width="70" />
        <el-table-column prop="chunks" label="chunk" width="80" />
        <el-table-column label="manifest" width="90">
          <template #default="{ row }">{{ row.in_manifest ? '是' : '否' }}</template>
        </el-table-column>
        <el-table-column label="库内" width="80">
          <template #default="{ row }">{{ row.in_store ? '是' : '否' }}</template>
        </el-table-column>
        <el-table-column label="一致" width="80">
          <template #default="{ row }">
            <el-tag :type="row.consistent ? 'success' : 'danger'" size="small">{{ row.consistent ? '✓' : '✗' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="100">
          <template #default="{ row }">
            <el-button text size="small" @click="openChunks(row.doc_id)">chunk</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-alert
        v-if="preflight"
        class="preflight"
        type="warning"
        :closable="false"
        show-icon
        :title="`预检结果：${preflight.document_count} 篇 / ${preflight.chunk_count} chunk，预计 ${preflight.estimated_seconds}s（${preflight.mode}）`"
        :description="`重复：${preflight.duplicates.join('、') || '无'}；无文本：${preflight.empty_text.join('、') || '无'}。令牌 10 分钟内有效且仅可用一次。`"
      />

      <el-divider v-if="chunks.length" content-position="left">chunk 预览</el-divider>
      <el-table v-if="chunks.length" :data="chunks" size="small">
        <el-table-column prop="chunk_id" label="#" width="60" />
        <el-table-column prop="page" label="页" width="60" />
        <el-table-column prop="content" label="内容（截断 400 字）" min-width="400" show-overflow-tooltip />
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

.hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: #7b8b84;
}

.preflight {
  margin-top: 12px;
}
</style>
