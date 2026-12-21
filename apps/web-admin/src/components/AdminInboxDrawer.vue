<script setup lang="ts">
import { localTime } from '@cyshuhe/shared'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'

export interface AdminInboxItem {
  id: string
  group: 'todo' | 'recent'
  category: string
  category_label: string
  severity: 'high' | 'medium' | 'info'
  country_code: string
  country_name_zh: string
  title: string
  detail: string
  timestamp: string | null
  action_label: string
  action_path: string
}

interface AdminInboxPayload {
  generated_at: string
  todo_count: number
  recent_count: number
  counts: Record<string, number>
  items: AdminInboxItem[]
}

const props = defineProps<{
  modelValue: boolean
  userKey: string
}>()
const emit = defineEmits<{
  'update:modelValue': [val: boolean]
  'update:badge': [count: number]
}>()

const router = useRouter()
const loading = ref(false)
const error = ref('')
const tab = ref<'all' | 'todo' | 'recent'>('all')
const items = ref<AdminInboxItem[]>([])
const todoCount = ref(0)
const recentCount = ref(0)

const READ_STORAGE_PREFIX = 'cyshuhe.admin.inbox.read.'
const readIds = ref<Set<string>>(new Set())

function loadReadSet() {
  try {
    const raw = localStorage.getItem(READ_STORAGE_PREFIX + (props.userKey || 'admin'))
    const arr = raw ? JSON.parse(raw) : []
    readIds.value = new Set(Array.isArray(arr) ? arr.map(String) : [])
  } catch {
    readIds.value = new Set()
  }
}

function persistReadSet() {
  try {
    const trimmed = [...readIds.value].slice(-300)
    localStorage.setItem(READ_STORAGE_PREFIX + (props.userKey || 'admin'), JSON.stringify(trimmed))
  } catch {
    /* 忽略本地存储配额错误 */
  }
}

function isRead(item: AdminInboxItem): boolean {
  return item.group === 'recent' && readIds.value.has(item.id)
}

function markRecentRead(id: string) {
  if (!readIds.value.has(id)) {
    readIds.value = new Set([...readIds.value, id])
    persistReadSet()
    emitBadge()
  }
}

function markAllRecentRead() {
  const next = new Set(readIds.value)
  for (const it of items.value) {
    if (it.group === 'recent') next.add(it.id)
  }
  readIds.value = next
  persistReadSet()
  emitBadge()
}

const unreadRecentCount = computed(() =>
  items.value.filter((it) => it.group === 'recent' && !readIds.value.has(it.id)).length,
)

function emitBadge() {
  emit('update:badge', todoCount.value)
}

const visibleItems = computed(() => {
  if (tab.value === 'todo') return items.value.filter((x) => x.group === 'todo')
  if (tab.value === 'recent') return items.value.filter((x) => x.group === 'recent')
  return items.value
})

async function refresh() {
  loadReadSet()
  loading.value = true
  error.value = ''
  try {
    const res = await api.get<AdminInboxPayload>('/admin/updates/inbox')
    items.value = Array.isArray(res.items) ? res.items : []
    todoCount.value = Number(res.todo_count || 0)
    recentCount.value = Number(res.recent_count || 0)
    emitBadge()
  } catch (e) {
    error.value = (e as Error).message || '加载消息列表失败'
  } finally {
    loading.value = false
  }
}

function handleAction(item: AdminInboxItem) {
  if (item.group === 'recent') markRecentRead(item.id)
  emit('update:modelValue', false)
  void router.push(item.action_path)
}

function tagType(item: AdminInboxItem): 'danger' | 'warning' | 'info' {
  if (item.severity === 'high') return 'danger'
  if (item.severity === 'medium') return 'warning'
  return 'info'
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) void refresh()
  },
)

defineExpose({ refresh })
</script>

<template>
  <el-drawer
    :model-value="modelValue"
    title="消息与待办中心"
    size="min(560px, 94vw)"
    append-to-body
    @close="emit('update:modelValue', false)"
  >
    <div v-loading="loading" class="inbox-wrap" data-testid="admin-inbox-drawer">
      <div class="inbox-toolbar">
        <el-radio-group v-model="tab" size="small" data-testid="admin-inbox-tabs">
          <el-radio-button value="all">全部（{{ items.length }}）</el-radio-button>
          <el-radio-button value="todo">待处理（{{ todoCount }}）</el-radio-button>
          <el-radio-button value="recent">近期变动（{{ recentCount }}）</el-radio-button>
        </el-radio-group>
        <div class="inbox-toolbar-right">
          <el-button v-if="unreadRecentCount > 0" size="small" link type="primary" @click="markAllRecentRead">近期动态标为已读</el-button>
          <el-button size="small" @click="refresh">刷新</el-button>
        </div>
      </div>

      <el-alert v-if="error" type="error" :closable="false" :title="error" />

      <div v-if="!loading && !visibleItems.length" class="inbox-empty">
        <el-empty
          :description="tab === 'todo' ? '当前全部事项已处理清零，暂无待办任务' : '暂无平台消息与变动记录'"
        />
      </div>

      <div v-else class="inbox-list">
        <article
          v-for="item in visibleItems"
          :key="item.id"
          class="inbox-card"
          :class="{ 'is-todo': item.group === 'todo', 'is-read': isRead(item) }"
          :data-testid="`inbox-item-${item.category}`"
        >
          <div class="inbox-card-head">
            <div class="inbox-tags">
              <el-tag :type="tagType(item)" size="small">{{ item.category_label }}</el-tag>
              <span class="inbox-country">{{ item.country_name_zh }}</span>
            </div>
            <span class="inbox-time">{{ localTime(item.timestamp) || '近期' }}</span>
          </div>
          <h4 class="inbox-title">{{ item.title }}</h4>
          <p class="inbox-detail">{{ item.detail }}</p>
          <div class="inbox-card-foot">
            <span class="inbox-state">{{ item.group === 'todo' ? '需管理员跟进处理' : isRead(item) ? '已查阅' : '新动态' }}</span>
            <el-button size="small" type="primary" link @click="handleAction(item)">{{ item.action_label }} →</el-button>
          </div>
        </article>
      </div>
    </div>
  </el-drawer>
</template>

<style scoped>
.inbox-wrap { display: flex; flex-direction: column; gap: 14px; }
.inbox-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid #e2e8f0; }
.inbox-toolbar-right { display: flex; align-items: center; gap: 8px; }
.inbox-empty { padding: 24px 0; }
.inbox-list { display: flex; flex-direction: column; gap: 10px; }
.inbox-card { border: 1px solid #e2e8f0; border-radius: 10px; padding: 12px 14px; background: #ffffff; }
.inbox-card.is-todo { border-left: 3px solid #d97706; }
.inbox-card.is-read { opacity: 0.72; }
.inbox-card-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
.inbox-tags { display: flex; align-items: center; gap: 8px; }
.inbox-country { font-size: 13px; color: #475569; font-weight: 600; }
.inbox-time { font-size: 13px; color: #64748b; }
.inbox-title { margin: 0 0 6px; font-size: 14px; font-weight: 600; color: #111827; line-height: 1.5; }
.inbox-detail { margin: 0 0 8px; font-size: 13px; color: #475569; line-height: 1.65; }
.inbox-card-foot { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.inbox-state { font-size: 13px; color: #64748b; }
</style>
