<script setup lang="ts">
import { useRouter } from 'vue-router'

import BrandMark from '@/components/brand/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'

const auth = useAuthStore()
const chat = useChatStore()
const router = useRouter()

interface Capability {
  title: string
  desc: string
  items: string[]
}

const ADMIN: Capability[] = [
  { title: '运行环境管理', desc: '依赖、预热与版本', items: ['健康矩阵', '预热进度', '进程与版本'] },
  { title: '大健康知识维护', desc: '图谱与问答映射', items: ['关系映射', '只读预览', '抽样验证'] },
  { title: '医学资料管理', desc: '入库与版本', items: ['PDF 上传', '去重入库', 'kb_version'] },
  { title: '系统配置管理', desc: '脱敏与白名单', items: ['配置快照', '可编辑项', '变更审计'] },
  { title: '运行异常处理', desc: '日志与告警', items: ['错误流水', '降级命中', '告警标记'] },
]

const MAINTAINER: Capability[] = [
  { title: '系统功能维护', desc: '能力开关与回归', items: ['多路召回', '评测跑批', '回归对比'] },
  { title: '问答能力扩展', desc: '意图与提示词', items: ['意图草案', 'Prompt 版本', '子图检索'] },
  { title: '大健康知识维护', desc: '与管理员共用', items: ['知识校验', '资料校对'] },
  { title: '问题排查', desc: '全链路追踪', items: ['request_id 检索', '会话回放', '错误归类'] },
  { title: '系统版本迭代', desc: '发布与记录', items: ['变更记录', '版本标记', '回滚预案'] },
]

function logout(): void {
  chat.resetAll()
  auth.logout()
  void router.push('/login')
}
</script>

<template>
  <div class="admin-page">
    <header class="admin-head">
      <div class="brand">
        <BrandMark :size="32" />
        <div class="brand-text">
          <strong>杏林大健康 · 管理后台</strong>
          <span>系统管理员视图</span>
        </div>
      </div>
      <div class="head-actions">
        <button class="link-btn" type="button" @click="router.push('/chat')">进入智能问答</button>
        <button class="link-btn" type="button" @click="logout">退出登录</button>
      </div>
    </header>

    <main class="admin-main">
      <div class="intro">
        <span class="tag">下一轮交付</span>
        <h1>管理后台骨架</h1>
        <p>
          本轮仅交付员工问答端。管理后台已按需求预留信息架构：系统管理员负责运行环境、知识、资料、
          配置与异常；系统维护人员负责功能维护、能力扩展、知识维护、问题排查与版本迭代。
          双方共享「大健康知识维护」，管理员额外拥有配置写入与告警配置权限。
        </p>
      </div>

      <section class="grid">
        <article v-for="item in ADMIN" :key="item.title" class="card">
          <div class="card-head">
            <h3>{{ item.title }}</h3>
            <span class="role admin">管理员</span>
          </div>
          <p class="card-desc">{{ item.desc }}</p>
          <ul>
            <li v-for="entry in item.items" :key="entry">{{ entry }}</li>
          </ul>
        </article>
      </section>

      <h2 class="section-title">系统维护人员权限</h2>
      <section class="grid">
        <article v-for="item in MAINTAINER" :key="item.title" class="card">
          <div class="card-head">
            <h3>{{ item.title }}</h3>
            <span class="role maintainer">维护人员</span>
          </div>
          <p class="card-desc">{{ item.desc }}</p>
          <ul>
            <li v-for="entry in item.items" :key="entry">{{ entry }}</li>
          </ul>
        </article>
      </section>

      <div class="next">
        <h3>下一轮需要补齐的后端接口</h3>
        <code>POST /auth/login · GET /auth/me · GET /admin/health/history</code>
        <code>POST /admin/documents/upload · GET /admin/tasks/:id</code>
        <code>GET /admin/graph/schema · GET|PUT /admin/config · GET /admin/errors</code>
        <p>后端补齐前，管理后台用 Mock 适配器驱动，不影响员工端联调。</p>
      </div>
    </main>
  </div>
</template>

<style scoped>
.admin-page {
  min-height: 100vh;
  background: var(--bg-app);
}

.admin-head {
  height: var(--topbar-h);
  background: #fff;
  border-bottom: 1px solid var(--line-200);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.3;
}

.brand-text strong {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
}

.brand-text span {
  font-size: 11px;
  color: var(--ink-400);
}

.head-actions {
  display: flex;
  gap: 8px;
}

.link-btn {
  border: 1px solid var(--line-200);
  background: #fff;
  border-radius: 8px;
  padding: 6px 12px;
  font-size: 12px;
  color: var(--ink-500);
  transition: all 0.16s ease;
}

.link-btn:hover {
  border-color: var(--brand-300);
  color: var(--brand-700);
  background: var(--brand-50);
}

.admin-main {
  max-width: 1080px;
  margin: 0 auto;
  padding: 40px 24px 64px;
}

.intro {
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: var(--radius-lg);
  padding: 28px 30px;
  box-shadow: var(--shadow-sm);
}

.tag {
  display: inline-block;
  font-size: 11px;
  color: var(--warn-700);
  background: var(--warn-100);
  border: 1px solid var(--warn-300);
  border-radius: 999px;
  padding: 2px 10px;
  margin-bottom: 14px;
}

.intro h1 {
  margin: 0 0 10px;
  font-size: 22px;
  font-weight: 600;
  color: var(--ink-900);
}

.intro p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.85;
  color: var(--ink-500);
  max-width: 780px;
}

.grid {
  margin-top: 18px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(248px, 1fr));
  gap: 14px;
}

.card {
  background: #fff;
  border: 1px solid var(--line-200);
  border-radius: var(--radius-md);
  padding: 18px;
  transition: all 0.16s ease;
}

.card:hover {
  border-color: var(--brand-200);
  box-shadow: var(--shadow-sm);
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.card-head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink-900);
}

.role {
  font-size: 10px;
  padding: 2px 7px;
  border-radius: 5px;
  white-space: nowrap;
}

.role.admin {
  color: var(--brand-700);
  background: var(--brand-100);
  border: 1px solid var(--brand-200);
}

.role.maintainer {
  color: var(--ink-500);
  background: #f3f5f5;
  border: 1px solid var(--line-200);
}

.card-desc {
  margin: 6px 0 10px;
  font-size: 11.5px;
  color: var(--ink-400);
}

.card ul {
  margin: 0;
  padding-left: 15px;
  font-size: 11.5px;
  line-height: 1.9;
  color: var(--ink-500);
}

.section-title {
  margin: 34px 0 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink-900);
}

.next {
  margin-top: 32px;
  background: #fff;
  border: 1px dashed var(--line-200);
  border-radius: var(--radius-md);
  padding: 20px 22px;
}

.next h3 {
  margin: 0 0 12px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-700);
}

.next code {
  display: block;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
  color: var(--ink-500);
  padding: 4px 0;
}

.next p {
  margin: 12px 0 0;
  font-size: 11px;
  color: var(--ink-300);
}
</style>
