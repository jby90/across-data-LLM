// 需求 2.7 四级角色：管理端 超级管理员 / 运维管理员；用户端 企业用户（业务编辑）/ 普通查看者
export type Role = 'platform_admin' | 'ops_admin' | 'member' | 'viewer'
export { startProgressStream, parseSseBlock, type ProgressEvent, type StreamState } from './liveEvents'
export { STATUS_TONE, statusTone, statusClass, TONE_TAG_TYPE, type StatusTone } from './statusTone'
export { WORDING, STATUS_WORDS, missingWording } from './wording'
export { COUNTRY_NAMES } from './regulationDirectory'
export { countryFlagShapes, type FlagShape } from './countryFlags'
export { MAP_VIEWBOX, WORLD_COUNTRY_PATHS, WORLD_COUNTRY_HUBS, getCountryHub, getCountryLabelOffset, buildRouteArcPath } from './worldMapData'

export const ROLE_LABEL: Record<Role, string> = {
  platform_admin: '超级管理员',
  ops_admin: '运维管理员',
  member: '企业用户',
  viewer: '普通查看者',
}
export const ROLE_HINT: Record<Role, string> = {
  platform_admin: '全部功能，含企业与账号、审计记录、评估执行记录',
  ops_admin: '维护法规、采集站点、译文术语、图谱、简报、准入事项等基础数据',
  member: '本企业的评估和准入项目：新建、填写、生成、下载',
  viewer: '查看本企业的评估、文件、简报和准入项目；可在咨询助手提问（仅自己可见）',
}
/** 用户端能不能新建、修改（普通查看者不能） */
export function canEdit(u: { role?: Role } | null | undefined): boolean {
  return !!u && u.role !== 'viewer'
}
/** 能不能下载生成的文件（查看者要开通下载权限） */
export function canExport(u: { role?: Role; can_export?: boolean } | null | undefined): boolean {
  return !!u && (u.role !== 'viewer' || !!u.can_export)
}

/** 法规的一个官方文本怎么称呼：官方的修正案名称或发布日期。不用“第 N 版”，不用入库时间
 *（版本只表示官方的修订；重复导入、重新解析不算版本） */
export function officialTextLabel(v: { version_label?: string | null; published_date?: string | null }): string {
  if (v.version_label) return v.version_label
  if (v.published_date) return `${v.published_date} 发布的官方文本`
  return '官方文本（发布日期未记录）'
}

const BUILTIN_ROLE_CODES = new Set(['org-admin', 'member', 'admin', 'ops', 'viewer', 'reviewer'])

/** 界面上显示的用户名：优先使用用户设置的姓名（排除内置英文代号），否则回退登录邮箱 @ 前缀或“用户” */
export function userName(
  u: { email?: string | null; display_name?: string | null } | null | undefined,
): string {
  const custom = u?.display_name?.trim()
  if (custom && !BUILTIN_ROLE_CODES.has(custom.toLowerCase())) {
    return custom
  }
  return (u?.email || '').split('@')[0] || '用户'
}
export interface UserOut {
  id: string
  org_id: string | null
  email: string
  display_name: string
  role: Role
  is_active: boolean
  signup_source?: string
  can_export?: boolean
  enterprise_doc_vault_enabled?: boolean
}

export interface OrgOut {
  id: string
  name: string
  is_active: boolean
  is_demo?: boolean
  llm_redaction_terms: string[]
  builtin_redaction_enabled?: boolean
  custom_llm_enabled?: boolean
  custom_llm_configured?: boolean
  custom_llm_provider?: string
  custom_llm_model?: string | null
}

export interface TokenResponse {
  access_token: string
  token_type: string
  role: Role
  org_id: string | null
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message)
  }
}

export type Side = 'user' | 'admin'

