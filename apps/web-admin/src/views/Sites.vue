<script setup lang="ts">
// 网址里百分号编码的阿拉伯文等解码后显示，用户能读懂；链接本身不变
const readableUrl = (u: string) => { try { return decodeURI(u) } catch { return u } }
import {
  DOC_TYPE_LABEL,
  formatDocTypeZh,
  RUN_STATUS_LABEL,
  STRATEGY_LABEL,
  type CountryCoverageRow,
  type CoverageMatrixOut,
  type DomainCoverageCell,
  type ProbePreviewOut,
  type RegulatoryDomain,
  type RunOut,
  type SiteOut,
  type SmartApplyOut,
  type SmartDiscoverOut,
  type SmartSourceCandidate,
  localTime,
} from '@cyshuhe/shared'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { COUNTRY_NAMES } from '@cyshuhe/shared/src/regulationDirectory'

const route = useRoute()
const router = useRouter()
const sites = ref<SiteOut[]>([])
const knownSiteCountries = ref<string[]>([])
const country = ref(String(route.query.country || route.query.country_code || '').trim())
const onlyAttention = ref(route.query.attention === '1')
watch(() => route.query.attention, (v) => { onlyAttention.value = v === '1' })
watch(
  () => [route.query.country, route.query.country_code],
  ([c1, c2]) => {
    const next = String(c1 || c2 || '').trim()
    if (next !== country.value) {
      country.value = next
      void load()
    }
  },
)
const attentionCount = computed(() => sites.value.filter((s) => s.enabled && !!s.attention).length)
const manualModeCount = computed(() => sites.value.filter((s) => s.enabled && !!s.manual_check_mode).length)
const directModeCount = computed(() => sites.value.filter((s) => s.enabled && !s.manual_check_mode).length)
const manualDueCount = computed(() => sites.value.filter((s) => s.enabled && !!s.manual_check_mode && !!s.manual_due).length)
const filteredSites = computed(() =>
  onlyAttention.value ? sites.value.filter((s) => s.enabled && !!s.attention) : sites.value,
)
const siteCountryOptions = computed(() => {
  const codes = new Set<string>(knownSiteCountries.value)
  for (const s of sites.value) {
    if (s.country_code) codes.add(s.country_code)
  }
  if (country.value) codes.add(country.value)
  return [...codes]
    .sort((a, b) => a.localeCompare(b))
    .map((code) => ({ code, name: COUNTRY_NAMES[code] || code }))
})
// 第 7.5 项二轮：站点多（上百个），分页显示，每页 30 个；表头固定
const sitePage = ref(1)
const SITE_PAGE = 30
const pagedSites = computed(() => filteredSites.value.slice((sitePage.value - 1) * SITE_PAGE, sitePage.value * SITE_PAGE))
watch([sites, onlyAttention], () => { sitePage.value = 1 })
const scope = ref<'monitor' | 'coverage' | 'imports'>('monitor')
const loading = ref(false)

// ---- 四大板块覆盖矩阵 ----
const DOMAIN_OPTIONS: Array<{ code: RegulatoryDomain; label: string; short: string }> = [
  { code: 'personal_data', label: '个人数据保护与跨境传输', short: '个人数据' },
  { code: 'cybersecurity', label: '网络安全与关键信息基础设施', short: '网络安全' },
  { code: 'telecom', label: '车联网通信与无线电设备', short: '电信频谱' },
  { code: 'vehicle', label: '车辆准入、自动驾驶与道路交通', short: '道路交通' },
]

const LANGUAGE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'en', label: '英语' },
  { value: 'zh', label: '中文' },
  { value: 'ar', label: '阿拉伯语' },
  { value: 'fr', label: '法语' },
  { value: 'de', label: '德语' },
  { value: 'es', label: '西班牙语' },
  { value: 'pt', label: '葡萄牙语' },
  { value: 'ru', label: '俄语' },
  { value: 'tr', label: '土耳其语' },
  { value: 'th', label: '泰语' },
  { value: 'ja', label: '日语' },
  { value: 'ko', label: '韩语' },
  { value: 'it', label: '意大利语' },
  { value: 'nl', label: '荷兰语' },
  { value: 'pl', label: '波兰语' },
  { value: 'sv', label: '瑞典语' },
  { value: 'vi', label: '越南语' },
  { value: 'id', label: '印尼语' },
  { value: 'ms', label: '马来语' },
  { value: 'he', label: '希伯来语' },
  { value: 'ur', label: '乌尔都语' },
]

const coverageMatrix = ref<CoverageMatrixOut>({
  total_countries: 0,
  fully_covered_countries: 0,
  gap_countries: 0,
  rows: [],
})
const coverageLoading = ref(false)
const onlyGapCountries = ref(false)
const filteredCoverageRows = computed(() => {
  let rows = coverageMatrix.value.rows
  const cleanCountry = (country.value || '').trim().toUpperCase()
  if (cleanCountry) {
    rows = rows.filter((r) => r.country_code === cleanCountry)
  }
  if (onlyGapCountries.value) {
    rows = rows.filter((r) => r.missing_domains.length > 0 || Object.values(r.domains).some((c) => c.status !== 'covered'))
  }
  return rows
})

function coverageCellMeta(cell: DomainCoverageCell): { label: string; type: 'success' | 'warning' | 'info' | 'danger' } {
  if (cell.status === 'covered') return { label: `已覆盖 · ${cell.doc_count}法/${cell.site_count}站`, type: 'success' }
  if (cell.status === 'docs_only') return { label: `有法缺专站 · ${cell.doc_count}法`, type: 'warning' }
  if (cell.status === 'site_only') return { label: `已建站待收录 · ${cell.site_count}站`, type: 'info' }
  return { label: '缺失', type: 'danger' }
}

async function loadCoverageMatrix() {
  coverageLoading.value = true
  try {
    coverageMatrix.value = await api.get<CoverageMatrixOut>('/admin/sites/coverage-matrix')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    coverageLoading.value = false
  }
}

const fmt = (s: string | null | undefined) => localTime(s || null) || '—'
const cleanRunMsg = (m: string | null | undefined) => {
  if (!m) return '—'
  return m
    .replace(/robots\.txt/gi, '站点访问声明')
    .replace(/[A-Za-z]+Error:/g, '连接异常：')
}

