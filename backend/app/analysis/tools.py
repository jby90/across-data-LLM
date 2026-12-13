# ruff: noqa: E501
"""多智能体使用的内置工具(MCP 风格:有名称、入参、出参,每次调用都计时并留痕)。

所有工具都直接读取 M1 法规知识库,不使用任何写死的条款。
"""

from __future__ import annotations

import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analysis.citation_policy import fully_reviewed
from app.analysis.retrieval import RETRIEVAL_VERSION, ClauseIndex
from app.core.config import get_settings
from app.ingestion.layout_safety import layout_held_clause_ids
from app.ingestion.models import NOT_CITABLE_STATUSES, Clause, Document, DocumentVersion
from app.ingestion.safety import document_available
from app.knowledge.graph_evidence import active_edge_filters
from app.knowledge.models import ClauseTranslation, KgEdge, KgNode
from app.knowledge.numeric_integrity import amounts, separate_explicit_dates

# 每个维度的多语种检索关键词(覆盖 46 国主要官方法定语种)。仅用于检索候选条款,不代表结论。
DIMENSION_KEYWORDS: dict[str, list[str]] = {
    "D1": [
        "personal data", "data protection", "protection des données", "caractère personnel",
        "البيانات الشخصية", "حماية البيانات", "scope", "application", "application of act",
        "champ d’application", "s’applique", "تطبق",
        "personenbezogene daten", "datenschutz", "anwendungsbereich", "datos personales", "dados pessoais",
        "dati personali", "persoonsgegevens", "dane osobowe", "personuppgifter", "персональных данных",
        "kişisel veri", "個人情報", "개인정보", "ข้อมูลส่วนบุคคล", "dữ liệu cá nhân", "data pribadi", "data peribadi", "מידע אישי",
    ],
    "D2": [
        "personal data", "means", "definition", "identif", "location", "biometric",
        "on entend par", "définition", "يقصد", "تعريف",
        "begriffsbestimmung", "ortungsdaten", "biometrisch", "definición", "ubicación", "definição",
        "definizioni", "определени", "биометрическ", "tanım", "定義", "位置情報", "정의", "위치정보",
        "คำนิยาม", "định nghĩa", "definisi", "takrif", "הגדרות",
    ],
    "D3": [
        "transfer", "abroad", "overseas", "cross-border", "transfert", "étranger", "autorisation",
        "نقل", "خارج",
        "übermittlung", "drittland", "transferencia", "extranjero", "transferência", "exterior",
        "trasferimento", "doorgifte", "przekazywanie", "överföring", "трансграничн", "yurt dışına",
        "外国にある第三者", "越境", "국외 이전", "โอนข้อมูล", "chuyển dữ liệu xuyên biên giới",
        "pemindahan data", "העברת מידע",
    ],
    "D4": [
        "consent", "notif", "purpose", "data protection officer", "consentement", "information",
        "موافقة", "إخطار",
        "einwilligung", "datenschutzbeauftragte", "consentimiento", "consentimento", "consenso",
        "toestemming", "zgoda", "samtycke", "согласие", "açık rıza", "同意", "동의", "ความยินยอม",
        "sự đồng ý", "persetujuan", "הסכמה",
    ],
    "D5": [
        "retention", "retain", "cease to retain", "destroy", "delete", "conservation", "durée",
        "الاحتفاظ", "حفظ",
        "speicherung", "löschung", "conservación", "supresión", "eliminação", "conservazione",
        "bewaartermijn", "przechowywanie", "lagring", "хранени", "уничтожени", "saklama", "silme",
        "保存", "消去", "보유", "파기", "เก็บรักษา", "lưu trữ", "xóa", "penyimpanan", "pemusnahan", "שמירה",
    ],
    "D6": [
        "penalty", "fine", "financial penalty", "imprison", "offence", "turnover",
        "amende", "emprisonnement", "sanction", "غرامة", "عقوبة",
        "bußgeld", "geldstrafe", "freiheitsstrafe", "multa", "sanción", "sanção", "sanzione",
        "boete", "kara pieniężna", "sanktionsavgift", "штраф", "ответственност", "idari para cezası",
        "罰金", "懲役", "과징금", "벌금", "ค่าปรับ", "xử phạt", "denda", "pidana", "קנס",
    ],
    "D7": [
        "authoris", "approval", "licen", "trial", "autonomous", "registration", "permit",
        "déclaration", "ترخيص", "homolog", "type-approval", "type approval",
        "typgenehmigung", "genehmigung", "zulassung", "homologación", "homologação", "omologazione",
        "goedkeuring", "homologacja", "typgodkännande", "одобрение типа", "сертификац", "tip onayı",
        "型式指定", "自動運行", "技術基準適合", "형식승인", "적합성평가", "ใบอนุญาต", "chứng nhận hợp quy",
        "sertifikasi", "persetujuan tipe", "אישור סוג",
    ],
    "D8": [
        "compliance", "accountab", "security", "safeguard", "breach", "obligation",
        "mesures", "conformité", "امتثال", "أمن",
        "sicherheit", "verletzung", "datenschutzverstoß", "seguridad", "segurança", "sicurezza",
        "beveiliging", "bezpieczeństwo", "säkerhet", "безопасност", "инцидент", "güvenlik", "ihlal",
        "安全管理", "漏えい", "안전성", "유출", "ความมั่นคงปลอดภัย", "bảo mật thông tin", "keamanan", "אבטחת מידע",
    ],
}