function humanizeValidationMessage(raw: string): string {
  const msg = raw.replace(/^Value error,\s*/i, '').trim()
  const lower = msg.toLowerCase()
  if (!msg) return '请检查填写内容是否正确'
  if (lower.includes('field required') || lower.includes('missing')) return '请完整填写必填内容'
  if (lower.includes('at least') || lower.includes('too_short') || lower.includes('min_length')) {
    return '输入内容长度不符合要求'
  }
  if (lower.includes('at most') || lower.includes('too_long') || lower.includes('max_length')) {
    return '输入内容超出长度限制'
  }
  if (lower.includes('email')) return '请输入正确的邮箱地址'
  if (
    lower.includes('value is not a valid') ||
    lower.includes('input should be') ||
    lower.includes('invalid')
  ) {
    return '输入内容格式不正确'
  }
  if (lower.includes('extra inputs are not permitted')) return '包含不支持的填写项'
  if (/^[\x20-\x7e]+$/.test(msg)) return '请检查填写内容是否完整且格式正确'
  return msg
}

function detailToMessage(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const data = detail as { message?: unknown; issues?: unknown }
    if (typeof data.message === 'string') {
      const issues = Array.isArray(data.issues)
        ? data.issues.filter((x): x is string => typeof x === 'string')
        : []
      return [data.message, ...issues.slice(0, 5)].join('；')
    }
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: string }
    return first?.msg ? humanizeValidationMessage(first.msg) : fallback
  }
  return fallback
}

/** 创建某一端的 API 客户端。令牌放 sessionStorage,关闭标签页即失效;两端使用不同的存储键,互不干扰。 */
export function createClient(side: Side, onUnauthorized: () => void) {
  const key = `cyshuhe.${side}.token`

  const token = () => sessionStorage.getItem(key)
  const setToken = (t: string | null) =>
    t ? sessionStorage.setItem(key, t) : sessionStorage.removeItem(key)

  async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = {}
    const t = token()
    if (t) headers.Authorization = `Bearer ${t}`
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    const url = path.startsWith('/api/') ? path : `/api${path}`
    const isAuthOrProbe =
      path.startsWith('/auth/') ||
      path === '/user/me' ||
      path === '/admin/me' ||
      path.startsWith('/api/auth/') ||
      path === '/api/user/me' ||
      path === '/api/admin/me'
    const isLongReport =
      path.includes('/preview-i18n') ||
      path.includes('/preview-en') ||
      path.includes('/preview-edpb-en') ||
      path.includes('/export-i18n') ||
      path.includes('/export-en') ||
      path.includes('/export.zip') ||
      path.includes('/export.pdf') ||
      path.includes('/smart-discover') ||
      path.includes('/probe-preview')
    const timeoutMs = isAuthOrProbe ? 12000 : isLongReport ? 240000 : 90000
    const ctrl = new AbortController()
    const timer = globalThis.setTimeout(() => ctrl.abort(), timeoutMs)
    let res: Response
    try {
      res = await fetch(url, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: ctrl.signal,
      })
    } catch (err) {
      // 网络断开、超时或请求被中止：浏览器给的是英文（Failed to fetch / AbortError），界面上写中文
      const isAbort = err instanceof DOMException && err.name === 'AbortError'
      throw new ApiError(0, isAbort ? '服务响应超时，请稍后重试' : '网络连接中断，请稍后重试')
    } finally {
      globalThis.clearTimeout(timer)
    }
    if (res.status === 401 && !path.startsWith('/auth/')) {
      setToken(null)
      onUnauthorized()
    }
    if (!res.ok) {
      let message = `请求未完成（状态码 ${res.status}），请稍后重试`
      try {
        message = detailToMessage((await res.json()).detail, message)
      } catch {
        /* 非 JSON 响应 */
      }
      throw new ApiError(res.status, message)
    }
    return (await res.json()) as T
  }

  return {
    token,
    setToken,
    get: <T>(path: string) => request<T>('GET', path),
    post: <T>(path: string, body?: unknown) => request<T>('POST', path, body),
    put: <T>(path: string, body?: unknown) => request<T>('PUT', path, body),
    patch: <T>(path: string, body?: unknown) => request<T>('PATCH', path, body),
    delete: <T>(path: string) => request<T>('DELETE', path),
    login: (email: string, password: string) =>
      request<TokenResponse>('POST', `/auth/${side}/login`, { email, password }),
    me: () => request<UserOut>('GET', `/${side}/me`),
  }
}

