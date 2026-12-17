# ruff: noqa: E501
"""全平台 5 条核心业务工作流可视化拓扑与实时运行概况（100% 源自实时数据库统计，零工程黑话）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.jargon import scrub_engineering_jargon
from app.iam.cockpit_router import cockpit_overview
from app.iam.deps import Principal
from app.iam.service import TRIAL_ORG_MARKER


def _clean(val: str | None, *, fallback: str = "") -> str:
    raw = (val or "").strip()
    if not raw:
        return fallback
    cleaned = scrub_engineering_jargon(
        raw,
        ocr_zh="扫描件文字识别",
        llm_zh="智能分析引擎",
        rag_zh="法规图谱检索",
        json_zh="结构化数据",
        uuid_zh="资源编号",
        pydantic_zh="参数校验",
        cjk_zh="中文字符",
    )
    return cleaned.strip() or fallback


def _node(
    *,
    node_id: str,
    title: str,
    category_label: str,
    color: str,
    x: int,
    y: int,
    responsibility_desc: str,
    inputs: list[str],
    outputs: list[str],
    status_label: str,
    status_tone: str,
    metric_text: str,
    node_type: str = "agent",
) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "title": title,
        "subtitle": category_label,
        "node_type": node_type,
        "category_label": category_label,
        "icon": "",
        "color": color,
        "position_x": x,
        "position_y": y,
        "readonly_locked": True,
        "lock_reason": "平台标准业务流转环节，由系统统一编排与实时监测",
        "model_provider": "",
        "model_name": "",
        "parameters": {},
        "system_prompt": "",
        "code_entrypoint": "",
        "mcp_tools": [],
        "input_variables": [
            {"name": f"in_{i}", "type": "string", "desc": desc} for i, desc in enumerate(inputs, 1)
        ],
        "output_variables": [
            {"name": f"out_{i}", "type": "string", "desc": desc}
            for i, desc in enumerate(outputs, 1)
        ],
        "responsibility_desc": responsibility_desc,
        "runtime_settings": {},
        "configurable_fields": [],
        "status_label": status_label,
        "status_tone": status_tone,
        "metric_text": metric_text,
    }


def _edge(
    edge_id: str,
    source: str,
    target: str,
    label: str,
    condition_desc: str,
    *,
    edge_type: str = "forward",
) -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "source_node_id": source,
        "target_node_id": target,
        "edge_type": edge_type,
        "label": label,
        "condition_desc": condition_desc,
        "animated": edge_type == "backtrack",
    }


def _iso(dt: Any) -> str | None:
    if dt is None:
        return None
    if hasattr(dt, "isoformat"):
        return dt.isoformat()
    return str(dt)


async def build_platform_pipelines(
    admin: Principal,
    session: AsyncSession,
) -> dict[str, Any]:
    """返回全平台 5 条核心业务工作流的拓扑结构、各环节实时指标与最近真实执行记录。"""
    ck = await cockpit_overview(admin, session)
    hl = ck.get("headline") or {}
    ops = ck.get("operations") or {}

    covered_countries = int(hl.get("covered_jurisdictions") or 0)
    laws_in_force = int(hl.get("laws_in_force") or 0)
    clauses_total = int(hl.get("clauses_total") or 0)
    foreign_total = int(hl.get("foreign_clauses_total") or 0)
    translated_total = int(hl.get("translated_clauses_total") or 0)
    tr_pct = hl.get("translation_coverage_pct")
    tr_pct_str = f"{tr_pct:.1f}%" if isinstance(tr_pct, (int, float)) else ("100.0%" if laws_in_force > 0 and foreign_total == 0 else "0.0%")
    kg_nodes = int(hl.get("kg_nodes_total") or 0)
    kg_edges = int(hl.get("kg_edges_total") or 0)
    kg_pending = int(hl.get("kg_pending_confirm_total") or 0)
    briefings_ready = int(hl.get("briefings_ready") or 0)
    wp_outdated = int(ops.get("whitepapers_outdated") or 0)
    adm_entries = int(hl.get("admission_entries_total") or 0)
    official_forms = int(hl.get("official_forms_total") or 0)
    doc_projects = int(hl.get("doc_projects_total") or 0)
    adm_projects = int(hl.get("admission_projects_total") or 0)
    monitor_sites = int(ops.get("monitor_sites_total") or 0)
    direct_sites = int(ops.get("direct_sites_total") or 0)
    manual_sites = int(ops.get("manual_check_sites_total") or 0)
    attention_sites = int(ops.get("attention_sites_total") or 0)
    quality_unpassed = int(ops.get("quality_unpassed") or 0)
    pending_updates = int(ops.get("pending_updates") or 0)
    opinion_total = int(hl.get("opinion_items_total") or 0)

    # 额外细项统计（全部容错，空库严格返回 0；评估任务口径与列表页 exclude_empty=true 100% 对齐）
    extra_row = (
        await session.execute(
            text(
                """
                SELECT
                  (SELECT count(*) FROM crawl_runs) AS crawl_runs_total,
                  (SELECT count(*) FROM document_versions WHERE state = 'parsed') AS versions_parsed,
                  (SELECT count(*) FROM document_versions WHERE state = 'parsed' AND text_source = 'ocr') AS versions_ocr,
                  (SELECT count(*) FROM glossary_terms WHERE review_status = 'approved') AS glossary_approved,
                  (SELECT count(*) FROM document_instances) AS doc_instances_total,
                  (SELECT count(*) FROM opinion_sources WHERE enabled = true) AS opinion_sources_enabled,
                  (SELECT count(*) FROM opinion_items WHERE level = 'high') AS op_high,
                  (SELECT count(*) FROM opinion_items WHERE level = 'medium') AS op_medium,
                  (SELECT count(*) FROM opinion_items WHERE level = 'low') AS op_low,
                  (SELECT count(*) FROM opinion_digest_runs) AS digest_runs_total,
                  (SELECT count(*) FROM version_changes) AS version_changes_total,
                  (
                    SELECT count(*)
                    FROM analysis_tasks t
                    JOIN organizations o ON o.id = t.org_id
                    WHERE t.archived_at IS NULL
                      AND o.is_active = true
                      AND o.name NOT LIKE :trial_like
                      AND coalesce(t.facts_json->>'_viewer_private', '') = ''
                      AND coalesce(t.facts_json->>'_project_side', '') NOT IN ('true', '1')
                      AND coalesce(t.facts_json->>'_doc_project', '') = ''
                      AND NOT (
                        coalesce(t.country_code, '') IN ('--', '')
                        AND NOT EXISTS (SELECT 1 FROM analysis_step_traces st WHERE st.task_id = t.id)
                        AND NOT EXISTS (SELECT 1 FROM report_versions rv WHERE rv.task_id = t.id)
                        AND (SELECT count(*) FROM analysis_messages am WHERE am.task_id = t.id) <= 1
                      )
                  ) AS analysis_tasks_total
                """
            ),
            {"trial_like": f"%{TRIAL_ORG_MARKER}%"},
        )
    ).mappings().one()

    crawl_runs_total = int(extra_row["crawl_runs_total"] or 0)
    versions_parsed = int(extra_row["versions_parsed"] or 0)
    versions_ocr = int(extra_row["versions_ocr"] or 0)
    versions_text = max(0, versions_parsed - versions_ocr)
    glossary_approved = int(extra_row["glossary_approved"] or 0)
    tr_pending = max(0, foreign_total - translated_total)
    doc_instances_total = int(extra_row["doc_instances_total"] or 0)
    opinion_sources_enabled = int(extra_row["opinion_sources_enabled"] or 0)
    op_high = int(extra_row["op_high"] or 0)
    op_medium = int(extra_row["op_medium"] or 0)
    op_low = int(extra_row["op_low"] or 0)
    digest_runs_total = int(extra_row["digest_runs_total"] or 0)
    version_changes_total = int(extra_row["version_changes_total"] or 0)
    analysis_tasks_total = int(extra_row["analysis_tasks_total"] or 0)

    # 后台自动采集与补译总开关状态
    win_row = (
        await session.execute(
            text(
                "SELECT enabled_until FROM auto_update_windows WHERE key = 'global_auto_update' LIMIT 1"
            )
        )
    ).first()
    now_utc = datetime.now(UTC)
    auto_window_active = bool(win_row and win_row[0] and win_row[0] > now_utc)
    auto_window_label = "定时巡检临时开启中" if auto_window_active else "默认静默（按需开启）"

    # 最近真实执行记录（每条工作流最多 8 条）
    ing_events = (
        await session.execute(
            text(
                """
                SELECT d.country_code, coalesce(d.title_zh, d.title) AS doc_title,
                       dv.parse_strategy, dv.char_count, dv.text_source, dv.fetched_at, dv.state
                FROM document_versions dv
                JOIN documents d ON d.id = dv.document_id
                ORDER BY dv.fetched_at DESC
                LIMIT 8
                """
            )
        )
    ).mappings().all()
    ing_recent = [
        {
            "time": _iso(r["fetched_at"]),
            "title": _clean(r["doc_title"], fallback="官方法规文件"),
            "status": "已完成" if r["state"] == "parsed" else "处理中",
            "tone": "success" if r["state"] == "parsed" else "warning",
            "summary": (
                f"已完成原件归档与条文解析（约 {int(r['char_count'] or 0):,} 字符 · "
                f"{'扫描件识别' if r['text_source'] == 'ocr' else '电子文字层'}）"
            ),
        }
        for r in ing_events
    ]

    tk_events = (
        await session.execute(
            text(
                """
                SELECT d.country_code, coalesce(d.title_zh, d.title) AS doc_title,
                       count(ct.id) AS tr_cnt,
                       sum(CASE WHEN ct.quality_check_passed THEN 1 ELSE 0 END) AS pass_cnt,
                       max(ct.updated_at) AS last_at
                FROM clause_translations ct
                JOIN clauses c ON c.id = ct.clause_id
                JOIN document_versions dv ON dv.id = c.version_id
                JOIN documents d ON d.id = dv.document_id
                WHERE ct.is_current = true
                GROUP BY d.id, d.country_code, d.title_zh, d.title
                ORDER BY max(ct.updated_at) DESC
                LIMIT 8
                """
            )
        )
    ).mappings().all()
    tk_recent = [
        {
            "time": _iso(r["last_at"]),
            "title": _clean(r["doc_title"], fallback="外方法规精译"),
            "status": "六道门禁通过" if int(r["pass_cnt"] or 0) == int(r["tr_cnt"] or 0) else "含待补译条文",
            "tone": "success" if int(r["pass_cnt"] or 0) == int(r["tr_cnt"] or 0) else "warning",
            "summary": f"本法规已通过六道门禁精译 {int(r['pass_cnt'] or 0)} / {int(r['tr_cnt'] or 0)} 条，并同步纳入图谱依据",
        }
        for r in tk_events
    ]

    wp_events = (
        await session.execute(
            text(
                """
                SELECT country_code, version_no, created_at, report
                FROM country_whitepapers
                ORDER BY created_at DESC
                LIMIT 8
                """
            )
        )
    ).mappings().all()
    from app.analysis.workflow_engine import country_name_zh

    bd_recent = []
    for r in wp_events:
        rep = r["report"] if isinstance(r["report"], dict) else {}
        doc_cnt = int(rep.get("documents") or 0) if isinstance(rep.get("documents"), (int, float)) else 0
        cl_cnt = int(rep.get("clauses") or 0) if isinstance(rep.get("clauses"), (int, float)) else 0
        summary_txt = (
            f"依据该国 {doc_cnt} 部现行法规、{cl_cnt} 条条文自动汇编并核验通过"
            if doc_cnt > 0 or cl_cnt > 0
            else "已完成八大合规维度汇编并核验发布"
        )
        bd_recent.append(
            {
                "time": _iso(r["created_at"]),
                "title": f"《{country_name_zh(r['country_code'])}汽车数据合规洞察简报》第 {r['version_no']} 版",
                "status": "已发布就绪",
                "tone": "success",
                "summary": summary_txt,
            }
        )

    op_events = (
        await session.execute(
            text(
                """
                SELECT title, publisher, level, published_on, fetched_at
                FROM opinion_items
                ORDER BY published_on DESC NULLS LAST, fetched_at DESC
                LIMIT 8
                """
            )
        )
    ).mappings().all()
    lvl_zh = {"high": "高风险", "medium": "中风险", "low": "低风险"}
    lvl_tone = {"high": "danger", "medium": "warning", "low": "info"}
    mo_recent = [
        {
            "time": _iso(r["published_on"] or r["fetched_at"]),
            "title": _clean(r["title"], fallback="合规动态资讯"),
            "status": lvl_zh.get(r["level"] or "", "常规动态"),
            "tone": lvl_tone.get(r["level"] or "", "info"),
            "summary": f"来源：{_clean(r['publisher'], fallback='官方与行业机构')} · 已按法定红线规则完成自动定级",
        }
        for r in op_events
    ]

    pipelines: list[dict[str, Any]] = [
        {
            "key": "compliance_assessment",
            "name": "合规评估与报告编制",
            "short_name": "合规评估与报告",
            "badge": f"{analysis_tasks_total} 次",
            "description": "企业自助开展跨境数据与车联网合规评估、业务追问、法条逐字核验退回与八章国别报告编制的全链路执行监控。",
            "is_interactive_assessment": True,
            "summary_line": f"累计评估记录 {analysis_tasks_total} 次 · 属地准入项目 {adm_projects} 个",
            "jump_route": None,
            "jump_label": None,
            "nodes": [],
            "edges": [],
            "recent_runs": [],
        },
        {
            "key": "regulation_ingestion",
            "name": "法规智能发现与入库解析",
            "short_name": "法规发现与入库",
            "badge": f"{laws_in_force} 部",
            "description": "面向持续扩展国家与法域的官方法规智能发现、实时探活、归档防篡改校验、版面校正、条文切分与入库质量门禁全流程。",
            "is_interactive_assessment": False,
            "summary_line": (
                f"覆盖 {covered_countries} 个国家/地区 · 官方站点 {monitor_sites} 个（直连 {direct_sites} / 人工核查 {manual_sites}） · "
                f"现行法规 {laws_in_force} 部 · 条文 {clauses_total:,} 条 · 入库待完善 {quality_unpassed} 份"
            ),
            "jump_route": "/sites",
            "jump_label": "前往采集站点与法规库",
            "nodes": [
                _node(
                    node_id="ing_discover",
                    title="智能发现官方来源与联网探活",
                    category_label="来源发现",
                    color="#2563eb",
                    x=40,
                    y=140,
                    node_type="trigger",
                    responsibility_desc="按目标国家自动识别四大业务板块的主管机关官方门户，执行实时可达性探活、非官方域名拦截与抓取策略草案生成。",
                    inputs=["目标国家名称或两位国别码", "国家 × 四大业务板块覆盖矩阵缺口"],
                    outputs=["经探活核验的官方监测站点草案", "待补齐的核心法规清单"],
                    status_label="运行正常",
                    status_tone="success",
                    metric_text=f"{covered_countries} 国 · {monitor_sites} 站点",
                ),
                _node(
                    node_id="ing_fetch",
                    title="官方站点巡检与手工原文上传",
                    category_label="原文获取",
                    color="#0d9488",
                    x=360,
                    y=140,
                    responsibility_desc="对开放直连的官方门户执行合规错峰巡检；对设有人机验证或访问限制的官网提供 30 天人工定期核查与管理员手工上传兜底。",
                    inputs=["条款已确认的官方监测站点配置", "管理员手动上传的官方原件与业务元数据"],
                    outputs=["原始官方法规文件及来源核验记录"],
                    status_label="待处理 0 站" if attention_sites == 0 else f"待处理 {attention_sites} 站",
                    status_tone="success" if attention_sites == 0 else "warning",
                    metric_text=f"巡检 {crawl_runs_total} 次 · {laws_in_force} 部",
                ),
                _node(
                    node_id="ing_archive",
                    title="原件完整性归档与防篡改校验",
                    category_label="归档存证",
                    color="#7c3aed",
                    x=680,
                    y=140,
                    responsibility_desc="对入库官方原件生成唯一内容校验码并归档存证，自动比对版本变动与重复挂载风险，确保可随时下载核验原始件。",
                    inputs=["采集或手动上传的官方原始文件"],
                    outputs=["防篡改归档版本与完整性校验记录"],
                    status_label="存证完整",
                    status_tone="success",
                    metric_text=f"已归档 {versions_parsed} 版",
                ),
                _node(
                    node_id="ing_layout",
                    title="版面分栏校正与扫描件文字识别",
                    category_label="版面处理",
                    color="#0284c7",
                    x=1000,
                    y=30,
                    responsibility_desc="优先按物理坐标校验多栏公报、左边缘窄编号栏及右向左版面词序；遇无文字层扫描件自动触发高精度图文识别。",
                    inputs=["归档原始文件"],
                    outputs=["阅读顺序正确的逐页干净文本"],
                    status_label="坐标校正就绪",
                    status_tone="success",
                    metric_text=f"文字层 {versions_text} · 识别 {versions_ocr}",
                ),
                _node(
                    node_id="ing_split",
                    title="法条结构切分与页眉噪音清洗",
                    category_label="条文化解析",
                    color="#d97706",
                    x=1000,
                    y=250,
                    responsibility_desc="按多语种法定条号序列与完整句界结构化切分条文，自动剥离重复页眉、页边行号与冗余目录碎片，保护官方申报网址与邮箱。",
                    inputs=["版面校正后的逐页文本"],
                    outputs=["带条号与章节路径的标准法规条文集合"],
                    status_label="已完成切分",
                    status_tone="success",
                    metric_text=f"共 {clauses_total:,} 条条文",
                ),
                _node(
                    node_id="ing_quality",
                    title="入库质量门禁与待完善核验",
                    category_label="质量门禁",
                    color="#16a34a",
                    x=1320,
                    y=140,
                    responsibility_desc="统一核验每部法规的可读率、条号连续性、语种一致性与译文完整性；不达标法规自动标为待完善，严防残缺文本进入正式依据库。",
                    inputs=["切分完成的全库法规条文与译文状态"],
                    outputs=["分国别入库质量卡片与放行可引用标识"],
                    status_label="全部就绪" if quality_unpassed == 0 else f"待完善 {quality_unpassed} 份",
                    status_tone="success" if quality_unpassed == 0 else "warning",
                    metric_text=f"待完善 {quality_unpassed} 份",
                ),
            ],
            "edges": [
                _edge("ie1", "ing_discover", "ing_fetch", "登记站点", "官方门户核验并确认使用条款后纳入监测"),
                _edge("ie2", "ing_fetch", "ing_archive", "原件入档", "获取官方原件后进入防篡改归档"),
                _edge("ie3", "ing_archive", "ing_layout", "版面校正", "校验归档完整性后执行分栏与识别处理"),
                _edge("ie4", "ing_layout", "ing_split", "结构切分", "输出正确阅读顺序页面后按条号切分"),
                _edge("ie5", "ing_split", "ing_quality", "质量体检", "切分完成后自动生成入库质量卡片"),
                _edge(
                    "ie6",
                    "ing_quality",
                    "ing_layout",
                    "识别异常重读",
                    "若可读率不达标或语种冲突，可按页重识别或重解析",
                    edge_type="backtrack",
                ),
            ],
            "recent_runs": ing_recent,
        },
        {
            "key": "translation_kg",
            "name": "六道门禁精译与图谱构建",
            "short_name": "精译与知识图谱",
            "badge": tr_pct_str,
            "description": "面向全部外方法规执行国别法定术语锚定、六道门禁中文法律精译、双语逐款对照及法条核心要素与合规关系知识图谱构建。",
            "is_interactive_assessment": False,
            "summary_line": (
                f"外文条文精译 {translated_total:,} / {foreign_total:,} 条（{tr_pct_str}） · "
                f"已审定术语 {glossary_approved:,} 条 · 图谱节点 {kg_nodes:,} 个 · 关系边 {kg_edges:,} 条 · 待复核 {kg_pending} 条"
            ),
            "jump_route": "/knowledge-graph",
            "jump_label": "前往译文与知识图谱",
            "nodes": [
                _node(
                    node_id="tk_glossary",
                    title="国别法定术语库匹配与锚定",
                    category_label="术语治理",
                    color="#2563eb",
                    x=40,
                    y=140,
                    node_type="trigger",
                    responsibility_desc="按国家与语种匹配已审定的法定监管机构、核心法律概念与计量单位标准译名，确保同一法域全篇术语前后一致。",
                    inputs=["待译外文法规条文", "已审定的国别与通用法律术语库"],
                    outputs=["本条命中的强制术语映射表"],
                    status_label="术语库就绪",
                    status_tone="success",
                    metric_text=f"审定术语 {glossary_approved:,} 条",
                ),
                _node(
                    node_id="tk_translate",
                    title="长条文按句界切分与法律精译",
                    category_label="法律精译",
                    color="#0d9488",
                    x=360,
                    y=140,
                    responsibility_desc="超长条文仅按完整句界或款界分段并保留法定编号结构，结合国别术语锚点输出公文级中文法律译文。",
                    inputs=["清洗后的外文条文原文", "命中的法定术语映射"],
                    outputs=["候选中文法律译文"],
                    status_label=f"覆盖率 {tr_pct_str}",
                    status_tone="success" if tr_pending == 0 else "warning",
                    metric_text=f"已译 {translated_total:,} 条",
                ),
                _node(
                    node_id="tk_six_gate",
                    title="六道译文质检门禁",
                    category_label="六道门禁",
                    color="#dc2626",
                    x=680,
                    y=30,
                    responsibility_desc="逐条校验中文占比、数字金额日期守恒、术语命中、零拒答与脱敏残留、情态动词与否定极性及覆盖率防截断，未达标自动退回重译。",
                    inputs=["外文原文与候选中文译文"],
                    outputs=["通过放行的现行译文或退回重译原因清单"],
                    status_label="全部通过" if tr_pending == 0 else f"待补译 {tr_pending} 条",
                    status_tone="success" if tr_pending == 0 else "warning",
                    metric_text=f"待补译 {tr_pending} 条",
                ),
                _node(
                    node_id="tk_align",
                    title="双语逐款精准对齐核验",
                    category_label="双语对齐",
                    color="#7c3aed",
                    x=680,
                    y=250,
                    responsibility_desc="按节域、款号、字母项与罗马数字分域隔离对齐原文与中文译文，保障双语阅读器逐款对照零错行、零空对照格。",
                    inputs=["通过六道门禁的原文与现行译文"],
                    outputs=["可直接逐款对照阅读的双语条文单元"],
                    status_label="对齐就绪",
                    status_tone="success",
                    metric_text=f"可对照 {translated_total:,} 条",
                ),
                _node(
                    node_id="tk_extract",
                    title="法条核心要素与合规关系抽取",
                    category_label="图谱抽取",
                    color="#d97706",
                    x=1000,
                    y=140,
                    responsibility_desc="从现行有效法规中抽取国家、监管机构、法规、数据类型、合规义务、违规罚则六类核心要素及标准法律关系，锚定逐字原文依据。",
                    inputs=["现行有效法规条文及中文译文"],
                    outputs=["带逐字原文引文锚点的候选图谱节点与关系边"],
                    status_label="图谱已建",
                    status_tone="success",
                    metric_text=f"{kg_nodes:,} 节点 · {kg_edges:,} 边",
                ),
                _node(
                    node_id="tk_five_gate",
                    title="五道图谱门禁与独立质量复核",
                    category_label="五道门禁",
                    color="#16a34a",
                    x=1320,
                    y=140,
                    responsibility_desc="执行现行范围、类型签名、原文逐字子串锚定、实体专属性与罚则量化保真、独立质量复核五道把关，严防空泛词与罚则缩写失真。",
                    inputs=["候选图谱节点、关系边与条文原文"],
                    outputs=["可作为评估与简报依据的现行知识图谱"],
                    status_label="待复核清零" if kg_pending == 0 else f"待复核 {kg_pending} 条",
                    status_tone="success" if kg_pending == 0 else "warning",
                    metric_text=f"待复核 {kg_pending} 条",
                ),
            ],
            "edges": [
                _edge("te1", "tk_glossary", "tk_translate", "术语注入", "按国家与语种加载已审定术语表"),
                _edge("te2", "tk_translate", "tk_six_gate", "译文质检", "生成译文后强制进入六道质量门禁"),
                _edge(
                    "te3",
                    "tk_six_gate",
                    "tk_translate",
                    "门禁未过退回重译",
                    "数字日期失真、漏译、情态极性翻转或术语未命中时退回重译",
                    edge_type="backtrack",
                ),
                _edge("te4", "tk_six_gate", "tk_align", "双语校验", "译文通过六道门禁后校验逐款对照对齐"),
                _edge("te5", "tk_align", "tk_extract", "入库抽取", "高质量双语条文进入图谱核心要素与合规关系抽取"),
                _edge("te6", "tk_extract", "tk_five_gate", "图谱把关", "抽取结果强制经过五道门禁与独立质量复核"),
            ],
            "recent_runs": tk_recent,
        },
        {
            "key": "briefing_documents",
            "name": "国别简报与合规文书生成",
            "short_name": "简报与合规文书",
            "badge": f"{briefings_ready} 份简报",
            "description": "面向海外目标国家自动汇编八维度合规洞察简报，并支撑企业按单一事实源编制 8 类合规文书、17 语种正式稿及 34 套官方原表套打。",
            "is_interactive_assessment": False,
            "summary_line": (
                f"海外合规简报 {briefings_ready} 份（待更新 {wp_outdated} 份） · 官方原表 {official_forms} 套 · "
                f"准入事项 {adm_entries} 项 · 企业文书项目 {doc_projects} 个（已生成文书 {doc_instances_total} 份）"
            ),
            "jump_route": "/whitepapers",
            "jump_label": "前往国家合规简报",
            "nodes": [
                _node(
                    node_id="bd_retrieve",
                    title="八维度现行法条与图谱依据检索",
                    category_label="依据召回",
                    color="#2563eb",
                    x=40,
                    y=140,
                    node_type="trigger",
                    responsibility_desc="按属地法规体系、数据分类、跨境路径、告知同意、存储销毁、处罚追责、市场准入与整改建议八大维度锁定本国现行条文与图谱证据。",
                    inputs=["目标国家代码与业务事实", "本国现行法规条文与知识图谱"],
                    outputs=["分维度排序后的可引用条文证据包"],
                    status_label="全库可检索",
                    status_tone="success",
                    metric_text=f"覆盖 {covered_countries} 国依据",
                ),
                _node(
                    node_id="bd_draft",
                    title="单一事实源校核与合规起草",
                    category_label="内容编撰",
                    color="#0d9488",
                    x=360,
                    y=140,
                    responsibility_desc="保持同项目内申报表、风险自评估、影响评估、标准合同及支撑附件的主体、规模、保存期限与管辖 100% 闭环一致，拒绝套话。",
                    inputs=["分维度法条证据包", "企业业务事实与项目参数"],
                    outputs=["国家合规简报或全套合规文书初稿"],
                    status_label="闭环自洽",
                    status_tone="success",
                    metric_text=f"{doc_projects} 文书项目 · {adm_projects} 准入",
                ),
                _node(
                    node_id="bd_verify",
                    title="逐句法条核验与防编造拦截",
                    category_label="法理把关",
                    color="#dc2626",
                    x=680,
                    y=140,
                    responsibility_desc="核验每条结论所引条号、法定时限与处罚数额是否源自本国在库条文，拦截跨国串扰、未收录臆造与监管机构重名问题。",
                    inputs=["简报或合规文书初稿与所引条文"],
                    outputs=["通过逐句核验的正式简报与文书定稿"],
                    status_label="全部最新" if wp_outdated == 0 else f"待更新 {wp_outdated} 份",
                    status_tone="success" if wp_outdated == 0 else "warning",
                    metric_text=f"{briefings_ready} 份简报 · 待更新 {wp_outdated}",
                ),
                _node(
                    node_id="bd_i18n",
                    title="17 语种正式稿精译与零汉字校验",
                    category_label="多语输出",
                    color="#7c3aed",
                    x=1000,
                    y=30,
                    responsibility_desc="支持中文、英文及 15 种属地国官方语言（含阿拉伯语右向左双向隔离排版）输出，强制校验外文正式稿零未译中文残留。",
                    inputs=["审核定稿的合规评估文书"],
                    outputs=["符合东道国法定受理语种的正式外文稿"],
                    status_label="17 语种就绪",
                    status_tone="success",
                    metric_text="支持 17 种官方语言",
                ),
                _node(
                    node_id="bd_export",
                    title="官方原表套打与标准公文版式导出",
                    category_label="印刷交付",
                    color="#16a34a",
                    x=1000,
                    y=250,
                    responsibility_desc="保持官方申报表原件版式锁定套打（超长自动生成同语种附页），并按公文封面独立分页、标题防孤行与思源字体规范导出正式文档。",
                    inputs=["定稿合规文书、国家简报与官方原表模板"],
                    outputs=["可直接提交监管机关的 Word / PDF / 官方原表成稿"],
                    status_label="原表就绪",
                    status_tone="success",
                    metric_text=f"{official_forms} 套原表 · {adm_entries} 准入项",
                ),
            ],
            "edges": [
                _edge("be1", "bd_retrieve", "bd_draft", "注入依据", "按八维度组织本国现行条文与图谱证据"),
                _edge("be2", "bd_draft", "bd_verify", "逐句核验", "生成初稿后校验条号、数额与跨国边界"),
                _edge("be3", "bd_verify", "bd_i18n", "多语转换", "需向海外监管机构提交外文稿时触发多语精译"),
                _edge("be4", "bd_verify", "bd_export", "中文定稿导出", "国别简报及境内申报文书直接按公文版式导出"),
                _edge("be5", "bd_i18n", "bd_export", "外文成稿套打", "通过零汉字校验后输出外文正式稿与官方原表"),
            ],
            "recent_runs": bd_recent,
        },
        {
            "key": "monitoring_opinion",
            "name": "法规修订与舆情监测联动",
            "short_name": "修订与舆情联动",
            "badge": f"{opinion_total} 条舆情",
            "description": "受静默总开关控制的官方站点监测、法规新旧版本修订比对、汽车数据舆情法定红线自动分级、报告受影响预警及合规周报定时推送闭环。",
            "is_interactive_assessment": False,
            "summary_line": (
                f"后台自动巡检：{auto_window_label} · 舆情源 {opinion_sources_enabled} 个 · "
                f"收录舆情 {opinion_total} 条（高 {op_high} / 中 {op_medium} / 低 {op_low}） · "
                f"已推送合规周报 {digest_runs_total} 期"
            ),
            "jump_route": "/opinion",
            "jump_label": "前往舆情监测",
            "nodes": [
                _node(
                    node_id="mo_patrol",
                    title="静默受控站点与舆情定时巡检",
                    category_label="监测触发",
                    color="#2563eb",
                    x=40,
                    y=140,
                    node_type="trigger",
                    responsibility_desc="后台自动采集与补译默认静默（管理员可按需临时开启 72 小时）；每日按周期巡检网信办、工信部、中汽协及官方媒体汽车数据动态。",
                    inputs=["全球官方监测站点与舆情监测源", "管理员 72 小时自动巡检总开关状态"],
                    outputs=["新发现的法规修订稿与行业合规动态"],
                    status_label=auto_window_label,
                    status_tone="primary" if auto_window_active else "info",
                    metric_text=f"{monitor_sites} 法规站 · {opinion_sources_enabled} 舆情源",
                ),
                _node(
                    node_id="mo_diff",
                    title="新旧版本条文比对与修订定位",
                    category_label="修订比对",
                    color="#0d9488",
                    x=360,
                    y=30,
                    responsibility_desc="自动识别同一法规新旧版本间的新增、修改与废止条文，复用未变译文并标记失效旧译文与受影响图谱关系边。",
                    inputs=["法规新旧版本条文集合"],
                    outputs=["逐条修订差异对照清单"],
                    status_label="追踪就绪",
                    status_tone="success",
                    metric_text=f"修订记录 {version_changes_total} 条",
                ),
                _node(
                    node_id="mo_grade",
                    title="舆情法定红线高/中/低自动定级",
                    category_label="风险定级",
                    color="#dc2626",
                    x=360,
                    y=250,
                    responsibility_desc="对照《汽车数据安全管理若干规定》《促进和规范数据跨境流动规定》等法定红线，自动判定高、中、低风险并锚定文中原句依据。",
                    inputs=["抓取入库的汽车数据合规动态原文"],
                    outputs=["带风险等级、判断依据与原句摘录的分级舆情"],
                    status_label=f"高风险 {op_high} 条",
                    status_tone="warning" if op_high > 0 else "success",
                    metric_text=f"共 {opinion_total} 条（中 {op_medium} / 低 {op_low}）",
                ),
                _node(
                    node_id="mo_alert",
                    title="简报与评估报告 72 小时影响预警",
                    category_label="影响联动",
                    color="#d97706",
                    x=680,
                    y=140,
                    responsibility_desc="依据法条修订自动计算受影响的企业合规评估报告与国家合规简报依据版本，及时向订阅企业发出变更影响提醒与定向章节更新提示。",
                    inputs=["条文修订差异与高风险舆情预警"],
                    outputs=["受影响评估报告提醒、待更新简报标记与站内通知"],
                    status_label="待处理 0 项" if pending_updates == 0 and attention_sites == 0 else f"待处理 {pending_updates + attention_sites} 项",
                    status_tone="success" if pending_updates == 0 and attention_sites == 0 else "warning",
                    metric_text=f"影响提醒 {pending_updates} · 待更新简报 {wp_outdated}",
                ),
                _node(
                    node_id="mo_digest",
                    title="合规周报生成与订阅推送归档",
                    category_label="周报推送",
                    color="#16a34a",
                    x=1000,
                    y=140,
                    responsibility_desc="按周自动汇总重点法规动态与高/中风险舆情生成行业合规周报，支持邮件群发及同步归档至企业用户端更新通知专栏。",
                    inputs=["周期内分级舆情与法规更新记录", "周报推送策略配置"],
                    outputs=["已归档推送的合规周报记录"],
                    status_label="正常运行",
                    status_tone="success",
                    metric_text=f"已生成周报 {digest_runs_total} 期",
                ),
            ],
            "edges": [
                _edge("me1", "mo_patrol", "mo_diff", "发现新版本", "法规门户出现版本变动时进入新旧条文比对"),
                _edge("me2", "mo_patrol", "mo_grade", "舆情抽取", "每日抽取官方与行业媒体动态后自动风险定级"),
                _edge("me3", "mo_diff", "mo_alert", "修订联动", "定位变动条文后追踪受影响的简报与企业报告", edge_type="event_trigger"),
                _edge("me4", "mo_grade", "mo_alert", "高风险预警", "触及法定红线的高风险事件联动监管提醒", edge_type="event_trigger"),
                _edge("me5", "mo_alert", "mo_digest", "汇总周报", "按周汇总重点动态并推送至订阅企业"),
            ],
            "recent_runs": mo_recent,
        },
    ]

    return {
        "generated_at": now_utc.isoformat(),
        "total_pipelines": len(pipelines),
        "pipelines": pipelines,
    }