_TOC_DOTS = re.compile(r"\.{5,}")
_BROKEN_GLYPH_RE = re.compile(r"[\ufffd\ue000-\uf8ff\ufb50-\ufdff\ufe70-\ufeff]")
MIN_CLAUSE_CHARS = 80


@dataclass
class ClauseCandidate:
    clause_id: str
    document_id: str
    document_title: str
    version_id: str
    version_no: int
    label: str
    text: str
    source_url: str
    review_status: str
    legal_status: str
    translated_text: str = ""
    score: float = 0.0
    matched_keywords: list[str] = field(default_factory=list)
    heading: str = ""
    language: str = ""
    section_path: str | None = None
    context_parent_id: str | None = None
    search_hints: str = ""
    instrument_identity: str = ""
    instrument_role: str = ""
    text_source: str = "text_layer"
    source_nature: str = "unclassified"
    instrument_kind: str = ""
    # 范围核对的结果：relevant 直接属于三类业务；related 是汽车数据业务会受其约束的一般性文件
    relevance: str = "relevant"
    business_weight: str = ""
    # 只用于检索的补充文本（来自双路核对的校读文本）；引用、证据、哈希仍然只认 text
    search_text: str = ""
    source_review_status: str = "pending_review"
    translation_review_status: str = "not_translated"
    translation_id: str | None = None
    terminology: list[dict] = field(default_factory=list)


@dataclass
class ToolCall:
    """一次工具调用的真实记录。"""

    call_id: str
    tool_name: str
    tool_label: str
    arguments: dict[str, Any]
    result_summary: str
    duration_ms: int
    verified: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "tool_label": self.tool_label,
            "arguments": self.arguments,
            "result_summary": self.result_summary,
            "duration_ms": self.duration_ms,
            "verified": self.verified,
        }


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def is_usable_clause_text(text: str) -> bool:
    """过滤目录页、过短片段和乱码(全文字体系字母与元音附标占比过低)。"""
    t = _norm(text)
    if len(t) < MIN_CLAUSE_CHARS:
        return False
    if len(_TOC_DOTS.findall(t)) >= 2:
        return False
    if len(_BROKEN_GLYPH_RE.findall(t)) > max(5, len(t) * 0.05):
        return False
    letters = sum(
        1
        for ch in t
        if unicodedata.category(ch)[0] in ("L", "M") and not _BROKEN_GLYPH_RE.match(ch)
    )
    return letters / max(len(t), 1) >= 0.5