// ---------- 采集与文档库(管理端) ----------

export interface SiteOut {
  terms_approval_scope?: 'legacy' | 'development' | 'production'
  can_crawl?: boolean
  id: string
  country_code: string
  publisher: string
  language: string
  document_type: string
  entry_url: string
  strategy: string
  config: Record<string, unknown>
  enabled: boolean
  interval_hours: number
  next_run_at: string | null
  last_run_at: string | null
  last_status: string | null
  consecutive_failures: number
  attention: string | null
  terms_status: 'pending' | 'approved' | 'rejected'
  terms_url: string | null
  terms_note: string | null
  terms_decided_at: string | null
  document_count: number
  sample_titles: string[]
  doc_types?: string[]
  latest_discovered_at?: string | null
  manual_check_mode?: boolean
  manual_checked_at?: string | null
  manual_next_due_at?: string | null
  manual_due?: boolean
}

export interface RunOut {
  id: string
  trigger: string
  started_at: string
  finished_at: string | null
  status: string
  pages_read: number
  links_found: number
  documents_new: number
  versions_new: number
  errors: number
  message: string | null
}

export type RegulatoryDomain = 'personal_data' | 'cybersecurity' | 'telecom' | 'vehicle'

export interface DomainCoverageCell {
  domain: RegulatoryDomain
  label: string
  doc_count: number
  site_count: number
  status: 'covered' | 'docs_only' | 'site_only' | 'missing'
  sample_publishers: string[]
}

export interface CountryCoverageRow {
  country_code: string
  country_name: string
  total_docs: number
  total_monitor_sites: number
  index_site_count: number
  manual_site_count: number
  covered_domains: number
  missing_domains: RegulatoryDomain[]
  domains: Record<RegulatoryDomain, DomainCoverageCell>
}

export interface CoverageMatrixOut {
  total_countries: number
  fully_covered_countries: number
  gap_countries: number
  rows: CountryCoverageRow[]
}

export interface PreviewLinkOut {
  title: string
  url: string
}

export interface SiteConfigPayload {
  keywords: string[]
  extensions: string[]
  link_selector: string
  next_selector: string | null
  max_pages: number
  max_candidates: number
  allow_extensionless_html: boolean
  regulatory_domains: RegulatoryDomain[]
  country_name_zh?: string | null
  country_name_orig?: string | null
  manual_check_mode: boolean
  manual_check_interval_days: number
  manual_checked_at?: string | null
  manual_check_reason?: string | null
}

export interface ProbePreviewOut {
  entry_url: string
  final_url: string
  reachable: boolean
  robots_allowed: boolean
  probe_status: 'reachable_index' | 'reachable_direct' | 'manual_recommended' | 'unreachable' | 'blocked'
  probe_summary: string
  recommended_strategy: 'DIRECT' | 'INDEX_PAGE' | 'EGAZETTE'
  recommended_manual_mode: boolean
  suggested_config: SiteConfigPayload
  preview_links: PreviewLinkOut[]
  total_matched_links: number
  page_title: string | null
}

export interface ExpectedLawItem {
  domain: RegulatoryDomain
  domain_label: string
  law_name_zh: string
  law_name_orig: string
  authority_zh: string
  already_in_library: boolean
}

export interface SmartSourceCandidate {
  domain: RegulatoryDomain
  domain_label: string
  regulatory_domains: RegulatoryDomain[]
  publisher: string
  publisher_orig: string
  entry_url: string
  final_url: string
  terms_url: string | null
  language: string
  document_type: 'LAW' | 'REGULATION' | 'GUIDANCE' | 'STANDARD' | 'FORM' | 'OTHER'
  strategy: 'DIRECT' | 'INDEX_PAGE' | 'EGAZETTE'
  config: SiteConfigPayload
  recommended_manual_mode: boolean
  probe_status:
    | 'reachable_index'
    | 'reachable_direct'
    | 'manual_recommended'
    | 'unreachable'
    | 'rejected_non_official'
    | 'not_probed'
  probe_summary: string
  preview_links: PreviewLinkOut[]
  total_matched_links: number
  expected_core_laws: string[]
  rationale: string
  already_exists: boolean
  selected_by_default: boolean
}

