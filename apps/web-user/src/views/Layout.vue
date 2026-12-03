<script setup lang="ts">
import { userName } from '@cyshuhe/shared'
import { ElMessage } from 'element-plus'
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import AppIcon from '../components/AppIcon.vue'
import NotificationBell from '../components/NotificationBell.vue'
import PaperWatcher from '../components/PaperWatcher.vue'
import TermPopover from '../components/TermPopover.vue'
import { useAuth } from '../auth'

interface SelfAccountInfo {
  id: string
  email: string
  display_name: string
  role: string
  role_zh: string
  org_id: string | null
  org_name: string | null
  signup_source: string
  can_export: boolean
  is_trial?: boolean
  custom_llm_enabled?: boolean
  enterprise_doc_vault_enabled?: boolean
}

interface OrgLlmPreset {
  provider: string
  label: string
  base_url: string
  default_model: string
  hint: string
}

interface RedactionPack {
  code: string
  title: string
  mode: string
  items: string[]
}

interface OrgSettingsOut {
  org_id: string
  org_name: string
  is_trial: boolean
  can_manage: boolean
  llm: {
    enabled: boolean
    configured: boolean
    provider: string
    base_url: string
    model: string
    key_hint: string
    updated_at: string | null
    builtin_redaction_enabled: boolean
    platform_fallback_enabled: boolean
    private_endpoints_allowed: boolean
  }
  llm_presets: OrgLlmPreset[]
  redaction: {
    builtin_enabled: boolean
    custom_terms: string[]
    preset_packs: RedactionPack[]
  }
  enterprise_doc_vault_enabled: boolean
}

interface PolicyDocItem {
  id: string
  filename: string
  title: string
  category: string
  size_bytes: number
  pages: number
  chars: number
  readable: boolean
  note: string | null
  created_at: string | null
}

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const navOpen = ref(false)
const fromDocuments = computed(() => {
  const back = typeof route.query.back === 'string' ? route.query.back : ''
  if (back.startsWith('/documents')) return true
  if (back.startsWith('/admission') || back === '/forms') return false
  if (typeof route.query.task_id === 'string' && route.query.task_id && !route.query.project) return true
  return false
})
const fromAdmission = computed(() => {
  const back = typeof route.query.back === 'string' ? route.query.back : ''
  return back.startsWith('/admission') || Boolean(route.query.project)
})
const isActive = (path: string) =>
  route.path === path ||
  (path === '/documents' && (route.path === '/analysis' || (route.path.startsWith('/forms') && fromDocuments.value))) ||
  (path === '/admission' && route.path.startsWith('/forms') && !fromDocuments.value)

const breadcrumbParent = computed<{ to: string; title: string } | null>(() => {
  if (route.path.startsWith('/forms')) {
    if (fromDocuments.value) return { to: '/documents', title: '合规评估' }
    if (fromAdmission.value) {
      return isPortalTrial.value
        ? { to: '/admission?tab=library', title: '海外属地准入事项库' }
        : { to: '/admission', title: '海外属地准入' }
    }
    return null
  }
  if (route.path === '/admission' && route.query.tab === 'forms') {
    return isPortalTrial.value ? null : { to: '/admission?tab=prepare', title: '海外属地准入' }
  }
  return null
})
const breadcrumbTitle = computed(() => {
  if (route.path.startsWith('/forms')) return '法定申报表'
  if (route.path === '/admission' && route.query.tab === 'forms') return '法定申报表'
  if (route.path === '/admission' && route.query.tab === 'library') {
    return isPortalTrial.value ? '海外属地准入事项库' : '海外属地准入'
  }
  if (route.path === '/admission') return isPortalTrial.value ? '海外属地准入事项库' : '海外属地准入'
  if (route.path === '/documents') return '合规评估'
  if (route.path === '/analysis') return isPortalTrial.value ? '法规咨询助手' : '合规评估'
  return current.value?.title || '工作概览'
})
const groups = [
  {
    label: '工作空间',
    items: [
      { path: '/', title: '工作概览', icon: 'grid' },
      { path: '/knowledge', title: '法规知识库', icon: 'book' },
      { path: '/documents', title: '合规评估', icon: 'shield' },
      { path: '/admission', title: '海外属地准入', icon: 'flow' },
      { path: '/notifications', title: '更新通知', icon: 'check' },
    ],
  },
  {
    label: '帮助',
    items: [{ path: '/help', title: '使用帮助', icon: 'book' }],
  },
]
const isPortalTrial = computed(() => auth.user?.signup_source === 'portal' && auth.user?.role === 'viewer')
const navigation = computed(() =>
  isPortalTrial.value
    ? [
        {
          label: '企业试用空间',
          items: [
            { path: '/', title: '工作概览', icon: 'grid' },
            { path: '/knowledge', title: '法规知识库', icon: 'book' },
            { path: '/analysis', title: '法规咨询助手', icon: 'shield' },
            { path: '/notifications', title: '更新通知', icon: 'check' },
          ],
        },
        {
          label: '帮助',
          items: [{ path: '/help', title: '使用帮助', icon: 'book' }],
        },
      ]
    : groups,
)