def clause_label(number: str | None, ordinal: int, page: int | None) -> str:
    if number:
        return number
    if page:
        return f"第{page}页"
    return f"第{ordinal + 1}段"


def clause_relevance(candidate: ClauseCandidate, keywords: list[str]) -> tuple[float, list[str]]:
    """Rank actual clause content/heading; a repeated document title is not body evidence."""
    body = _norm(candidate.text).casefold()
    # Parsed heading preferred; leading source text handles numbered FR/AR clauses.
    first_line = candidate.text.splitlines()[0] if candidate.text.splitlines() else ""
    heading = _norm(candidate.heading or (first_line if len(first_line) <= 120 else ""))
    heading = heading.casefold()[:220]
    matched = [k for k in keywords if k in body]
    if not matched:
        return 0, []
    heading_hits = sum(k in heading for k in keywords)
    title_hits = sum(k in candidate.document_title.casefold() for k in keywords)
    score = sum(min(body.count(k), 3) for k in matched) + 2 * len(matched)
    return score + 8 * heading_hits + 0.15 * title_hits, matched


class ToolBox:
    """一次分析任务的工具箱;记录每次调用供「任务过程」展示。"""

    # Older editions of an instrument left out of citation candidates (id -> reason).
    superseded_documents: dict = {}

    def __init__(
        self,
        session: AsyncSession,
        country_code: str,
        cache_scope: str | None = None,
        *,
        citation_policy=None,
        lock_reviews=False,
    ):
        self.lock_reviews = lock_reviews
        self.citation_policy = citation_policy or get_settings().citation_policy
        self.session = session
        self.country_code = country_code.upper()
        self.cache_scope = cache_scope
        self._seq = 0
        self.calls: list[ToolCall] = []
        self._candidates_cache: list[ClauseCandidate] | None = None
        self._index: ClauseIndex | None = None
        self._graph_tags: dict[str, set[str]] | None = None
        self.retrieval_tokens = 0

    def _record(
        self,
        name: str,
        label: str,
        args: dict[str, Any],
        summary: str,
        started: float,
        verified: bool = True,
    ) -> ToolCall:
        self._seq += 1
        call = ToolCall(
            call_id=f"call-{self._seq:02d}",
            tool_name=name,
            tool_label=label,
            arguments=args,
            result_summary=summary,
            duration_ms=int((time.perf_counter() - started) * 1000),
            verified=verified,
        )
        self.calls.append(call)
        return call

    async def _load_candidates(self) -> list[ClauseCandidate]:
        """加载该国每份文件最新已解析版本的全部条款。"""
        if self._candidates_cache is not None:
            return self._candidates_cache
        source_query = (
            select(Clause, DocumentVersion, Document)
            .join(DocumentVersion, DocumentVersion.id == Clause.version_id)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(Document.country_code == self.country_code)
            .where(document_available())
            .where(Document.relevance.notin_(("irrelevant", "out_of_scope")))
            # 与车辆数据业务关系较远的文件（谢绝来电登记、机构名单公告等）不作为依据
            .where(or_(Document.business_weight.is_(None), Document.business_weight != "peripheral"))
            .where(DocumentVersion.state == "parsed")
            .execution_options(populate_existing=True)
        )
        if self.lock_reviews:
            source_query = source_query.with_for_update(read=True)
        rows = list((await self.session.execute(source_query)).all())
        from app.analysis.clause_gate import superseded_titles

        gone = superseded_titles(sorted({(doc.title_zh or doc.title or "") for _, _, doc in rows}))  # 颁布原文、历史指南、被同名新年份取代的
        rows = [r for r in rows if (r[2].title_zh or r[2].title or "") not in gone]
        latest: dict[uuid.UUID, int] = {}
        for _, ver, doc in rows:
            latest[doc.id] = max(latest.get(doc.id, 0), ver.version_no)
        from app.updates.source_state import latest_observations_query

        observed = dict((await self.session.execute(latest_observations_query(list(latest)))).all())

        def eligible(ver, doc):
            return (
                ver.id == observed[doc.id]
                if doc.id in observed
                else ver.version_no == latest[doc.id]
            )

        clause_ids = [c.id for c, ver, doc in rows if eligible(ver, doc)]
        layout_held = set(await layout_held_clause_ids(self.session, clause_ids))
        translation_query = (
            select(ClauseTranslation)
            .where(
                ClauseTranslation.clause_id.in_(clause_ids),
                ClauseTranslation.is_current.is_(True),
                ClauseTranslation.quality_check_passed.is_(True),
                ClauseTranslation.review_status.notin_(
                    (
                        "superseded",
                        "not_translated",
                        "translation_failed",
                        "rejected",
                        "stale",
                    )
                ),
            )
            .execution_options(populate_existing=True)
        )
        if self.lock_reviews:
            translation_query = translation_query.with_for_update(read=True)
        trs = list((await self.session.scalars(translation_query)).all()) if clause_ids else []
        readings = {}
        if clause_ids:
            from app.ingestion.models import ClauseReading

            readings = dict(
                (
                    await self.session.execute(
                        select(ClauseReading.clause_id, ClauseReading.reading_text).where(
                            ClauseReading.clause_id.in_(clause_ids)
                        )
                    )
                ).all()
            )
        by_clause = {}
        for t in trs:
            by_clause.setdefault(t.clause_id, []).append(t)
        # Multiple 'current' rows are an unresolved version conflict, not permission
        # to choose an arbitrary approved translation from database row order.
        tr_map = {cid: values[0] for cid, values in by_clause.items() if len(values) == 1}
        out: list[ClauseCandidate] = []
        from app.analysis.edition_currency import superseded_documents

        self.superseded_documents = superseded_documents(
            {
                str(doc.id): (
                    str(doc.id),
                    doc.instrument_family,
                    doc.instrument_kind,
                    doc.title,
                    ver.published_date,
                )
                for _, ver, doc in rows
                if eligible(ver, doc)
            }.values()
        )
        for clause, ver, doc in rows:
            if (
                not eligible(ver, doc)
                or str(doc.id) in self.superseded_documents
                or clause.id in layout_held
                or ver.legal_status in NOT_CITABLE_STATUSES
                or ver.review_status == "rejected"
            ):
                continue
            tr = tr_map.get(clause.id)
            source_status = (
                "approved"
                if ver.review_status == "approved" and not clause.needs_review
                else "pending_review"
            )
            translation_status = (
                tr.review_status
                if tr
                else "ambiguous_current"
                if len(by_clause.get(clause.id, [])) > 1
                else "not_translated"
            )
            reviewed = fully_reviewed(source_status, translation_status, clause.language or "")
            if self.citation_policy == "reviewed_only" and not reviewed:
                continue
            out.append(
                ClauseCandidate(
                    clause_id=str(clause.id),
                    document_id=str(doc.id),
                    document_title=doc.title,
                    version_id=str(ver.id),
                    version_no=ver.version_no,
                    label=clause_label(clause.clause_number, clause.ordinal, clause.page_start),
                    text=clause.original_text,
                    source_url=doc.source_url,
                    review_status="approved" if reviewed else "pending_review",
                    source_review_status=source_status,
                    translation_review_status=translation_status,
                    translation_id=str(tr.id) if tr else None,
                    legal_status=ver.legal_status,
                    heading=clause.heading or "",
                    language=clause.language or "",
                    section_path=clause.section_path,
                    translated_text=tr.translated_text if tr else "",
                    text_source=ver.text_source,
                    instrument_kind=doc.instrument_kind or "",
                    relevance=doc.relevance or "relevant",
                    business_weight=doc.business_weight or "",
                    search_text=readings.get(clause.id, ""),
                )
            )
        # Derive navigation links only from the immutable, hash-checked archive.
        # No historical clause, translation, approval or citation is changed.
        import asyncio

        from app.analysis.source_context import fragment_links, source_drafts
        from app.ingestion.archive import ArchiveStore

        versions = {str(ver.id): ver for _, ver, _ in rows}
        store = ArchiveStore(get_settings().archive_dir)
        # Observations are comparison metadata, never a change to old source rows.
        from app.ingestion.parsing import ParseError
        from app.ingestion.source_observations import observation_text, validate_observation
        from app.knowledge.history import payload_hash
        from app.knowledge.models import KnowledgeAuditRecord

        documents = {str(doc.id): doc for _, _, doc in rows}
        observations = (
            list(
                (
                    await self.session.scalars(
                        select(KnowledgeAuditRecord).where(
                            KnowledgeAuditRecord.action == "source_identity_observed",
                            KnowledgeAuditRecord.target_id.in_(
                                [doc.id for doc in documents.values()]
                            ),
                        )
                    )
                ).all()
            )
            if documents
            else []
        )
        verified = {}
        for observation in observations:
            payload = observation.payload
            version = versions.get(payload.get("version_id"))
            document = documents.get(str(observation.target_id))
            if (
                version is None
                or document is None
                or observation.content_hash != payload_hash(payload)
            ):
                continue
            try:
                blob = store.read(version.archive_path)
                if store.sha256(blob) != version.content_hash:
                    continue
                source = await asyncio.to_thread(observation_text, blob, version.mime_type)
                identity = validate_observation(payload, version, document, source)
                verified.setdefault(str(version.id), set()).add(
                    (*identity, payload["source_nature"])
                )
            except (OSError, ValueError, ParseError):
                continue
        for c in out:
            if len(verified.get(c.version_id, set())) == 1:
                c.instrument_identity, c.instrument_role, c.source_nature = next(
                    iter(verified[c.version_id])
                )
        for version_id in {c.version_id for c in out}:
            group = [c for c in out if c.version_id == version_id]
            labels = {c.label for c in group if c.heading}
            if not any(
                c.heading and any(c.label.startswith(n + ".") for n in labels) for c in group
            ):
                continue
            ver = versions[version_id]
            try:
                content = store.read(ver.archive_path)
                drafts = await asyncio.to_thread(source_drafts, content, ver.mime_type)
                links = fragment_links(group, drafts)
                for c in group:
                    c.context_parent_id = links.get(c.clause_id)
            except (OSError, ValueError):
                # Unavailable/ambiguous source cannot prove a link; retain independent IDs.
                continue
        # Machine-reviewed graph labels are search vocabulary only, never legal
        # evidence or an approval. Use the same current/source-bound eligibility as KG.
        hint_rows = (
            await self.session.execute(
                select(KgEdge.evidence_clause_id, KgNode.name_zh, KgNode.name_orig)
                .join(
                    KgNode,
                    or_(KgNode.id == KgEdge.source_node_id, KgNode.id == KgEdge.target_node_id),
                )
                .where(
                    KgEdge.country_code == self.country_code,
                    *active_edge_filters(country_code=self.country_code),
                    KgEdge.is_structural.is_(False),
                    KgNode.node_type.in_(("OBLIGATION", "PENALTY", "DATA_CATEGORY")),
                    KgNode.review_status.in_(("approved", "pending_review")),
                    *(
                        [KgEdge.review_status == "approved", KgNode.review_status == "approved"]
                        if self.citation_policy == "reviewed_only"
                        else []
                    ),
                )
            )
        ).all()
        hints = {}
        for cid, zh, orig in hint_rows:
            hints.setdefault(str(cid), set()).update(x for x in (zh, orig) if x)
        for c in out:
            c.search_hints = "\n".join(sorted(hints.get(c.clause_id, [])))
        self._candidates_cache = out
        return out

    async def check_source_availability(self) -> dict[str, Any]:
        started = time.perf_counter()
        cands = await self._load_candidates()
        usable = [c for c in cands if is_usable_clause_text(c.text)]
        docs = {c.document_id for c in cands}
        statuses: dict[str, int] = {}
        for c in cands:
            statuses[c.legal_status] = statuses.get(c.legal_status, 0) + 1
        result = {
            "documents": len(docs),
            "clauses_total": len(cands),
            "clauses_usable": len(usable),
            "legal_status_counts": statuses,
            "citation_policy": self.citation_policy,
        }
        self._record(
            "check_source_availability",
            "国别法源可用性前置检查",
            {"country_code": self.country_code, "citation_policy": self.citation_policy},
            f"{len(docs)} 份文件、{len(cands)} 条条款,其中可用于检索 {len(usable)} 条"
            f"(已过滤目录页/过短/乱码);现行状态分布 {statuses}",
            started,
            verified=len(usable) > 0,
        )
        return result

    async def _graph_clauses(self, dimension: str) -> set[str]:
        """Clauses that verified knowledge-graph statements tie to this dimension: the relation type
        (cross-border restriction, penalty, admission) or the aspect a verified obligation or penalty
        is tagged with (the same tags the country page uses; untagged nodes by the briefing's word
        lists). Requirements tagged as unrelated to a vehicle-data business add nothing. Built once
        per country."""
        if self._graph_tags is None:
            from app.knowledge.graph_evidence import active_edge_filters
            from app.knowledge.whitepaper_graph import KEYWORDS

            src, dst = KgNode.__table__.alias("s"), KgNode.__table__.alias("t")
            rows = (
                await self.session.execute(
                    select(
                        KgEdge.evidence_clause_id, KgEdge.relation_type,
                        src.c.node_type, src.c.name_zh, src.c.attributes,
                        dst.c.node_type, dst.c.name_zh, dst.c.attributes,
                    )
                    .join(src, src.c.id == KgEdge.source_node_id)
                    .join(dst, dst.c.id == KgEdge.target_node_id)
                    .where(
                        KgEdge.country_code == self.country_code,
                        KgEdge.is_structural.is_(False),
                        *active_edge_filters(country_code=self.country_code),
                    )
                )
            ).all()
            tags: dict[str, set[str]] = {}
            by_relation = {"RESTRICTS_CROSS_BORDER": "D3", "PENALIZES": "D6", "REQUIRES_ADMISSION": "D7"}
            by_aspect = {"transfer": "D3", "consent": "D4", "security": "D5", "admission": "D7", "penalty": "D6", "governance": "DG"}
            for clause_id, relation, s_type, s_name, s_attr, t_type, t_name, t_attr in rows:
                claims = [
                    (n_type, n_name, ((attr or {}).get("claim_tag") or {}))
                    for n_type, n_name, attr in ((s_type, s_name, s_attr), (t_type, t_name, t_attr))
                    if n_type in ("OBLIGATION", "PENALTY")
                ]
                if any(tag.get("close") == "unrelated" for _, _, tag in claims):
                    continue  # 交通违章、驾驶资格这类要求不为任何维度加权
                bucket = tags.setdefault(str(clause_id), set())
                if relation in by_relation:
                    bucket.add(by_relation[relation])
                for n_type, n_name, tag in claims:
                    if tag.get("aspect") in by_aspect:
                        bucket.add(by_aspect[tag["aspect"]])
                    elif not tag:
                        bucket.update(code for code, words in KEYWORDS.items() if any(w in (n_name or "") for w in words))
                    if n_type == "PENALTY":
                        bucket.add("D6")
            self._graph_tags = tags
        wanted = {"D8": {"D3", "D4", "D5", "D7", "DG"}}.get(dimension, {dimension})
        return {cid for cid, t in self._graph_tags.items() if t & wanted}

    async def search_effective_clauses(
        self,
        dimension: str,
        keywords: list[str] | None = None,
        top_k: int = 5,
        query: str | None = None,
        config: dict | None = None,
    ) -> list[ClauseCandidate]:
        started = time.perf_counter()
        kws = [k.lower() for k in (keywords or DIMENSION_KEYWORDS.get(dimension, []))]
        if self._index is None:
            candidates = [c for c in await self._load_candidates() if is_usable_clause_text(c.text)]
            self._index = ClauseIndex(candidates)
        from app.analysis.workflow_engine import EIGHT_DIMENSIONS_SPEC

        dimension_title = dict(EIGHT_DIMENSIONS_SPEC).get(dimension, "")
        scored = self._index.rank(" ".join(kws) + " " + dimension_title, query, graph=await self._graph_clauses(dimension))
        planning = {}
        if config and config.get("semantic_planning") and self._index.candidates:
            from app.analysis.retrieval_planner import planned_search

            scored, planning = await planned_search(
                self._index,
                " ".join(kws) + " " + dimension_title,
                dimension_title,
                query,
                top_k,
                config,
                cache_scope=(
                    self.country_code + ":" + self.citation_policy + ":" + self.cache_scope
                )
                if self.cache_scope
                else None,
            )
            self.retrieval_tokens += planning["tokens"]
        top = [
            ClauseCandidate(
                **{
                    **c.__dict__,
                    "score": score,
                    "matched_keywords": [k for k in kws if k in c.text.lower()],
                }
            )
            for c, score in scored[:top_k]
        ]
        self._record(
            "search_effective_clauses",
            "限定国家的多语种问题检索与排序融合",
            {
                "dimension": dimension,
                "keywords": kws[:6],
                "top_k": top_k,
                "query": query,
                "retrieval_version": RETRIEVAL_VERSION,
                "planning": planning,
                "superseded_documents": self.superseded_documents,
            },
            (
                f"可用 {len(self._index.candidates)} 条，"
                f"规划候选池 {len(planning.get('pool_ids', []))} 条，"
                f"返回 {len(top)} 条: "
                if planning
                else f"命中 {len(scored)} 条,取前 {len(top)} 条: "
            )
            + ("; ".join(f"{t.document_title[:24]} {t.label}" for t in top) or "无"),
            started,
            verified=bool(top) and not planning.get("error"),
        )
        return top

    async def query_kg_obligations(self, clause_ids: list[str]) -> list[dict[str, str]]:
        started = time.perf_counter()
        ids = [uuid.UUID(c) for c in clause_ids]
        edges = (
            list(
                (
                    await self.session.execute(
                        select(KgEdge)
                        .where(
                            KgEdge.evidence_clause_id.in_(ids),
                            KgEdge.country_code == self.country_code,
                            *active_edge_filters(country_code=self.country_code),
                            KgEdge.review_status.in_(("approved", "pending_review")),
                            KgEdge.is_structural.is_(False),
                            KgEdge.judge_verdict == "yes",
                            KgEdge.extractor_model != "kg-rule-extractor-v1",
                            *(
                                [KgEdge.review_status == "approved"]
                                if self.citation_policy == "reviewed_only"
                                else []
                            ),
                        )
                        .limit(50)
                    )
                )
                .scalars()
                .all()
            )
            if ids
            else []
        )
        node_ids = {e.source_node_id for e in edges} | {e.target_node_id for e in edges}
        nodes = (
            {
                n.id: n
                for n in (await self.session.execute(select(KgNode).where(KgNode.id.in_(node_ids))))
                .scalars()
                .all()
            }
            if node_ids
            else {}
        )
        out = [
            {
                "clause_id": str(e.evidence_clause_id),
                "relation": e.relation_type,
                "source": nodes[e.source_node_id].name_zh if e.source_node_id in nodes else "",
                "target": nodes[e.target_node_id].name_zh if e.target_node_id in nodes else "",
                "review_status": e.review_status,
            }
            for e in edges
            if e.source_node_id in nodes
            and e.target_node_id in nodes
            and nodes[e.source_node_id].review_status in ("approved", "pending_review")
            and nodes[e.target_node_id].review_status in ("approved", "pending_review")
            and (
                self.citation_policy != "reviewed_only"
                or (
                    nodes[e.source_node_id].review_status == "approved"
                    and nodes[e.target_node_id].review_status == "approved"
                )
            )
        ]
        self._record(
            "query_kg_obligations",
            "知识图谱六要素/十二关系联查",
            {"clause_count": len(ids)},
            f"关联到 {len(out)} 条语义边(图谱抽取结果,未复核的仅作参考)",
            started,
        )
        return out

    async def verify_clause_effective_date(self, cands: list[ClauseCandidate]) -> dict[str, Any]:
        started = time.perf_counter()
        counts: dict[str, int] = {}
        seen: set[str] = set()
        for c in cands:
            if c.version_id in seen:
                continue
            seen.add(c.version_id)
            counts[c.legal_status] = counts.get(c.legal_status, 0) + 1
        unknown = counts.get("unknown", 0)
        self._record(
            "verify_clause_effective_date",
            "条款所属版本的现行状态核验",
            {"versions": len(seen)},
            f"{len(seen)} 个版本,现行状态: {counts};"
            + (f"其中 {unknown} 个官方未核实现行状态,不得视为已确认现行有效" if unknown else ""),
            started,
            verified=unknown == 0,
        )
        return counts