export interface SmartDiscoverOut {
  country_code: string
  country_name_zh: string
  country_name_orig: string
  existing_coverage: CountryCoverageRow
  candidates: SmartSourceCandidate[]
  expected_laws: ExpectedLawItem[]
  notice: string
}

export interface SmartApplyOut {
  created: SiteOut[]
  skipped: Array<{ publisher: string; entry_url: string; reason: string }>
  summary: string
}

export interface VersionOut {
  id: string
  version_no: number
  content_hash: string
  size_bytes: number
  mime_type: string
  fetched_at: string
  state: string
  page_count: number | null
  char_count: number | null
  parse_strategy: string | null
  error: string | null
  text_source: 'text_layer' | 'ocr'
  ocr_confidence: number | null
  ocr_required: boolean
  review_status: 'pending_review' | 'approved' | 'rejected'
  check_note?: string | null  // 扫描件识别质量检查的结论
  official_number: string | null
  version_label: string | null
  published_date: string | null
  effective_date: string | null
  repealed_date: string | null
  legal_status: string
  metadata_source: string | null
}

export interface DocumentOut {
  safety_hold?: boolean
  safety_note?: string | null
  id: string
  site_id: string
  country_code: string
  source_url: string
  title: string
  title_zh?: string | null
  business_topic?: string | null
  business_weight?: string | null
  language: string
  document_type: string
  discovered_at: string
  last_checked_at: string | null
  last_error: string | null
  instrument_family: string | null
  instrument_kind: string | null
  relevance: 'relevant' | 'related' | 'out_of_scope' | 'irrelevant' | 'needs_review'
  relevance_note: string | null
  relevance_source?: 'rule' | 'llm' | 'manual'
  latest_version: VersionOut | null
}

export interface DocumentDetail extends DocumentOut {
  versions: VersionOut[]
}

export interface ClauseOut {
  id: string
  ordinal: number
  clause_number: string | null
  heading: string | null
  section_path: string | null
  original_text: string
  page_start: number | null
  page_end: number | null
  language: string
  ocr_required: boolean
  needs_review: boolean
  translated_text?: string | null
  translation_passed?: boolean | null
}

export interface EventOut {
  step: string
  status: string
  message: string | null
  created_at: string
}

// 界面一律用中文业务用语,不暴露枚举值
export const TERMS_LABEL: Record<string, string> = {
  pending: '待确认',
  approved: '已确认可采集',
  rejected: '已否决',
}
export const RUN_STATUS_LABEL: Record<string, string> = {
  running: '运行中',
  success: '成功',
  partial: '部分成功',
  failed: '失败',
  skipped: '已跳过',
}
export const VERSION_STATE_LABEL: Record<string, string> = {
  downloaded: '已下载，待解析条款',
  parsed: '已入库',
  needs_ocr: '扫描件，待识别文字',
  failed: '条款解析未完成',
}
export const DOC_TYPE_LABEL: Record<string, string> = {
  LAW: '法律',
  REGULATION: '法规',
  GUIDANCE: '监管指南',
  STANDARD: '标准',
  ADMISSION: '准入申报材料',
  FORM: '申报表',
  OTHER: '其他',
}

const DOC_TYPE_EXTRA_LABEL: Record<string, string> = {
  ...DOC_TYPE_LABEL,
  ACT: '法律',
  SUBSIDIARY: '法规',
  DECREE: '法规',
  RULE: '法规',
  ORDER: '法规',
  GUIDELINE: '监管指南',
  NOTICE: '监管指南',
  CIRCULAR: '监管指南',
}