function onExternalOpenOrgSettings(ev: Event) {
  const tab = (ev as CustomEvent<string>).detail
  if (tab === 'llm' || tab === 'redaction' || tab === 'vault' || tab === 'profile') {
    void openAccountSettings(tab)
  } else {
    void openAccountSettings('profile')
  }
}
onMounted(() => {
  window.addEventListener('cyshuhe-open-org-settings', onExternalOpenOrgSettings)
})
onUnmounted(() => {
  window.removeEventListener('cyshuhe-open-org-settings', onExternalOpenOrgSettings)
})
const current = computed(() =>
  navigation.value.flatMap((group) => group.items).find((item) => isActive(item.path)),
)
watch(
  () => route.path,
  () => {
    navOpen.value = false
  },
)
function logout() {
  auth.logout()
  router.replace({ name: 'login' })
}

const accountDialog = reactive({
  open: false,
  tab: 'profile' as 'profile' | 'llm' | 'redaction' | 'vault',
  loading: false,
  savingName: false,
  savingPwd: false,
  savingLlm: false,
  testingLlm: false,
  clearingLlm: false,
  savingRedaction: false,
  uploadingPolicy: false,
  info: null as SelfAccountInfo | null,
  orgSettings: null as OrgSettingsOut | null,
  policyDocs: [] as PolicyDocItem[],
  displayName: '',
  oldPassword: '',
  newPassword: '',
  confirmPassword: '',
  llmForm: {
    enabled: true,
    provider: 'deepseek',
    base_url: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
    api_key: '',
  },
  redactionBuiltin: true,
  redactionTermsText: '',
})
const policyFileInput = ref<HTMLInputElement | null>(null)

function syncOrgForms(orgCfg: OrgSettingsOut) {
  accountDialog.orgSettings = orgCfg
  accountDialog.llmForm.enabled = orgCfg.llm.configured ? orgCfg.llm.enabled : true
  accountDialog.llmForm.provider = orgCfg.llm.provider || 'deepseek'
  accountDialog.llmForm.base_url = orgCfg.llm.base_url || 'https://api.deepseek.com/v1'
  accountDialog.llmForm.model = orgCfg.llm.model || 'deepseek-chat'
  accountDialog.llmForm.api_key = ''
  accountDialog.redactionBuiltin = orgCfg.redaction.builtin_enabled
  accountDialog.redactionTermsText = (orgCfg.redaction.custom_terms || []).join('\n')
}

function onPickLlmPreset(provider: string) {
  const hit = accountDialog.orgSettings?.llm_presets.find((p) => p.provider === provider)
  if (!hit) return
  if (hit.base_url) accountDialog.llmForm.base_url = hit.base_url
  if (hit.default_model) accountDialog.llmForm.model = hit.default_model
}