def verify_finding(finding: dict[str, Any], clause_text: str) -> tuple[bool, list[str]]:
    """程序化核验:引用必须是条款原文的连续子串,且结论中的数字必须出现在原文里。"""
    issues: list[str] = []
    quote = str(finding.get("quote") or "")
    if len(quote.strip()) < 15:
        issues.append("引用片段过短或为空")
    elif quote not in clause_text:
        issues.append("引用片段不是该条款原文的连续子串")
    obligation = str(finding.get("obligation") or "")
    rule_numbers, rule_dates, invalid_dates = separate_explicit_dates(obligation)
    quote_numbers, quote_dates, _ = separate_explicit_dates(quote)
    for value, percent in sorted(rule_numbers - quote_numbers):
        issues.append(f"结论中的数字「{value}{'%' if percent else ''}」未出现在所选引文中")
    for currency, value in sorted(amounts(obligation) - amounts(quote)):
        issues.append(f"币种/金额不一致：{currency} {value}")
    if invalid_dates:
        issues.append("结论包含无效的明确日期")
    if rule_dates - quote_dates:
        issues.append("结论日期未获所选引文支持")
    return (not issues), issues


async def check_country_report_updates(
    session: AsyncSession, cited_version_ids: list[str]
) -> list[dict[str, Any]]:
    """若报告引用的文件已出现更新版本,返回受影响的引用。"""
    if not cited_version_ids:
        return []
    ids = [uuid.UUID(v) for v in cited_version_ids]
    cited = list(
        (
            await session.execute(
                select(
                    DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.version_no
                ).where(DocumentVersion.id.in_(ids))
            )
        ).all()
    )
    out: list[dict[str, Any]] = []
    for vid, doc_id, ver_no in cited:
        newest = (
            await session.execute(
                select(func.max(DocumentVersion.version_no)).where(
                    DocumentVersion.document_id == doc_id
                )
            )
        ).scalar_one()
        if newest and newest > ver_no:
            out.append(
                {
                    "version_id": str(vid),
                    "document_id": str(doc_id),
                    "cited_version": ver_no,
                    "latest_version": int(newest),
                }
            )
    return out