export function formatDocTypeZh(raw: string | null | undefined, fallback = '其他文件'): string {
  const s = String(raw || '').trim()
  if (!s) return '未分类'
  const k = s.toUpperCase()
  return DOC_TYPE_EXTRA_LABEL[k] || (/[\u4e00-\u9fff]/.test(s) ? s : fallback)
}
export const STRATEGY_LABEL: Record<string, string> = {
  INDEX_PAGE: '目录页发现',
  DIRECT: '直接链接',
  EGAZETTE: '电子宪报检索发现',
}
export const PARSE_STRATEGY_LABEL: Record<string, string> = {
  numbered: '按条款编号',
  chunk: '按篇幅分块（原文无可靠条款编号）',
  page: '按页（未识别到编号）',
  paragraph: '按段落（未识别到编号）',
  line: '按行（网页）',
}
export const LEGAL_STATUS_LABEL: Record<string, string> = {
  unknown: '有效状态未标注',
  in_force: '现行有效',
  amended: '已被修订',
  repealed: '已废止',
  draft: '草案（尚未生效）',
}

/** 下载文件名以服务端给的为准（全站统一“项目或国家_文件名”）；服务端没给时用 fallback */
export function serverFilename(res: Response, fallback: string): string {
  const m = /filename\*=UTF-8''([^;]+)/i.exec(res.headers.get('content-disposition') || '')
  return m ? decodeURIComponent(m[1]) : fallback
}