function importFileLabel(row: SiteOut): string {
  if (row.sample_titles?.length && row.sample_titles[0]) return row.sample_titles[0]
  const raw = readableUrl(row.entry_url || '')
  const seg = raw.split(/[?#]/)[0].split('/').filter(Boolean).pop() || ''
  if (seg && /\.[a-z0-9]{2,5}$/i.test(seg)) return `官方发布原件（${seg}）`
  if (seg && seg.length <= 48 && !/^index|^view|^get/i.test(seg)) return `官方发布页面（${seg}）`
  return '已核验归档原件（详见原始链接）'
}

function siteDocTypesLabel(row: SiteOut): string {
  const types = (row.doc_types && row.doc_types.length ? row.doc_types : [row.document_type])
    .map((t) => String(t || '').trim().toUpperCase())
    .filter((t) => t && t !== 'OTHER')
  if (!types.length) return row.document_count > 0 ? '综合法规与指南' : '官方法规目录'
  return [...new Set(types.map((t) => formatDocTypeZh(t, '官方法规')))].join('、')
}

function siteVerifyStatus(row: SiteOut): { label: string; type: 'success' | 'warning' | 'danger' | 'info' } {
  if (row.terms_status === 'rejected') return { label: '来源已停用', type: 'danger' }
  if (row.manual_check_mode && row.manual_due) return { label: '人工核查到期', type: 'warning' }
  if (row.attention) return { label: '需人工处理', type: 'warning' }
  if (!row.enabled) return { label: '已暂停定期检查', type: 'info' }
  if (row.manual_check_mode) return { label: '30天人工核查', type: 'info' }
  if (row.terms_status === 'approved' || row.document_count > 0) {
    return { label: '自动巡检正常', type: 'success' }
  }
  return { label: '新增来源待确认', type: 'warning' }
}

async function confirmManualCheck(site: SiteOut, enableManual = true) {
  try {
    await api.post(`/admin/sites/${site.id}/manual-check`, {
      enabled_manual_mode: enableManual,
      interval_days: 30,
    })
    ElMessage.success(
      enableManual
        ? '已确认完成本次人工核查，满 30 天后系统将自动提醒复查'
        : '已恢复该站点为后台自动巡检模式',
    )
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function toggleEnabled(site: SiteOut) {
  try {
    await api.patch(`/admin/sites/${site.id}`, { enabled: !site.enabled })
    ElMessage.success(site.enabled ? '已暂停该站点定期自动检查' : '已恢复该站点定期自动检查')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function triggerRunNow(site: SiteOut) {
  try {
    await api.post(`/admin/sites/${site.id}/run`, {})
    ElMessage.success('已加入立即检查队列，后台完成后自动刷新状态')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function confirmSiteTerms(site: SiteOut) {
  try {
    await api.post(`/admin/sites/${site.id}/terms`, {
      status: 'approved',
      approval_scope: 'production',
      note: '管理员确认官方公开法规门户使用条款，允许定期监测与单次检查',
    })
    ElMessage.success('已确认该官方站点使用条款，现可执行立即检查或定期监测')
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

async function load() {
  if (scope.value === 'coverage') {
    await loadCoverageMatrix()
    return
  }
  loading.value = true
  try {
    const cleanCountry = (country.value || '').trim()
    const params = new URLSearchParams({ scope: scope.value })
    if (cleanCountry) params.set('country_code', cleanCountry)
    const [list, allForScope] = await Promise.all([
      api.get<SiteOut[]>(`/admin/sites?${params.toString()}`),
      cleanCountry && !knownSiteCountries.value.length
        ? api.get<SiteOut[]>(`/admin/sites?scope=${scope.value}`).catch(() => [] as SiteOut[])
        : Promise.resolve([] as SiteOut[]),
    ])
    sites.value = list
    const sourceForCountries = cleanCountry ? allForScope : list
    if (sourceForCountries.length) {
      knownSiteCountries.value = [...new Set(sourceForCountries.map((s) => s.country_code).filter(Boolean))]
    }
  } finally {
    loading.value = false
  }
}

function goDocuments(site: SiteOut) {
  router.push({
    name: 'documents',
    query: {
      site_id: site.id,
      publisher: site.publisher,
      country_code: site.country_code,
      status: 'in_force',
    },
  })
}

// ---- 新增站点（手动兜底渠道） ----
const createDialog = ref(false)
const manualProbeLoading = ref(false)
const manualProbeResult = ref<ProbePreviewOut | null>(null)
const form = reactive({
  country_code: '',
  publisher: '',
  language: 'en',
  document_type: 'GUIDANCE',
  entry_url: '',
  strategy: 'INDEX_PAGE',
  keywords: '',
  extensions: '.pdf',
  link_selector: 'a[href]',
  allow_extensionless_html: false,
  regulatory_domains: [] as RegulatoryDomain[],
  manual_check_mode: false,
  interval_hours: 168,
  terms_url: '',
})

const split = (s: string) =>
  s
    .split(/[,，\n]+/)
    .map((x) => x.trim())
    .filter(Boolean)

function openManualCreate(presetCountry = '') {
  manualProbeResult.value = null
  if (presetCountry) form.country_code = presetCountry.toUpperCase()
  createDialog.value = true
}

async function probeManualForm() {
  if (!form.entry_url.trim()) {
    ElMessage.warning('请先填写入口地址再执行探测与试采预览')
    return
  }
  manualProbeLoading.value = true
  try {
    const res = await api.post<ProbePreviewOut>('/admin/sites/probe-preview', {
      entry_url: form.entry_url.trim(),
      strategy: form.strategy,
      auto_suggest: true,
      config: {
        keywords: split(form.keywords),
        extensions: split(form.extensions).length ? split(form.extensions) : ['.pdf'],
        link_selector: form.link_selector.trim() || 'a[href]',
        allow_extensionless_html: form.allow_extensionless_html,
        regulatory_domains: form.regulatory_domains,
      },
    })
    manualProbeResult.value = res
    form.strategy = res.recommended_strategy
    form.manual_check_mode = res.recommended_manual_mode
    if (res.suggested_config?.extensions?.length) {
      form.extensions = res.suggested_config.extensions.join(', ')
    }
    if (res.suggested_config?.link_selector) {
      form.link_selector = res.suggested_config.link_selector
    }
    form.allow_extensionless_html = Boolean(res.suggested_config?.allow_extensionless_html)
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    manualProbeLoading.value = false
  }
}

async function create() {
  try {
    const exts = split(form.extensions)
    const created = await api.post<SiteOut>('/admin/sites', {
      country_code: form.country_code.trim().toUpperCase(),
      publisher: form.publisher.trim(),
      language: form.language.trim(),
      document_type: form.document_type,
      entry_url: form.entry_url.trim(),
      strategy: form.strategy,
      interval_hours: form.interval_hours,
      terms_url: form.terms_url.trim() || null,
      config: {
        keywords: split(form.keywords),
        extensions: exts.length ? exts : ['.pdf'],
        link_selector: form.link_selector.trim() || 'a[href]',
        allow_extensionless_html: form.allow_extensionless_html,
        regulatory_domains: form.regulatory_domains,
        manual_check_mode: form.manual_check_mode,
      },
    })
    if (created?.id) {
      await api.post(`/admin/sites/${created.id}/terms`, {
        status: 'approved',
        approval_scope: 'production',
        note: '管理员手动登记官方公开法规发布门户并确认使用条款',
      })
      if (form.manual_check_mode) {
        await api.post(`/admin/sites/${created.id}/manual-check`, {
          enabled_manual_mode: true,
          interval_days: 30,
          note: '手动登记设为每 30 天人工定期核查',
        })
      } else {
        await api.patch(`/admin/sites/${created.id}`, { enabled: true })
      }
    }
    ElMessage.success(form.manual_check_mode ? '已新增官方站点并设为 30 天人工定期核查' : '已新增官方站点并启用定期自动检查')
    createDialog.value = false
    await load()
  } catch (e) {
    ElMessage.error((e as Error).message)
  }
}

// ---- 智能发现官方来源与配置向导（按需触发） ----
interface EditableDiscoverCandidate extends SmartSourceCandidate {
  selected: boolean
  keywords_text: string
  extensions_text: string
  manual_check_mode: boolean
  probing?: boolean
  original_suggested_url?: string
}

const discoverDialog = ref(false)
const discoverStep = ref<1 | 2>(1)
const discoverBusy = ref(false)
const discoverApplyBusy = ref(false)
const discoverForm = reactive({
  country: '',
  domains: ['personal_data', 'cybersecurity', 'telecom', 'vehicle'] as RegulatoryDomain[],
  only_missing: false,
  probe_live: true,
})
const discoverResult = ref<SmartDiscoverOut | null>(null)
const discoverCandidates = ref<EditableDiscoverCandidate[]>([])
const discoverTermsConfirmed = ref(true)
const discoverTermsNote = ref('管理员核验智能发现及试采预览结果，确认均为官方公开法规门户并允许合规监测')

const selectedCandidateCount = computed(() => discoverCandidates.value.filter((c) => c.selected).length)

function openSmartDiscover(presetCountry = '', onlyMissing = false) {
  discoverStep.value = 1
  discoverResult.value = null
  discoverCandidates.value = []
  discoverForm.country = presetCountry || country.value || ''
  discoverForm.domains = ['personal_data', 'cybersecurity', 'telecom', 'vehicle']
  discoverForm.only_missing = onlyMissing
  discoverForm.probe_live = true
  discoverTermsConfirmed.value = true
  discoverDialog.value = true
}

function probeBadge(status: SmartSourceCandidate['probe_status']): { label: string; type: 'success' | 'warning' | 'info' | 'danger' } {
  if (status === 'reachable_index') return { label: '目录页可自动巡检', type: 'success' }
  if (status === 'reachable_direct') return { label: '单入口可直连', type: 'success' }
  if (status === 'manual_recommended') return { label: '建议 30 天人工核查', type: 'warning' }
  if (status === 'rejected_non_official') return { label: '非官方已拦截', type: 'danger' }
  if (status === 'not_probed') return { label: '尚未联网试采', type: 'info' }
  return { label: '当前无法连通', type: 'danger' }
}

async function runSmartDiscover() {
  if (!discoverForm.country.trim()) {
    ElMessage.warning('请先选择或输入目标国家')
    return
  }
  discoverBusy.value = true
  try {
    const res = await api.post<SmartDiscoverOut>('/admin/sites/smart-discover', {
      country: discoverForm.country.trim(),
      domains: discoverForm.domains,
      only_missing: discoverForm.only_missing,
      probe_live: discoverForm.probe_live,
    })
    discoverResult.value = res
    discoverCandidates.value = res.candidates.map((c) => {
      const canAdoptFinal =
        Boolean(c.final_url) &&
        c.final_url !== c.entry_url &&
        c.probe_status !== 'unreachable' &&
        c.probe_status !== 'rejected_non_official'
      return {
        ...c,
        entry_url: canAdoptFinal ? c.final_url : c.entry_url,
        original_suggested_url: canAdoptFinal ? c.entry_url : undefined,
        selected: c.selected_by_default && c.probe_status !== 'rejected_non_official' && !c.already_exists,
        keywords_text: (c.config?.keywords || []).join(', '),
        extensions_text: (c.config?.extensions || ['.pdf']).join(', '),
        manual_check_mode: Boolean(c.recommended_manual_mode),
        probing: false,
      }
    })
    discoverStep.value = 2
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    discoverBusy.value = false
  }
}

async function reProbeCandidate(item: EditableDiscoverCandidate) {
  if (!item.entry_url.trim()) {
    ElMessage.warning('请先填写官方入口地址')
    return
  }
  item.probing = true
  try {
    const exts = split(item.extensions_text)
    const res = await api.post<ProbePreviewOut>('/admin/sites/probe-preview', {
      entry_url: item.entry_url.trim(),
      strategy: item.strategy,
      auto_suggest: true,
      config: {
        ...item.config,
        keywords: split(item.keywords_text),
        extensions: exts.length ? exts : ['.pdf'],
        regulatory_domains: item.regulatory_domains,
      },
    })
    const prevUrl = item.entry_url.trim()
    item.final_url = res.final_url
    item.probe_status = res.probe_status === 'blocked' ? 'unreachable' : res.probe_status
    item.probe_summary = res.probe_summary
    item.strategy = res.recommended_strategy
    item.recommended_manual_mode = res.recommended_manual_mode
    item.manual_check_mode = res.recommended_manual_mode
    item.preview_links = res.preview_links
    item.total_matched_links = res.total_matched_links
    let urlUpdated = false
    if (
      res.final_url &&
      res.final_url !== prevUrl &&
      res.probe_status !== 'unreachable' &&
      res.probe_status !== 'blocked'
    ) {
      item.original_suggested_url = item.original_suggested_url || prevUrl
      item.entry_url = res.final_url
      urlUpdated = true
    }
    if (res.suggested_config) {
      item.config = { ...item.config, ...res.suggested_config }
      item.keywords_text = (res.suggested_config.keywords || []).join(', ')
      item.extensions_text = (res.suggested_config.extensions || ['.pdf']).join(', ')
    }
    ElMessage.success(urlUpdated ? '已完成重新探活，并已自动更新为现行官方入口' : '已完成重新探活与试采预览')
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    item.probing = false
  }
}

async function applySmartCandidates() {
  if (!discoverResult.value) return
  const picked = discoverCandidates.value.filter((c) => c.selected)
  if (!picked.length) {
    ElMessage.warning('请至少勾选一项要入库的官方来源站点')
    return
  }
  if (discoverTermsConfirmed.value && !discoverTermsNote.value.trim()) {
    ElMessage.warning('请填写来源使用条款确认依据说明')
    return
  }
  discoverApplyBusy.value = true
  try {
    const res = await api.post<SmartApplyOut>('/admin/sites/smart-apply', {
      country_code: discoverResult.value.country_code,
      country_name_zh: discoverResult.value.country_name_zh,
      country_name_orig: discoverResult.value.country_name_orig,
      terms_confirmed: discoverTermsConfirmed.value,
      terms_note: discoverTermsNote.value.trim(),
      enable_immediately: discoverTermsConfirmed.value,
      items: picked.map((c) => {
        const exts = split(c.extensions_text)
        return {
          publisher: c.publisher.trim(),
          language: c.language.trim() || 'en',
          document_type: c.document_type,
          entry_url: c.entry_url.trim(),
          strategy: c.strategy,
          interval_hours: 168,
          terms_url: c.terms_url || null,
          manual_check_mode: c.manual_check_mode,
          manual_check_reason: c.manual_check_mode ? c.probe_summary : null,
          config: {
            ...c.config,
            keywords: split(c.keywords_text),
            extensions: exts.length ? exts : ['.pdf'],
            regulatory_domains: c.regulatory_domains,
            manual_check_mode: c.manual_check_mode,
          },
        }
      }),
    })
    ElMessage.success(res.summary || '已完成官方来源站点批量登记')
    discoverDialog.value = false
    await load()
    if (scope.value === 'coverage') {
      await loadCoverageMatrix()
    }
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    discoverApplyBusy.value = false
  }
}

function switchToManualFallback() {
  const cc = discoverResult.value?.country_code || discoverForm.country
  discoverDialog.value = false
  openManualCreate(cc.length === 2 ? cc : '')
}

// ---- 条款确认 ----
async function decideTerms(site: SiteOut, status: 'approved' | 'rejected') {
  const action = status === 'approved' ? '确认可以采集' : '停用来源'
  try {
    const { value } = await ElMessageBox.prompt(
      '请写明依据（如：法务确认说明、使用条款链接、核验日期），该记录将留存备查。',
      `${action}：${site.publisher}`,
      {
        inputPlaceholder: '依据说明',
        inputPattern: /\S+/,
        inputErrorMessage: '必须填写依据',
      },
    )
    await api.post(`/admin/sites/${site.id}/terms`, { status, note: value })
    ElMessage.success('已记录')
    await load()
  } catch (e) {
    if (e !== 'cancel') ElMessage.error((e as Error).message ?? String(e))
  }
}

// ---- 采集历史记录 ----
const runsDrawer = ref(false)
const runs = ref<RunOut[]>([])
const runsSite = ref<SiteOut | null>(null)
async function showRuns(site: SiteOut) {
  runsSite.value = site
  runs.value = await api.get<RunOut[]>(`/admin/sites/${site.id}/runs`)
  runsDrawer.value = true
}

// ---- 全局后台自动采集与补译 72 小时限时总开关 ----
interface AutoUpdateWindowState {
  active: boolean
  enabled_until: string | null
  remaining_seconds: number
  duration_hours: number
  updated_by_name: string | null
  updated_at: string | null
  can_manage: boolean
}
const autoWindow = ref<AutoUpdateWindowState>({
  active: false,
  enabled_until: null,
  remaining_seconds: 0,
  duration_hours: 72,
  updated_by_name: null,
  updated_at: null,
  can_manage: false,
})
const autoWindowBusy = ref(false)
const remainingLabel = computed(() => {
  const sec = Math.max(0, autoWindow.value.remaining_seconds || 0)
  const hrs = Math.floor(sec / 3600)
  const mins = Math.floor((sec % 3600) / 60)
  if (hrs > 0) return `剩余 ${hrs} 小时 ${mins} 分`
  if (mins > 0) return `剩余 ${mins} 分钟`
  return '即将自动关闭'
})

async function loadAutoWindow() {
  try {
    autoWindow.value = await api.get<AutoUpdateWindowState>('/admin/sites/auto-update-window')
  } catch {
    // 加载失败保持默认关闭显示，不阻塞站点列表
  }
}

async function toggleAutoWindow(enable: boolean) {
  try {
    await ElMessageBox.confirm(
      enable
        ? '确认临时开启后台自动采集与自动补译（限时 72 小时）？满 72 小时后系统将自动恢复为关闭静默状态，期间同步启用超长条款跳过与单日调用上限保护。'
        : '确认立即关闭后台自动采集与自动补译？关闭后后台不再自动巡检与补译，不影响前台日常查阅、评估出报告及单个站点手动检查。',
      enable ? '限时开启后台自动更新（72 小时）' : '关闭后台自动更新',
      {
        confirmButtonText: enable ? '确认开启 72 小时' : '确认立即关闭',
        cancelButtonText: '取消',
        type: enable ? 'warning' : 'info',
      },
    )
  } catch {
    return
  }
  autoWindowBusy.value = true
  try {
    autoWindow.value = await api.post<AutoUpdateWindowState>('/admin/sites/auto-update-window', {
      enabled: enable,
      hours: 72,
    })
    ElMessage.success(
      enable
        ? '已临时开启后台自动采集与补译，将在 72 小时后自动恢复关闭'
        : '已关闭后台自动采集与补译，当前处于静默保护状态',
    )
  } catch (e) {
    ElMessage.error((e as Error).message)
  } finally {
    autoWindowBusy.value = false
  }
}

let autoWindowTimer: number | null = null

const isMobile = ref(typeof window !== 'undefined' ? window.innerWidth <= 768 : false)
function syncViewport() {
  if (typeof window !== 'undefined') isMobile.value = window.innerWidth <= 768
}
onMounted(() => {
  syncViewport()
  window.addEventListener('resize', syncViewport)
  void load()
  void loadAutoWindow()
  autoWindowTimer = window.setInterval(() => {
    if (autoWindow.value.active && autoWindow.value.remaining_seconds > 60) {
      autoWindow.value = {
        ...autoWindow.value,
        remaining_seconds: Math.max(0, autoWindow.value.remaining_seconds - 60),
      }
    } else if (autoWindow.value.active) {
      void loadAutoWindow()
    }
  }, 60000)
})
onUnmounted(() => {
  window.removeEventListener('resize', syncViewport)
  if (autoWindowTimer !== null) {
    window.clearInterval(autoWindowTimer)
    autoWindowTimer = null
  }
})
</script>

<template>
  <div class="management-page">
    <div class="page-heading">
      <div>
        <h1>采集站点</h1>
        <p>分类管理各国官方法规发布门户、定期自动检查状态与单篇核验入库的法规来源档案。</p>
      </div>
      <div class="page-actions">
        <el-checkbox v-if="scope === 'monitor'" v-model="onlyAttention" border data-testid="sites-only-attention">
          仅看待处理（{{ attentionCount }}）
        </el-checkbox>
        <el-checkbox v-if="scope === 'coverage'" v-model="onlyGapCountries" border data-testid="coverage-only-gaps">
          仅看存在缺口国家
        </el-checkbox>
        <el-select
          v-model="country"
          placeholder="全部国家"
          aria-label="筛选国家"
          style="width: 160px"
          clearable
          filterable
          @change="load"
        >
          <el-option v-for="c in siteCountryOptions" :key="c.code" :label="c.name" :value="c.code" />
        </el-select>
        <el-button type="primary" data-testid="btn-open-smart-discover" @click="openSmartDiscover('', false)">
          智能发现来源
        </el-button>
        <el-button plain data-testid="btn-open-manual-create" @click="openManualCreate(country)">
          新增官方站点
        </el-button>
      </div>
    </div>

    <div
      class="auto-window-bar"
      :class="{ 'is-muted': !autoWindow.active }"
      data-testid="auto-update-window-bar"
    >
      <div class="auto-window-info">
        <div class="auto-window-head">
          <span class="auto-window-title">后台自动采集与补译总开关</span>
          <el-tag :type="autoWindow.active ? 'success' : 'info'" size="small" data-testid="auto-window-status-tag">
            {{ autoWindow.active ? `已开启 · ${remainingLabel}` : '已关闭（默认静默）' }}
          </el-tag>
        </div>
        <div class="auto-window-desc">
          <template v-if="autoWindow.active">
            自动关闭时间：{{ fmt(autoWindow.enabled_until) }}<template v-if="autoWindow.updated_by_name"> · 操作人：{{ autoWindow.updated_by_name }}</template>；满 72 小时自动恢复关闭，运行期间同步启用超长条款跳过与单日调用上限保护。
          </template>
          <template v-else>
            默认处于关闭静默状态，不触发后台定时巡检与自动补译，避免非预期费用消耗；日常查阅法规、合规评估、报告生成及单站手动检查均不受影响。
          </template>
        </div>
      </div>
      <div class="auto-window-actions">
        <template v-if="autoWindow.can_manage">
          <el-button
            v-if="!autoWindow.active"
            plain
            :loading="autoWindowBusy"
            data-testid="auto-window-enable-72h"
            @click="toggleAutoWindow(true)"
          >
            临时开启 72 小时
          </el-button>
          <template v-else>
            <el-button
              plain
              :loading="autoWindowBusy"
              data-testid="auto-window-disable"
              @click="toggleAutoWindow(false)"
            >
              立即关闭
            </el-button>
            <el-button
              link
              type="primary"
              :disabled="autoWindowBusy"
              data-testid="auto-window-extend-72h"
              @click="toggleAutoWindow(true)"
            >
              重置为 72 小时
            </el-button>
          </template>
        </template>
        <el-button v-else plain disabled data-testid="auto-window-readonly-btn">
          仅超级管理员可启停
        </el-button>
      </div>
    </div>

    <el-alert
      :type="
        scope === 'monitor' && attentionCount > 0
          ? 'warning'
          : scope === 'coverage' && coverageMatrix.gap_countries > 0
            ? 'warning'
            : 'info'
      "
      :closable="false"
      style="margin-bottom: 12px"
      :title="
        scope === 'monitor'
          ? (manualModeCount > 0
              ? `官方法规来源站点共 ${sites.length} 个：自动直连巡检 ${directModeCount} 个 · 防爬限制实行 30 天人工定期核查 ${manualModeCount} 个（到期需核查 ${manualDueCount} 个）；满 30 天系统自动亮标提醒管理员核对官方门户。`
              : '官方法规来源站点汇总各国数据保护、交通及通信主管部门的法规公报入口，所有已收录法规均绑定对应的官方发布渠道。')
          : scope === 'coverage'
            ? `已建档 ${coverageMatrix.total_countries} 个国家与地区：四大业务板块（个人数据 / 网络安全 / 电信频谱 / 道路交通）专站与法规全部齐套 ${coverageMatrix.fully_covered_countries} 个，存在板块缺口 ${coverageMatrix.gap_countries} 个；点击右侧「智能补齐缺口」可按需分析并试采预览缺失部委官网，或点击「手动新增」直接登记。`
            : '针对部分需人工核验下载的境外官方网站，由运维人员从官方渠道获取正式原件后单篇导入入库，逐份留存原始官方链接。'
      "
    />

    <el-radio-group v-model="scope" class="cy-page-tabs" @change="onlyAttention = false; knownSiteCountries = []; load()">
      <el-radio-button value="monitor">官方法规来源站点</el-radio-button>
      <el-radio-button value="coverage" data-testid="tab-coverage-matrix">四大板块覆盖看板</el-radio-button>
      <el-radio-button value="imports">单份文件的导入记录</el-radio-button>
    </el-radio-group>

    <el-table
      v-if="scope === 'monitor'"
      :data="pagedSites"
      v-loading="loading"
      border
      max-height="calc(100vh - 240px)"
      scrollbar-always-on
    >
      <el-table-column v-if="!country" label="国家" width="120" class-name="cy-col-nowrap">
        <template #default="{ row }">{{ COUNTRY_NAMES[row.country_code] || row.country_code }}</template>
      </el-table-column>
      <el-table-column label="官方发布机构与门户入口" min-width="196">
        <template #default="{ row }">
          <div class="site-name">
            <b :title="row.publisher">{{ row.publisher }}</b>
            <a :href="row.entry_url" target="_blank" rel="noopener noreferrer" :title="readableUrl(row.entry_url)" class="site-link">官方门户↗</a>
          </div>
          <div v-if="row.attention" class="site-note attention-note">{{ row.attention }}</div>
          <div v-else-if="row.manual_check_mode" class="site-note">
            每 30 天人工定期核查 · 下次到期：{{ row.manual_next_due_at ? row.manual_next_due_at.slice(0, 10) : '待确认' }}<template v-if="row.sample_titles?.length"> · 代表法规：{{ row.sample_titles[0] }}</template>
          </div>
          <div v-else-if="row.sample_titles?.length" class="site-note" :title="row.sample_titles.join(' / ')">
            代表法规：{{ row.sample_titles[0] }}<template v-if="row.document_count > 1"> 等共 {{ row.document_count }} 份</template>
          </div>
          <div v-else class="site-note">{{ readableUrl(row.entry_url) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="收录法规类型" min-width="116">
        <template #default="{ row }">{{ siteDocTypesLabel(row) }}</template>
      </el-table-column>
      <el-table-column label="已收录法规" width="88" align="center" class-name="cy-col-nowrap">
        <template #default="{ row }">
          <el-button v-if="row.document_count > 0" link type="primary" size="small" @click="goDocuments(row)">
            {{ row.document_count }} 份
          </el-button>
          <span v-else style="color: #909399">待收录</span>
        </template>
      </el-table-column>
      <el-table-column label="监测与核验状态" width="144" align="center" class-name="cy-col-nowrap">
        <template #default="{ row }">
          <el-tag :type="siteVerifyStatus(row).type" size="small" class="site-status-tag">
            {{ siteVerifyStatus(row).label }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="最近更新时间" width="168" class-name="cy-col-nowrap">
        <template #default="{ row }">{{ fmt(row.manual_checked_at || row.latest_discovered_at || row.last_run_at || row.terms_decided_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="212" :fixed="isMobile ? false : 'right'" class-name="cy-col-nowrap cy-col-ops">
        <template #default="{ row }">
          <div class="site-ops">
            <el-button v-if="row.terms_status !== 'rejected' && row.can_crawl === false" link type="warning" size="small" data-testid="btn-confirm-terms" @click="confirmSiteTerms(row)">确认条款</el-button>
            <el-button v-else-if="row.manual_check_mode && row.manual_due" link type="warning" size="small" data-testid="btn-confirm-manual-check" @click="confirmManualCheck(row, true)">确认已核查</el-button>
            <template v-else-if="row.attention && row.consecutive_failures >= 3 && !row.manual_check_mode && row.terms_status === 'approved'">
              <el-button link type="warning" size="small" data-testid="btn-switch-manual" @click="confirmManualCheck(row, true)">转人工核查</el-button>
              <el-button v-if="row.enabled" link type="primary" size="small" @click="triggerRunNow(row)">立即检查</el-button>
            </template>
            <el-button v-else-if="row.attention && row.enabled && row.terms_status === 'approved'" link type="primary" size="small" @click="triggerRunNow(row)">立即检查</el-button>
            <el-button v-else-if="row.document_count > 0" link type="primary" size="small" @click="goDocuments(row)">查看收录文件</el-button>
            <el-button v-else link type="primary" size="small" @click="showRuns(row)">检查记录</el-button>
            <el-dropdown trigger="click" teleported>
              <el-button link size="small">更多</el-button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item v-if="row.terms_status !== 'rejected' && row.can_crawl === false" @click="confirmSiteTerms(row)">确认来源使用条款（允许检查）</el-dropdown-item>
                  <el-dropdown-item v-if="row.manual_check_mode && row.terms_status === 'approved'" @click="confirmManualCheck(row, true)">确认今日已完成人工核查（顺延 30 天）</el-dropdown-item>
                  <el-dropdown-item v-if="row.manual_check_mode && row.terms_status === 'approved'" @click="confirmManualCheck(row, false)">恢复后台自动巡检模式</el-dropdown-item>
                  <el-dropdown-item v-if="!row.manual_check_mode && row.terms_status === 'approved'" @click="confirmManualCheck(row, true)">切换为 30 天人工定期核查（防爬官网）</el-dropdown-item>
                  <el-dropdown-item v-if="row.enabled && row.terms_status === 'approved' && row.can_crawl !== false" @click="triggerRunNow(row)">立即检查更新</el-dropdown-item>
                  <el-dropdown-item v-if="row.terms_status === 'approved' && row.can_crawl !== false" @click="toggleEnabled(row)">{{ row.enabled ? '暂停定期自动检查' : '恢复定期自动检查' }}</el-dropdown-item>
                  <el-dropdown-item v-if="row.document_count > 0" @click="goDocuments(row)">查看已收录法规</el-dropdown-item>
                  <el-dropdown-item @click="showRuns(row)">查看历史检查记录</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <el-table
      v-else-if="scope === 'coverage'"
      :data="filteredCoverageRows"
      v-loading="coverageLoading"
      border
      max-height="calc(100vh - 240px)"
      scrollbar-always-on
      data-testid="coverage-matrix-table"
    >
      <el-table-column label="国家 / 地区" width="132" class-name="cy-col-nowrap">
        <template #default="{ row }">
          <b>{{ row.country_name }}</b>
          <div class="site-note">{{ row.total_docs }} 份法规 · {{ row.total_monitor_sites }} 站</div>
        </template>
      </el-table-column>
      <el-table-column
        v-for="dom in DOMAIN_OPTIONS"
        :key="dom.code"
        :label="dom.short"
        min-width="148"
        align="center"
      >
        <template #default="{ row }">
          <el-tag :type="coverageCellMeta(row.domains[dom.code]).type" size="small">
            {{ coverageCellMeta(row.domains[dom.code]).label }}
          </el-tag>
          <div
            v-if="row.domains[dom.code].sample_publishers?.length"
            class="site-note coverage-pub"
            :title="row.domains[dom.code].sample_publishers.join(' / ')"
          >
            {{ row.domains[dom.code].sample_publishers[0] }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="目录巡检 / 人工核查" width="144" align="center" class-name="cy-col-nowrap">
        <template #default="{ row }">
          <span>目录 {{ row.index_site_count }} / 人工 {{ row.manual_site_count }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="188" :fixed="isMobile ? false : 'right'" class-name="cy-col-nowrap cy-col-ops">
        <template #default="{ row }">
          <div class="site-ops">
            <el-button
              link
              type="primary"
              size="small"
              data-testid="btn-coverage-discover"
              @click="openSmartDiscover(row.country_code, true)"
            >
              智能补齐缺口
            </el-button>
            <el-button link size="small" @click="openManualCreate(row.country_code)">手动新增</el-button>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <el-table
      v-else
      :data="pagedSites"
      v-loading="loading"
      border
      max-height="calc(100vh - 240px)"
      scrollbar-always-on
    >
      <el-table-column v-if="!country" label="国家" width="120" class-name="cy-col-nowrap">
        <template #default="{ row }">{{ COUNTRY_NAMES[row.country_code] || row.country_code }}</template>
      </el-table-column>
      <el-table-column label="官方发布机构" min-width="156">
        <template #default="{ row }"><b>{{ row.publisher }}</b></template>
      </el-table-column>
      <el-table-column label="导入的法规文件" min-width="200">
        <template #default="{ row }">
          <div>{{ importFileLabel(row) }}</div>
          <a :href="row.entry_url" target="_blank" rel="noopener noreferrer" :title="readableUrl(row.entry_url)" class="site-link">查看官方原始链接↗</a>
        </template>
      </el-table-column>
      <el-table-column label="文件类型" width="108">
        <template #default="{ row }">{{ siteDocTypesLabel(row) }}</template>
      </el-table-column>
      <el-table-column label="单篇导入说明" min-width="168">
        <template #default="{ row }">
          <span class="site-note" style="white-space: normal">
            {{ (row.terms_note || '已从官方发布渠道获取正式原件并核验入库').replace(/防爬校验|人机防护|跨境链路访问受限|跨境链路受限/g, '官网直接下载核验') }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="入库时间" width="168" class-name="cy-col-nowrap">
        <template #default="{ row }">{{ fmt(row.latest_discovered_at || row.terms_decided_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="124" align="center" :fixed="isMobile ? false : 'right'" class-name="cy-col-nowrap">
        <template #default="{ row }">
          <el-button v-if="row.document_count > 0" link type="primary" size="small" @click="goDocuments(row)">查看法规详情</el-button>
          <span v-else style="color: #909399">已归档</span>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination v-if="scope !== 'coverage' && filteredSites.length > SITE_PAGE" v-model:current-page="sitePage" :page-size="SITE_PAGE" :total="filteredSites.length" layout="total, prev, pager, next" class="pager" />

    <el-dialog
      v-model="discoverDialog"
      title="智能发现官方来源与采集配置"
      width="min(980px, 95vw)"
      destroy-on-close
      data-testid="smart-discover-dialog"
    >
      <template v-if="discoverStep === 1">
        <div class="discover-tip">
          仅在您点击下方按钮时按需触发一次分析，平时不自动消耗额度。系统将按四大合规板块梳理官方部委门户，联网实测访问状态并对真实页面试采预览，经您核验条款后再正式入库；如需特殊配置或单篇录入，随时可使用「新增官方站点」手动兜底。
        </div>
        <el-form label-width="116px" class="discover-step1-form">
          <el-form-item label="目标国家">
            <el-select
              v-model="discoverForm.country"
              filterable
              allow-create
              default-first-option
              style="width: 100%"
              placeholder="选择现有国家或输入新国家名称 / 两位代码（如 智利、CL）"
              data-testid="discover-country-select"
            >
              <el-option v-for="(n, c) in COUNTRY_NAMES" :key="c" :label="`${n}（${c}）`" :value="c" />
            </el-select>
          </el-form-item>
          <el-form-item label="分析业务板块">
            <el-checkbox-group v-model="discoverForm.domains">
              <el-checkbox v-for="d in DOMAIN_OPTIONS" :key="d.code" :value="d.code">
                {{ d.label }}
              </el-checkbox>
            </el-checkbox-group>
          </el-form-item>
          <el-form-item label="排查范围">
            <el-checkbox v-model="discoverForm.only_missing">仅聚焦当前库内缺失法规或缺失专项站点的板块</el-checkbox>
          </el-form-item>
          <el-form-item label="实测验证">
            <el-checkbox v-model="discoverForm.probe_live">联网合规探活并对照真实网页执行试采预览（推荐开启）</el-checkbox>
          </el-form-item>
        </el-form>
      </template>

      <template v-else-if="discoverResult">
        <div class="discover-header-summary">
          <div>
            <b>{{ discoverResult.country_name_zh }}（{{ discoverResult.country_code }}）</b>
            <span class="site-note" style="display: inline; margin-left: 10px">
              现有在库法规 {{ discoverResult.existing_coverage.total_docs }} 份 · 现有监测站点 {{ discoverResult.existing_coverage.total_monitor_sites }} 个
            </span>
          </div>
          <div class="discover-domain-pills">
            <el-tag
              v-for="dom in DOMAIN_OPTIONS"
              :key="dom.code"
              :type="coverageCellMeta(discoverResult.existing_coverage.domains[dom.code]).type"
              size="small"
            >
              {{ dom.short }}：{{ coverageCellMeta(discoverResult.existing_coverage.domains[dom.code]).label }}
            </el-tag>
          </div>
        </div>

        <div v-if="discoverResult.expected_laws.length" class="discover-laws-box">
          <div class="discover-section-title">应覆盖核心法规对照参考（供核查缺漏与单篇补录）</div>
          <div class="discover-laws-grid">
            <div v-for="(law, i) in discoverResult.expected_laws" :key="i" class="discover-law-item">
              <el-tag :type="law.already_in_library ? 'success' : 'warning'" size="small">
                {{ law.already_in_library ? '库内已有' : '建议补录' }}
              </el-tag>
              <span class="discover-law-domain">{{ law.domain_label }}</span>
              <span class="discover-law-name">{{ law.law_name_zh }}</span>
              <span v-if="law.authority_zh" class="site-note" style="display: inline">（{{ law.authority_zh }}）</span>
            </div>
          </div>
        </div>

        <div class="discover-section-title" style="margin-top: 12px">
          候选官方监测站点与试采预览（已勾选 {{ selectedCandidateCount }} / {{ discoverCandidates.length }} 项）
        </div>

        <div v-if="!discoverCandidates.length" class="discover-empty">
          本次未生成新的候选官方门户，您可返回调整板块，或点击下方「改用手动新增」直接登记官方入口。
        </div>

        <div v-else class="discover-candidates-list">
          <div
            v-for="(item, idx) in discoverCandidates"
            :key="idx"
            class="discover-card"
            :class="{ 'is-disabled': item.probe_status === 'rejected_non_official' }"
          >
            <div class="discover-card-top">
              <div class="discover-card-check">
                <el-checkbox
                  v-model="item.selected"
                  :disabled="item.probe_status === 'rejected_non_official'"
                  :data-testid="`discover-candidate-check-${idx}`"
                />
                <el-tag size="small" type="info">{{ item.domain_label }}</el-tag>
                <el-tag size="small" :type="probeBadge(item.probe_status).type">
                  {{ probeBadge(item.probe_status).label }}
                </el-tag>
                <el-tag v-if="item.already_exists" size="small" type="warning">已存在相同监测站点</el-tag>
              </div>
              <div class="discover-card-actions">
                <a :href="item.entry_url" target="_blank" rel="noopener noreferrer" class="site-link">打开官网核验↗</a>
                <el-button
                  v-if="item.probe_status !== 'rejected_non_official'"
                  size="small"
                  plain
                  :loading="item.probing"
                  @click="reProbeCandidate(item)"
                >
                  重新试采预览
                </el-button>
              </div>
            </div>

            <div class="discover-card-fields">
              <el-input v-model="item.publisher" placeholder="官方发布机构名称" style="flex: 1 1 220px" />
              <el-input v-model="item.entry_url" placeholder="官方入口链接" style="flex: 2 1 320px" />
              <el-select v-model="item.language" style="width: 112px" filterable allow-create>
                <el-option v-for="l in LANGUAGE_OPTIONS" :key="l.value" :label="l.label" :value="l.value" />
              </el-select>
              <el-select v-model="item.document_type" style="width: 120px">
                <el-option v-for="(label, key) in DOC_TYPE_LABEL" :key="key" :label="label" :value="key" />
              </el-select>
            </div>

            <div class="discover-card-meta">
              <div
                v-if="item.original_suggested_url && item.original_suggested_url !== item.entry_url"
                class="site-note"
              >
                <b>入口自动纠偏：</b>已由原建议地址 {{ item.original_suggested_url }} 自动更新为现行官方入口（可继续手动调整）
              </div>
              <div class="site-note">
                <b>探活结论：</b>{{ item.probe_summary }}
                <template v-if="item.rationale"> · {{ item.rationale }}</template>
              </div>
              <div v-if="item.expected_core_laws?.length" class="site-note">
                <b>该机构主管代表法规：</b>{{ item.expected_core_laws.join('；') }}
              </div>
            </div>

            <div v-if="item.probe_status !== 'rejected_non_official'" class="discover-card-config">
              <el-radio-group v-model="item.strategy" size="small">
                <el-radio value="INDEX_PAGE">目录页自动巡检</el-radio>
                <el-radio value="DIRECT">单入口直连监测</el-radio>
              </el-radio-group>
              <el-checkbox v-model="item.manual_check_mode">
                设为 30 天人工定期核查（防爬/动态检索官网适用）
              </el-checkbox>
              <el-checkbox v-if="item.strategy === 'INDEX_PAGE'" v-model="item.config.allow_extensionless_html">
                收录无扩展名法规详情页
              </el-checkbox>
            </div>

            <div
              v-if="item.probe_status !== 'rejected_non_official' && item.strategy === 'INDEX_PAGE' && !item.manual_check_mode"
              class="discover-card-fields"
            >
              <el-input v-model="item.keywords_text" placeholder="筛选关键词（逗号分隔，留空不过滤）" style="flex: 2 1 260px" />
              <el-input v-model="item.extensions_text" placeholder="文档格式，如 .pdf, .html" style="flex: 1 1 160px" />
            </div>

            <div v-if="item.preview_links.length" class="discover-preview-box">
              <div class="discover-preview-head">
                试采预览（本次真实命中 {{ item.total_matched_links }} 条，以下展示前 {{ item.preview_links.length }} 条，尚未入正式库）：
              </div>
              <ul class="discover-preview-list">
                <li v-for="(lk, li) in item.preview_links" :key="li">
                  <a :href="lk.url" target="_blank" rel="noopener noreferrer">{{ lk.title || readableUrl(lk.url) }}</a>
                </li>
              </ul>
            </div>
          </div>
        </div>

        <div class="discover-terms-bar">
          <el-checkbox v-model="discoverTermsConfirmed" data-testid="discover-confirm-terms">
            我已核验上述勾选站点均为官方公开法规发布渠道，确认来源使用条款合规并立即启用监测
          </el-checkbox>
          <el-input
            v-if="discoverTermsConfirmed"
            v-model="discoverTermsNote"
            placeholder="请填写来源使用条款确认依据（留存审计备查）"
            style="margin-top: 8px"
          />
          <div class="site-note" style="margin-top: 6px">{{ discoverResult.notice }}</div>
        </div>
      </template>

      <template #footer>
        <div class="discover-footer">
          <div>
            <el-button plain @click="switchToManualFallback">改用手动新增</el-button>
          </div>
          <div class="discover-footer-right">
            <el-button v-if="discoverStep === 2" @click="discoverStep = 1">返回重选</el-button>
            <el-button @click="discoverDialog = false">取消</el-button>
            <el-button
              v-if="discoverStep === 1"
              type="primary"
              :loading="discoverBusy"
              data-testid="btn-run-smart-discover"
              @click="runSmartDiscover"
            >
              开始智能分析与联网试采
            </el-button>
            <el-button
              v-else
              type="primary"
              :loading="discoverApplyBusy"
              :disabled="!selectedCandidateCount"
              data-testid="btn-apply-smart-discover"
              @click="applySmartCandidates"
            >
              确认入库（已选 {{ selectedCandidateCount }} 项）
            </el-button>
          </div>
        </div>
      </template>
    </el-dialog>

    <el-dialog v-model="createDialog" title="新增采集站点（手动登记）" width="min(620px, 94vw)">
      <el-form label-width="116px">
        <el-form-item label="国家"
          ><el-select v-model="form.country_code" filterable allow-create style="width: 100%" placeholder="选择或输入国家">
            <el-option v-for="(n, c) in COUNTRY_NAMES" :key="c" :label="`${n}（${c}）`" :value="c" />
          </el-select></el-form-item>
        <el-form-item label="发布机构"><el-input v-model="form.publisher" placeholder="官方部委或法定监管机构名称" /></el-form-item>
        <el-form-item label="涵盖业务板块">
          <el-checkbox-group v-model="form.regulatory_domains">
            <el-checkbox v-for="d in DOMAIN_OPTIONS" :key="d.code" :value="d.code">{{ d.short }}</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="原文语言"
          ><el-select v-model="form.language" filterable allow-create style="width: 100%">
            <el-option v-for="l in LANGUAGE_OPTIONS" :key="l.value" :label="l.label" :value="l.value" />
          </el-select></el-form-item>
        <el-form-item label="文件类型">
          <el-select v-model="form.document_type" style="width: 100%">
            <el-option
              v-for="(label, key) in DOC_TYPE_LABEL"
              :key="key"
              :label="label"
              :value="key"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="入口地址">
          <div style="display: flex; gap: 8px; width: 100%">
            <el-input v-model="form.entry_url" placeholder="https://" style="flex: 1" />
            <el-button plain :loading="manualProbeLoading" @click="probeManualForm">探测并试采</el-button>
          </div>
          <div v-if="manualProbeResult" class="manual-probe-box">
            <div class="site-note">
              <b>探测结论：</b>{{ manualProbeResult.probe_summary }}
            </div>
            <ul v-if="manualProbeResult.preview_links.length" class="discover-preview-list">
              <li v-for="(lk, i) in manualProbeResult.preview_links.slice(0, 5)" :key="i">
                <a :href="lk.url" target="_blank" rel="noopener noreferrer">{{ lk.title || readableUrl(lk.url) }}</a>
              </li>
            </ul>
          </div>
        </el-form-item>
        <el-form-item label="发现方式">
          <el-radio-group v-model="form.strategy">
            <el-radio v-for="(label, key) in STRATEGY_LABEL" :key="key" :value="key">{{
              label
            }}</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="防爬核查方式">
          <el-checkbox v-model="form.manual_check_mode">设为 30 天人工定期核查（官网有访问限制时勾选）</el-checkbox>
        </el-form-item>
        <el-form-item v-if="form.strategy === 'INDEX_PAGE'" label="关键词"
          ><el-input v-model="form.keywords" placeholder="多个关键词用逗号分隔，留空不过滤"
        /></el-form-item>
        <el-form-item v-if="form.strategy === 'INDEX_PAGE'" label="收录文档格式"
          ><el-input v-model="form.extensions" placeholder="默认收录官方常见格式（如 .pdf, .html）"
        /></el-form-item>
        <el-form-item v-if="form.strategy === 'INDEX_PAGE'" label="详情页兼容">
          <el-checkbox v-model="form.allow_extensionless_html">允许提取无文件扩展名的官方法规详情页链接</el-checkbox>
        </el-form-item>
        <el-form-item label="检查间隔（小时）"
          ><el-input-number v-model="form.interval_hours" :min="1" :max="2160"
        /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialog = false">取消</el-button>
        <el-button type="primary" @click="create">确认新增</el-button>
      </template>
    </el-dialog>

    <el-drawer v-model="runsDrawer" :title="`历史检查记录：${runsSite?.publisher ?? ''}`" size="min(840px, 94vw)">
      <div class="runs-table-scroll">
        <el-table :data="runs" border size="small" class="runs-table">
          <el-table-column label="开始时间" width="148" class-name="cy-col-nowrap"
            ><template #default="{ row }">{{ fmt(row.started_at) }}</template></el-table-column
          >
          <el-table-column label="方式" width="92" class-name="cy-col-nowrap"
            ><template #default="{ row }">{{
              row.trigger === 'manual' ? '人工触发' : '定时巡检'
            }}</template></el-table-column
          >
          <el-table-column label="结果" width="88" class-name="cy-col-nowrap"
            ><template #default="{ row }">{{
              RUN_STATUS_LABEL[row.status]
            }}</template></el-table-column
          >
          <el-table-column prop="links_found" label="发现" width="68" class-name="cy-col-nowrap" />
          <el-table-column prop="versions_new" label="新版本" width="76" class-name="cy-col-nowrap" />
          <el-table-column prop="errors" label="异常" width="68" class-name="cy-col-nowrap" />
          <el-table-column label="说明" min-width="140" show-overflow-tooltip>
            <template #default="{ row }">{{ cleanRunMsg(row.message) }}</template>
          </el-table-column>
        </el-table>
      </div>
    </el-drawer>
  </div>
</template>
<style scoped>
.site-name { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.site-name b { white-space: normal; overflow-wrap: anywhere; }
.site-link { flex: none; font-size: 13px; }
.site-note.terms-note { white-space: normal; overflow: visible; }
.site-note { display: block; font-size: 13px; line-height: 1.5; color: var(--cy-text-2); white-space: normal; overflow-wrap: anywhere; }
:deep(.cy-col-ops .cell) { overflow: visible; text-overflow: clip; }
.site-status-tag { white-space: nowrap; }
.site-ops { display: inline-flex; align-items: center; gap: 8px; white-space: nowrap; }
.site-ops :deep(.el-button.is-link) { padding: 2px 4px; }
.site-ops :deep(.el-dropdown) { margin-left: 0 !important; }
.site-note.attention-note { color: #b45309; white-space: normal; overflow: visible; }
.site-note.time-note { overflow: visible; text-overflow: clip; white-space: nowrap; }
:deep(.cy-col-time .cell) { overflow: visible; text-overflow: clip; white-space: nowrap; }
.pager { margin-top: 16px; justify-content: flex-end; }
.runs-table-scroll { width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
.runs-table { min-width: 656px; }
.auto-window-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  padding: 12px 16px;
  margin-bottom: 12px;
  background: #ffffff;
  border: 1px solid #d5dbe3;
  border-radius: 6px;
}
.auto-window-bar.is-muted {
  background: #f7f8fa;
  border-color: #dcdfe6;
}
.auto-window-info { flex: 1 1 420px; min-width: 0; }
.auto-window-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 4px; }
.auto-window-title { font-size: 14px; font-weight: 600; color: #171a1f; }
.auto-window-bar.is-muted .auto-window-title { color: #59616e; }
.auto-window-desc { font-size: 13px; font-weight: 400; line-height: 1.55; color: #59616e; }
.auto-window-actions { display: flex; align-items: center; gap: 10px; flex: none; flex-wrap: wrap; }
.coverage-pub { margin-top: 4px; font-size: 13px; color: #59616e; text-align: center; }
.discover-tip {
  padding: 10px 14px;
  margin-bottom: 14px;
  background: #f7f8fa;
  border: 1px solid #d5dbe3;
  border-radius: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: #171a1f;
}
.discover-step1-form :deep(.el-checkbox-group) { display: flex; flex-direction: column; gap: 6px; }
.discover-header-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 14px;
  background: #f7f8fa;
  border: 1px solid #d5dbe3;
  border-radius: 6px;
  font-size: 13px;
}
.discover-domain-pills { display: flex; flex-wrap: wrap; gap: 6px; }
.discover-section-title { font-size: 14px; font-weight: 600; color: #171a1f; margin-bottom: 8px; }
.discover-laws-box {
  margin-top: 12px;
  padding: 10px 14px;
  background: #ffffff;
  border: 1px solid #d5dbe3;
  border-radius: 6px;
}
.discover-laws-grid { display: flex; flex-direction: column; gap: 6px; max-height: 168px; overflow-y: auto; }
.discover-law-item { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; font-size: 13px; line-height: 1.5; }
.discover-law-domain { font-weight: 600; color: #171a1f; }
.discover-law-name { color: #171a1f; }
.discover-empty { padding: 18px; text-align: center; border: 1px dashed #d5dbe3; border-radius: 6px; font-size: 13px; color: #59616e; }
.discover-candidates-list { display: flex; flex-direction: column; gap: 10px; max-height: 440px; overflow-y: auto; padding-right: 4px; }
.discover-card {
  padding: 12px 14px;
  background: #ffffff;
  border: 1px solid #d5dbe3;
  border-radius: 6px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.discover-card.is-disabled { background: #f7f8fa; opacity: 0.78; }
.discover-card-top { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }
.discover-card-check { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.discover-card-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.discover-card-fields { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.discover-card-meta { display: flex; flex-direction: column; gap: 4px; }
.discover-card-config { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; font-size: 13px; }
.discover-preview-box, .manual-probe-box {
  width: 100%;
  margin-top: 6px;
  padding: 8px 12px;
  background: #f7f8fa;
  border: 1px solid #e4e7ed;
  border-radius: 4px;
  font-size: 13px;
}
.discover-preview-head { font-weight: 600; color: #171a1f; margin-bottom: 4px; font-size: 13px; }
.discover-preview-list { margin: 4px 0 0 18px; padding: 0; font-size: 13px; line-height: 1.55; }
.discover-preview-list li { margin-bottom: 2px; word-break: break-all; }
.discover-terms-bar {
  margin-top: 12px;
  padding: 10px 14px;
  background: #f7f8fa;
  border: 1px solid #d5dbe3;
  border-radius: 6px;
}
.discover-footer { display: flex; justify-content: space-between; align-items: center; width: 100%; flex-wrap: wrap; gap: 10px; }
.discover-footer-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
</style>