function appendTemplateTerms() {
  const tpl = accountDialog.orgSettings?.redaction.preset_packs.find((p) => p.mode === 'template')
  if (!tpl) return
  const existing = new Set(
    accountDialog.redactionTermsText
      .split('\n')
      .map((x) => x.trim())
      .filter(Boolean),
  )
  for (const item of tpl.items) existing.add(item)
  accountDialog.redactionTermsText = Array.from(existing).join('\n')
  ElMessage.success('已载入车企研发与商业秘密推荐词模板，请按本企业实际代号修改后保存')
}

async function openAccountSettings(initialTab: 'profile' | 'llm' | 'redaction' | 'vault' = 'profile') {
  accountDialog.open = true
  accountDialog.tab = initialTab
  accountDialog.oldPassword = ''
  accountDialog.newPassword = ''
  accountDialog.confirmPassword = ''
  accountDialog.loading = true
  try {
    const [info, orgCfg] = await Promise.all([
      api.get<SelfAccountInfo>('/auth/account'),
      api.get<OrgSettingsOut>('/user/org-settings').catch(() => null),
    ])
    accountDialog.info = info
    accountDialog.displayName = info.display_name
    if (orgCfg) {
      syncOrgForms(orgCfg)
      if (orgCfg.enterprise_doc_vault_enabled) {
        accountDialog.policyDocs = await api.get<PolicyDocItem[]>('/user/policy-docs').catch(() => [])
      }
    }
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.loading = false
  }
}

async function testOrgLlm() {
  if (!accountDialog.llmForm.base_url.trim() || !accountDialog.llmForm.model.trim()) {
    ElMessage.warning('请先填写服务接口地址与模型名称')
    return
  }
  accountDialog.testingLlm = true
  try {
    const res = await api.post<{ ok: boolean; message: string }>('/user/org-settings/llm/test', {
      provider: accountDialog.llmForm.provider,
      base_url: accountDialog.llmForm.base_url.trim(),
      model: accountDialog.llmForm.model.trim(),
      api_key: accountDialog.llmForm.api_key.trim() || null,
    })
    ElMessage.success(res.message)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.testingLlm = false
  }
}

async function saveOrgLlm() {
  if (!accountDialog.llmForm.base_url.trim() || !accountDialog.llmForm.model.trim()) {
    ElMessage.warning('请完整填写服务接口地址与模型名称')
    return
  }
  accountDialog.savingLlm = true
  try {
    const updated = await api.put<OrgSettingsOut>('/user/org-settings/llm', {
      enabled: accountDialog.llmForm.enabled,
      provider: accountDialog.llmForm.provider,
      base_url: accountDialog.llmForm.base_url.trim(),
      model: accountDialog.llmForm.model.trim(),
      api_key: accountDialog.llmForm.api_key.trim() || null,
    })
    syncOrgForms(updated)
    ElMessage.success('本企业智能模型连接配置已加密保存')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.savingLlm = false
  }
}

async function clearOrgLlm() {
  accountDialog.clearingLlm = true
  try {
    const updated = await api.delete<OrgSettingsOut>('/user/org-settings/llm')
    syncOrgForms(updated)
    ElMessage.success('已清除本企业自定义智能模型配置')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.clearingLlm = false
  }
}

async function saveOrgRedaction() {
  const terms = accountDialog.redactionTermsText
    .split('\n')
    .map((s) => s.trim())
    .filter(Boolean)
  const bad = terms.find((t) => t.length < 2 || t.length > 200)
  if (bad) {
    ElMessage.warning(`词条「${bad}」长度须在 2 至 200 个字符之间`)
    return
  }
  accountDialog.savingRedaction = true
  try {
    const updated = await api.put<OrgSettingsOut>('/user/org-settings/redaction', {
      terms,
      builtin_redaction_enabled: accountDialog.redactionBuiltin,
    })
    syncOrgForms(updated)
    ElMessage.success('出站脱敏保护配置已保存')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.savingRedaction = false
  }
}