/** 全站统一的时间显示：按本机时区，“2026-11-07 15:32”；only='date' 只到日期。后端给的是带时区的 ISO 时间。 */
export function localTime(value: string | null | undefined, only?: 'date'): string {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return value
  const p = (n: number) => String(n).padStart(2, '0')
  const day = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
  return only === 'date' ? day : `${day} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export type HostReportLang =
  | 'en'
  | 'fr'
  | 'de'
  | 'es'
  | 'pt'
  | 'it'
  | 'nl'
  | 'id'
  | 'tr'
  | 'pl'
  | 'ja'
  | 'ko'
  | 'th'
  | 'vi'
  | 'ar'
  | 'ru'

export type ForeignReportLang = HostReportLang
export type ReportOutputLang = 'zh' | ForeignReportLang

export const HOST_REPORT_LANGUAGES: Array<{ code: HostReportLang; nameZh: string; native: string }> = [
  { code: 'en', nameZh: '英语', native: 'English' },
  { code: 'fr', nameZh: '法语', native: 'Français' },
  { code: 'de', nameZh: '德语', native: 'Deutsch' },
  { code: 'es', nameZh: '西班牙语', native: 'Español' },
  { code: 'pt', nameZh: '葡萄牙语', native: 'Português' },
  { code: 'it', nameZh: '意大利语', native: 'Italiano' },
  { code: 'nl', nameZh: '荷兰语', native: 'Nederlands' },
  { code: 'id', nameZh: '印尼语', native: 'Bahasa Indonesia' },
  { code: 'tr', nameZh: '土耳其语', native: 'Türkçe' },
  { code: 'pl', nameZh: '波兰语', native: 'Polski' },
  { code: 'ja', nameZh: '日语', native: '日本語' },
  { code: 'ko', nameZh: '韩语', native: '한국어' },
  { code: 'th', nameZh: '泰语', native: 'ภาษาไทย' },
  { code: 'vi', nameZh: '越南语', native: 'Tiếng Việt' },
  { code: 'ar', nameZh: '阿拉伯语', native: 'العربية' },
  { code: 'ru', nameZh: '俄语', native: 'Русский' },
]

const HOST_LANG_BY_KEY: Record<string, HostReportLang> = {
  EN_LANG: 'en', SG: 'en', 新加坡: 'en', GB: 'en', 英国: 'en', US: 'en', 美国: 'en', AU: 'en', 澳大利亚: 'en', NZ: 'en', 新西兰: 'en',
  IE: 'en', 爱尔兰: 'en', CA: 'en', 加拿大: 'en', IN: 'en', 印度: 'en', PH: 'en', 菲律宾: 'en', ZA: 'en', 南非: 'en', NG: 'en', 尼日利亚: 'en',
  KE: 'en', 肯尼亚: 'en', GH: 'en', 加纳: 'en', PK: 'en', 巴基斯坦: 'en', BD: 'en', 孟加拉国: 'en', LK: 'en', 斯里兰卡: 'en',
  MY: 'en', 马来西亚: 'en', EU: 'en', 欧盟: 'en', SE: 'en', 瑞典: 'en', DK: 'en', 丹麦: 'en', FI: 'en', 芬兰: 'en', NO: 'en', 挪威: 'en',
  IS: 'en', 冰岛: 'en', MT: 'en', 马耳他: 'en', CY: 'en', 塞浦路斯: 'en', IL: 'en', 以色列: 'en', HK: 'en', 中国香港: 'en',
  FR: 'fr', 法国: 'fr', MA: 'fr', 摩洛哥: 'fr', BE: 'fr', 比利时: 'fr', LU: 'fr', 卢森堡: 'fr', MC: 'fr', 摩纳哥: 'fr', SN: 'fr', 塞内加尔: 'fr', CI: 'fr', 科特迪瓦: 'fr', CM: 'fr', 喀麦隆: 'fr',
  DE: 'de', 德国: 'de', AT: 'de', 奥地利: 'de', CH: 'de', 瑞士: 'de', LI: 'de', 列支敦士登: 'de',
  ES: 'es', 西班牙: 'es', MX: 'es', 墨西哥: 'es', AR: 'es', 阿根廷: 'es', CL: 'es', 智利: 'es', CO: 'es', 哥伦比亚: 'es', PE: 'es', 秘鲁: 'es', UY: 'es', 乌拉圭: 'es', CR: 'es', 哥斯达黎加: 'es', PA: 'es', 巴拿马: 'es', EC: 'es', 厄瓜多尔: 'es', VE: 'es', 委内瑞拉: 'es', BO: 'es', 玻利维亚: 'es', PY: 'es', 巴拉圭: 'es', DO: 'es', 多米尼加: 'es', CU: 'es', 古巴: 'es', GT: 'es', 危地马拉: 'es',
  PT: 'pt', 葡萄牙: 'pt', BR: 'pt', 巴西: 'pt', AO: 'pt', 安哥拉: 'pt', MZ: 'pt', 莫桑比克: 'pt', MO: 'pt', 中国澳门: 'pt',
  IT: 'it', 意大利: 'it',
  NL: 'nl', 荷兰: 'nl',
  ID: 'id', 印度尼西亚: 'id', 印尼: 'id',
  TR: 'tr', 土耳其: 'tr', AZ: 'tr', 阿塞拜疆: 'tr',
  PL: 'pl', 波兰: 'pl',
  JP: 'ja', 日本: 'ja',
  KR: 'ko', 韩国: 'ko',
  TH: 'th', 泰国: 'th',
  VN: 'vi', 越南: 'vi',
  AR_LANG: 'ar', TN: 'ar', 突尼斯: 'ar', EG: 'ar', 埃及: 'ar', LB: 'ar', 黎巴嫩: 'ar', AE: 'ar', 阿联酋: 'ar', SA: 'ar', 沙特阿拉伯: 'ar', 沙特: 'ar', QA: 'ar', 卡塔尔: 'ar', KW: 'ar', 科威特: 'ar', OM: 'ar', 阿曼: 'ar', BH: 'ar', 巴林: 'ar', JO: 'ar', 约旦: 'ar', DZ: 'ar', 阿尔及利亚: 'ar', IQ: 'ar', 伊拉克: 'ar', LY: 'ar', 利比亚: 'ar', SY: 'ar', 叙利亚: 'ar', YE: 'ar', 也门: 'ar',
  RU: 'ru', 俄罗斯: 'ru', KZ: 'ru', 哈萨克斯坦: 'ru', KG: 'ru', 吉尔吉斯斯坦: 'ru', UZ: 'ru', 乌兹别克斯坦: 'ru', TJ: 'ru', 塔吉克斯坦: 'ru', TM: 'ru', 土库曼斯坦: 'ru', BY: 'ru', 白俄罗斯: 'ru',
}

export function inferHostLanguage(recipient?: string | null, source?: string | null): HostReportLang {
  for (const raw of [recipient, source]) {
    const key = String(raw || '').trim()
    if (!key) continue
    const up = key.toUpperCase()
    if (up === 'CN' || key === '中国') continue
    const hit = HOST_LANG_BY_KEY[up] || HOST_LANG_BY_KEY[key]
    if (hit) return hit
  }
  return 'en'
}