async function onUploadPolicyDocs(ev: Event) {
  const inputEl = ev.target as HTMLInputElement
  const files = Array.from(inputEl.files || [])
  inputEl.value = ''
  if (!files.length) return
  accountDialog.uploadingPolicy = true
  try {
    const token = sessionStorage.getItem('cyshuhe.user.token') || ''
    for (const f of files) {
      const url = `/api/user/policy-docs?filename=${encodeURIComponent(f.name)}`
      const resp = await fetch(url, {
        method: 'POST',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: f,
      })
      if (!resp.ok) {
        let msg = '制度文档上传失败'
        try {
          msg = (await resp.json()).detail || msg
        } catch {
          /* ignore */
        }
        throw new Error(`${f.name}：${msg}`)
      }
    }
    accountDialog.policyDocs = await api.get<PolicyDocItem[]>('/user/policy-docs')
    ElMessage.success('已归档至本企业制度资料库，可在法规咨询对话中一键选用对照')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.uploadingPolicy = false
  }
}

async function removePolicyDoc(doc: PolicyDocItem) {
  try {
    await api.delete(`/user/policy-docs/${doc.id}`)
    accountDialog.policyDocs = accountDialog.policyDocs.filter((x) => x.id !== doc.id)
    ElMessage.success('已从制度资料库移除')
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function saveDisplayName() {
  const clean = accountDialog.displayName.trim()
  if (!clean) {
    ElMessage.warning('请输入姓名')
    return
  }
  accountDialog.savingName = true
  try {
    const updated = await api.patch<SelfAccountInfo>('/auth/account', { display_name: clean })
    accountDialog.info = updated
    accountDialog.displayName = updated.display_name
    await auth.refreshMe()
    ElMessage.success('个人姓名已保存')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.savingName = false
  }
}

async function savePassword() {
  if (!accountDialog.oldPassword || !accountDialog.newPassword) {
    ElMessage.warning('请完整填写当前密码与新密码')
    return
  }
  if (accountDialog.newPassword.length < 12) {
    ElMessage.warning('新密码长度至少为 12 位')
    return
  }
  if (accountDialog.newPassword !== accountDialog.confirmPassword) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  accountDialog.savingPwd = true
  try {
    await api.post('/auth/password', {
      old_password: accountDialog.oldPassword,
      new_password: accountDialog.newPassword,
    })
    accountDialog.oldPassword = ''
    accountDialog.newPassword = ''
    accountDialog.confirmPassword = ''
    ElMessage.success('登录密码已修改')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    accountDialog.savingPwd = false
  }
}
</script>
<template>
  <div class="app-shell" :class="{ 'is-nav-open': navOpen }" @keydown.esc="navOpen = false">
    <a class="skip-link" href="#main-content">跳转至主要内容</a>
    <button v-if="navOpen" class="nav-scrim" aria-label="关闭导航" @click="navOpen = false" />
    <aside class="app-sidebar" aria-label="主导航">
      <RouterLink to="/" class="app-brand">
        <span class="brand-mark"
          ><svg viewBox="0 0 28 28" fill="none" aria-hidden="true">
            <path
              d="M5 9l9-5 9 5v10l-9 5-9-5V9z M5 9l9 5 9-5 M14 14v10"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linejoin="round"
            /></svg
        ></span>
        <div>
          <div class="brand-name">车研数合</div>
          <div class="brand-caption">汽车数据跨境合规</div>
        </div>
      </RouterLink>
      <nav>
        <section v-for="group in navigation" :key="group.label" class="nav-group">
          <div class="nav-group-label">{{ group.label }}</div>
          <RouterLink
            v-for="item in group.items"
            :key="item.path"
            :to="item.path"
            class="nav-link"
            :class="{ 'is-active': isActive(item.path) }"
            :aria-current="isActive(item.path) ? 'page' : undefined"
            ><AppIcon :name="item.icon" /><span>{{ item.title }}</span></RouterLink
          >
        </section>
      </nav>
      <div class="sidebar-footer"><strong>用户工作台</strong>汽车数据跨境合规平台</div>
    </aside>
    <div class="app-body">
      <header class="app-topbar">
        <div class="topbar-context">
          <button
            class="mobile-nav-button"
            :aria-expanded="navOpen"
            aria-label="展开导航"
            @click="navOpen = !navOpen"
          >
            <AppIcon name="menu" /></button
          ><RouterLink
            v-if="route.path !== '/'"
            to="/"
            class="topbar-back"
            aria-label="返回工作概览"
            data-testid="back-to-overview"
            ><AppIcon name="arrow-left" /><span class="topbar-back__full">返回工作概览</span><span class="topbar-back__short">概览</span></RouterLink
          ><RouterLink v-if="route.path !== '/'" to="/" class="topbar-crumb-home">用户工作台</RouterLink
          ><span v-else>用户工作台</span><span class="topbar-divider">/</span
          ><template v-if="breadcrumbParent"
            ><RouterLink :to="breadcrumbParent.to" class="topbar-crumb-home">{{ breadcrumbParent.title }}</RouterLink
            ><span class="topbar-divider">/</span></template
          ><strong>{{ breadcrumbTitle }}</strong>
        </div>
        <div class="topbar-account" v-if="auth.user">
          <NotificationBell />
          <PaperWatcher />
          <el-tooltip
            v-if="auth.user.role === 'viewer'"
            :content="
              auth.user.signup_source === 'portal' && auth.user.role === 'viewer'
                ? '企业试用账号，可查阅法规知识库、标准目录、国别简报与咨询助手'
                : auth.user.can_export
                  ? '可只读查看并下载本单位项目文件，不能新建或修改'
                  : '可只读查看本单位项目，不能新建、修改或下载文件'
            "
            placement="bottom"
            ><span class="viewer-tag" data-testid="viewer-tag">只读账号</span></el-tooltip
          ><el-dropdown trigger="click"
            ><button type="button" class="account-pill" aria-label="账号操作" data-testid="account-menu-trigger"
              ><AppIcon name="user" class="account-pill__icon" /><span class="account-pill__name">{{ userName(auth.user) }}</span><AppIcon name="chevron-down" class="account-pill__chevron" /></button
            ><template #dropdown
              ><el-dropdown-menu
                ><el-dropdown-item data-testid="open-account-settings" @click="openAccountSettings('profile')"
                  ><AppIcon name="users" />账号与企业设置</el-dropdown-item
                ><el-dropdown-item v-if="auth.user.role === 'member'" data-testid="open-org-llm-settings" @click="openAccountSettings('llm')"
                  ><AppIcon name="shield" />本企业模型接口配置</el-dropdown-item
                ><el-dropdown-item divided data-testid="logout-btn" @click="logout"
                  ><AppIcon name="logout" />退出登录</el-dropdown-item
                ></el-dropdown-menu
              ></template
            ></el-dropdown
          >
        </div>
      </header>
      <main id="main-content" class="app-content" tabindex="-1">
        <RouterView v-slot="{ Component }"
          ><div :key="route.path" class="app-page">
            <component :is="Component" /></div
        ></RouterView>
      </main>
    </div>

    <el-dialog v-model="accountDialog.open" title="账号与企业设置" width="min(680px, 95vw)" destroy-on-close>
      <div v-loading="accountDialog.loading" class="acct-dialog" data-testid="account-settings-dialog">
        <div v-if="accountDialog.info" class="acct-summary">
          <div class="acct-row"><span>登录邮箱</span><strong>{{ accountDialog.info.email }}</strong></div>
          <div class="acct-row"><span>所属企业</span><strong>{{ accountDialog.info.org_name || '未绑定单位' }}</strong></div>
          <div class="acct-row">
            <span>账号角色</span>
            <strong>{{ accountDialog.info.role_zh }}</strong>
          </div>
          <div class="acct-row">
            <span>文书导出权限</span>
            <span>{{ accountDialog.info.can_export ? '已开启' : '未开启' }}</span>
          </div>
          <div v-if="accountDialog.orgSettings" class="acct-row">
            <span>企业智能模型连接</span>
            <strong>{{ accountDialog.orgSettings.llm.enabled ? `已启用本企业自有接口（${accountDialog.orgSettings.llm.model}）` : '使用平台默认服务' }}</strong>
          </div>
          <p v-if="accountDialog.info.role === 'viewer'" class="acct-upgrade-note">
            <template v-if="accountDialog.info.is_trial ?? accountDialog.info.signup_source === 'portal'">
              当前为企业试用账号，可查阅法规知识库、标准目录、国家简报与咨询助手；如需办理企业合规评估出报告与正式文书导出，请联系管理员开通企业用户权限。
            </template>
            <template v-else-if="accountDialog.info.can_export">
              当前账号为普通查看者（已开启文件下载权限），可只读查阅并下载本单位合规评估与属地准入材料，也可查阅法规知识库、标准目录并在咨询助手发起个人私密问答；如需新建或修改项目，请联系超级管理员开通企业用户权限。
            </template>
            <template v-else>
              当前账号为普通查看者（未开启文件下载权限），可只读查阅本单位合规评估与属地准入材料（不可下载正式文件），也可查阅法规知识库、标准目录并在咨询助手发起个人私密问答；如需开启文件下载或开通企业用户权限，请联系超级管理员办理。
            </template>
          </p>
        </div>

        <el-tabs v-model="accountDialog.tab" class="acct-tabs">
          <el-tab-pane label="个人资料与密码" name="profile">
            <section class="acct-section">
              <h3>个人资料</h3>
              <el-form label-position="top" @submit.prevent="saveDisplayName">
                <el-form-item label="姓名">
                  <div class="acct-inline">
                    <el-input v-model="accountDialog.displayName" maxlength="100" data-testid="account-display-name" />
                    <el-button :loading="accountDialog.savingName" data-testid="account-save-name" @click="saveDisplayName">保存姓名</el-button>
                  </div>
                </el-form-item>
              </el-form>
            </section>

            <section class="acct-section" style="margin-top: 16px">
              <h3>修改登录密码</h3>
              <el-form label-position="top" @submit.prevent="savePassword">
                <el-form-item label="当前密码">
                  <el-input v-model="accountDialog.oldPassword" type="password" show-password autocomplete="current-password" data-testid="account-old-password" />
                </el-form-item>
                <el-form-item label="新密码（至少 12 位）">
                  <el-input v-model="accountDialog.newPassword" type="password" show-password autocomplete="new-password" data-testid="account-new-password" />
                </el-form-item>
                <el-form-item label="确认新密码">
                  <el-input v-model="accountDialog.confirmPassword" type="password" show-password autocomplete="new-password" data-testid="account-confirm-password" />
                </el-form-item>
                <div class="acct-actions">
                  <el-button @click="accountDialog.open = false">关闭</el-button>
                  <el-button type="primary" :loading="accountDialog.savingPwd" data-testid="account-save-password" @click="savePassword">更新密码</el-button>
                </div>
              </el-form>
            </section>
          </el-tab-pane>

          <el-tab-pane v-if="accountDialog.orgSettings" label="本企业模型接口" name="llm">
            <p class="acct-pane-note">
              配置后，本企业在工作台发起的<strong>合规评估报告生成、17 语种报告输出、智能辅助填报与法规咨询问答</strong>将调用贵司自有模型接口（密钥静态加密存储）；平台后台的法规采集、条文精译与知识图谱维护归属管理端自有资源，与企业接口物理隔离、互不串用。
            </p>
            <template v-if="accountDialog.orgSettings.can_manage">
              <el-form label-position="top" @submit.prevent="saveOrgLlm">
                <el-form-item label="启用本企业自定义智能模型服务">
                  <el-switch v-model="accountDialog.llmForm.enabled" data-testid="org-llm-enabled" />
                  <span style="margin-left: 10px; font-size: 13px; color: #475569">
                    {{ accountDialog.orgSettings.llm.configured ? `已配置密钥（${accountDialog.orgSettings.llm.key_hint}）` : '尚未保存企业自有密钥' }}
                  </span>
                </el-form-item>
                <el-form-item label="兼容服务预设">
                  <el-select v-model="accountDialog.llmForm.provider" style="width: 100%" data-testid="org-llm-provider" @change="onPickLlmPreset">
                    <el-option v-for="p in accountDialog.orgSettings.llm_presets" :key="p.provider" :label="p.label" :value="p.provider" />
                  </el-select>
                </el-form-item>
                <el-form-item label="模型服务接口地址（基础路径，不含 /chat/completions）">
                  <el-input v-model="accountDialog.llmForm.base_url" placeholder="例如：https://api.deepseek.com/v1" data-testid="org-llm-base-url" />
                </el-form-item>
                <el-form-item label="模型名称或接入点标识">
                  <el-input v-model="accountDialog.llmForm.model" placeholder="例如：deepseek-chat 或 qwen-plus" data-testid="org-llm-model" />
                </el-form-item>
                <el-form-item :label="accountDialog.orgSettings.llm.configured ? `访问密钥（留空则保留已存密钥 ${accountDialog.orgSettings.llm.key_hint}）` : '访问密钥'">
                  <el-input v-model="accountDialog.llmForm.api_key" type="password" show-password autocomplete="new-password" placeholder="请输入企业自有模型服务访问密钥" data-testid="org-llm-api-key" />
                </el-form-item>
                <div class="acct-actions">
                  <el-button v-if="accountDialog.orgSettings.llm.configured" type="danger" plain :loading="accountDialog.clearingLlm" data-testid="org-llm-clear" @click="clearOrgLlm">清除配置</el-button>
                  <el-button :loading="accountDialog.testingLlm" data-testid="org-llm-test" @click="testOrgLlm">一键测试连接</el-button>
                  <el-button type="primary" :loading="accountDialog.savingLlm" data-testid="org-llm-save" @click="saveOrgLlm">保存企业模型配置</el-button>
                </div>
              </el-form>
            </template>
            <div v-else class="acct-readonly-box">
              当前账号为只读查看权限。本企业自有智能模型状态：<strong>{{ accountDialog.llmForm.enabled ? `已启用（${accountDialog.llmForm.model}）` : '未启用（使用平台默认服务）' }}</strong>。如需修改请联系本企业编辑者账号配置。
            </div>
          </el-tab-pane>

          <el-tab-pane v-if="accountDialog.orgSettings" label="出站脱敏词库" name="redaction">
            <p class="acct-pane-note">
              向外部模型发送请求前，平台自动将敏感内容替换为随机占位符并在返回后本地还原。<strong>系统已内置现成的《汽车行业合规脱敏规则与默认词库》</strong>，开箱即用，企业可在此基础上增补内部代号。
            </p>
            <div class="pack-list">
              <div v-for="pk in accountDialog.orgSettings.redaction.preset_packs" :key="pk.code" class="pack-card">
                <div class="pack-head">
                  <strong>{{ pk.title }}</strong>
                  <span v-if="pk.mode === 'always_on'" class="pack-badge">系统常驻开启</span>
                  <el-switch v-else-if="pk.mode === 'default_on'" v-model="accountDialog.redactionBuiltin" :disabled="!accountDialog.orgSettings.can_manage" data-testid="org-builtin-redaction-switch" />
                  <el-button v-else-if="pk.mode === 'template' && accountDialog.orgSettings.can_manage" size="small" data-testid="org-load-redaction-template" @click="appendTemplateTerms">一键载入推荐词模板</el-button>
                </div>
                <div class="pack-items">{{ pk.items.join(' · ') }}</div>
              </div>
            </div>
            <el-form label-position="top" style="margin-top: 12px" @submit.prevent="saveOrgRedaction">
              <el-form-item label="本企业补充保护专有名词（每行一项，如内部车型代号、项目名称）">
                <el-input v-model="accountDialog.redactionTermsText" type="textarea" :rows="4" :disabled="!accountDialog.orgSettings.can_manage" placeholder="每行输入一项需出站脱敏保护的专有名词" data-testid="org-redaction-terms-input" />
              </el-form-item>
              <div v-if="accountDialog.orgSettings.can_manage" class="acct-actions">
                <el-button type="primary" :loading="accountDialog.savingRedaction" data-testid="org-redaction-save" @click="saveOrgRedaction">保存脱敏保护配置</el-button>
              </div>
            </el-form>
          </el-tab-pane>

          <el-tab-pane v-if="accountDialog.orgSettings?.enterprise_doc_vault_enabled" label="企业制度资料库" name="vault">
            <p class="acct-pane-note">
              归档本企业现行《数据安全管理制度》《数据出境管理办法》等内部文件，在法规咨询助手开展各国合规差距对标时可一键选用，无需每次重复上传（本租户物理隔离存储）。
            </p>
            <div v-if="accountDialog.orgSettings.can_manage" style="margin-bottom: 12px">
              <input ref="policyFileInput" type="file" multiple accept=".pdf,.docx,.txt,.md" hidden @change="onUploadPolicyDocs" />
              <el-button type="primary" plain size="small" :loading="accountDialog.uploadingPolicy" data-testid="vault-upload-btn" @click="policyFileInput?.click()">+ 上传归档企业制度文档</el-button>
            </div>
            <el-table v-if="accountDialog.policyDocs.length" :data="accountDialog.policyDocs" size="small" border data-testid="vault-docs-table">
              <el-table-column prop="filename" label="制度文件名" min-width="220" />
              <el-table-column label="规模" width="130">
                <template #default="{ row }">{{ row.pages }} 页 · {{ row.chars }} 字</template>
              </el-table-column>
              <el-table-column v-if="accountDialog.orgSettings.can_manage" label="操作" width="90">
                <template #default="{ row }">
                  <el-button link type="danger" size="small" @click="removePolicyDoc(row)">移除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <p v-else class="acct-readonly-box">当前暂未归档企业制度文档。</p>
          </el-tab-pane>
        </el-tabs>
      </div>
    </el-dialog>
    <TermPopover />
  </div>
</template>
<style scoped>
.skip-link {
  position: fixed;
  left: 250px;
  top: -60px;
  z-index: 120;
  padding: 10px 18px;
  background: white;
  border: 2px solid var(--cy-blue);
  border-radius: 8px;
}
.skip-link:focus {
  top: 10px;
}
@media (max-width: 800px) {
  .app-shell.is-nav-open .app-sidebar {
    z-index: 110;
  }
  .nav-scrim {
    z-index: 100;
  }
}
.viewer-tag { margin-left: 8px; font-size: 13px; padding: 2px 8px; border-radius: 10px; color: #475569; background: #f1f5f9; cursor: default; }
.acct-dialog { display: flex; flex-direction: column; gap: 16px; padding-bottom: 8px; }
.acct-summary { padding: 12px 16px; background: #f8fafc; border: 1px solid var(--cy-line); border-radius: 8px; display: flex; flex-direction: column; gap: 8px; }
.acct-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; font-size: 14px; color: #4b5e6c; }
.acct-row strong { color: #20323f; font-weight: 600; }
.acct-upgrade-note { margin: 4px 0 0; padding-top: 8px; border-top: 1px solid var(--cy-line); font-size: 13px; line-height: 1.6; color: #4b5e6c; }
.acct-section h3 { margin: 0 0 12px; font-size: 15px; font-weight: 600; color: #20323f; }
.acct-inline { display: flex; gap: 8px; width: 100%; }
.acct-actions { display: flex; justify-content: flex-end; gap: 8px; padding: 10px 0 8px; flex-wrap: wrap; }
.acct-pane-note { margin: 0 0 14px; font-size: 13px; line-height: 1.65; color: #475569; background: #f8fafc; border: 1px solid var(--cy-line); border-radius: 6px; padding: 10px 12px; }
.acct-readonly-box { padding: 12px; font-size: 13px; line-height: 1.6; color: #475569; background: #f8fafc; border: 1px solid var(--cy-line); border-radius: 6px; }
.pack-list { display: flex; flex-direction: column; gap: 8px; }
.pack-card { padding: 10px 12px; border: 1px solid var(--cy-line); border-radius: 6px; background: #fff; }
.pack-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 14px; color: #0f172a; margin-bottom: 4px; }
.pack-badge { font-size: 13px; color: #475569; }
.pack-items { font-size: 13px; line-height: 1.6; color: #4b5e6c; }
</style>
