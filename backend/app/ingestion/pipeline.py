"""采集流水线:发现 → 下载归档 → 解析 → 条款化。

每份文件独立事务、独立失败;原文先归档再解析,解析失败可重跑,不丢原文。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from posixpath import basename
from urllib.parse import unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ingestion.archive import ArchiveStore
from app.ingestion.clauses import split_clauses
from app.ingestion.discovery import (
    DEFAULT_EGAZETTE_QUERIES,
    Candidate,
    extract_links,
    next_page_url,
    parse_egazette_hits,
    parse_egazette_search_config,
)
from app.ingestion.excerpt import cut_excerpt
from app.ingestion.fetcher import BlockedError, FetchError, PoliteFetcher
from app.ingestion.legal_nature import NATURE_LABEL, classify_legal_nature
from app.ingestion.models import (
    Clause,
    Document,
    DocumentVersion,
    PipelineEvent,
    VersionState,
)
from app.ingestion.noise import clean_text  # 网页导航、地址电话、下一章标题不进库
from app.ingestion.ocr import LOW_CONFIDENCE, OcrEngine
from app.ingestion.parsing import (
    ParseError,
    parse_document,
    strip_margin_line_numbers,
    strip_running_headers,
    text_layer_garbled,
)
from app.sources.models import CrawlRun, RunStatus, SourceSite, Strategy
from app.sources.permissions import terms_permit_crawl

log = logging.getLogger(__name__)

HARD_MAX_CANDIDATES = 500
HARD_MAX_INDEX_PAGES = 20
SessionFactory = async_sessionmaker[AsyncSession]


@dataclass
class Stats:
    pages_read: int = 0
    links_found: int = 0
    documents_new: int = 0
    versions_new: int = 0
    errors: int = 0
    messages: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SiteSnapshot:
    id: uuid.UUID
    country_code: str
    language: str
    document_type: str
    publisher: str
    entry_url: str
    strategy: str
    config: dict


def _now() -> datetime:
    return datetime.now(UTC)


def _title_from(candidate: Candidate) -> str:
    if candidate.title:
        return candidate.title[:500]
    name = basename(unquote(urlsplit(candidate.url).path))
    return (name or candidate.url)[:500]


_IRRELEVANT_HINTS = (
    "formulaire",
    "form-template",
    "template-francais",
    "application-form",
    "demande d'accès",
    "demande d'acces",
    "办事表格",
    "申请表",
)


def assess_document_relevance(title: str, source_url: str, document_type: str) -> tuple[str, str]:
    """文件级相关性初判(S3 采集阶段记录,不删除文档,供 S2 过滤)。"""
    doc_type = (document_type or "").upper()
    haystack = f"{title or ''} {source_url or ''}".lower()
    if doc_type == "FORM" or any(h in haystack for h in _IRRELEVANT_HINTS):
        return (
            "irrelevant",
            "办事申请表格/模板文件，非普遍约束力法规，采集阶段保留归档，供 S2 阶段过滤",
        )
    return (
        "relevant",
        "属于目标法域数据保护/车联网/电信/自动驾驶相关立法或监管文件",
    )


async def discover(fetcher: PoliteFetcher, site: SiteSnapshot, stats: Stats) -> list[Candidate]:
    """发现候选原文。目录页本身读取失败会抛出异常,由调用方判定整次运行失败。"""
    if site.strategy == Strategy.DIRECT.value:
        return [Candidate(url=site.entry_url, title=site.publisher)]

    cfg = site.config
    cap = max(1, min(int(cfg.get("max_candidates", 200)), HARD_MAX_CANDIDATES))

    if site.strategy == Strategy.EGAZETTE.value:
        res = await fetcher.get(site.entry_url)
        stats.pages_read += 1
        assert res.content is not None
        app_id, index_name, api_key = parse_egazette_search_config(res.content)
        query_url = f"https://{app_id.lower()}-dsn.algolia.net/1/indexes/{index_name}/query"
        queries = [str(q).strip() for q in (cfg.get("keywords") or []) if q and str(q).strip()]
        if not queries:
            queries = list(DEFAULT_EGAZETTE_QUERIES)
        found: dict[str, Candidate] = {}
        for q in queries:
            q_res = await fetcher.post_json(
                query_url,
                {
                    "query": q,
                    "advancedSyntax": True,
                    "restrictSearchableAttributes": ["title"],
                    "hitsPerPage": 100,
                },
                extra_headers={
                    "X-Algolia-Application-Id": app_id,
                    "X-Algolia-API-Key": api_key,
                },
            )
            stats.pages_read += 1
            if q_res.content:
                for cand in parse_egazette_hits(q_res.content):
                    found.setdefault(cand.url, cand)
        return list(found.values())[:cap]

    max_pages = max(1, min(int(cfg.get("max_pages", 1)), HARD_MAX_INDEX_PAGES))
    found = {}
    url: str | None = site.entry_url
    seen_pages: set[str] = set()
    for _ in range(max_pages):
        if url is None or url in seen_pages:
            break
        seen_pages.add(url)
        res = await fetcher.get(url)
        stats.pages_read += 1
        assert res.content is not None
        for cand in extract_links(
            res.content,
            res.url,
            selector=cfg.get("link_selector", "a[href]"),
            extensions=cfg.get("extensions"),
            keywords=cfg.get("keywords"),
            allow_extensionless_html=bool(cfg.get("allow_extensionless_html", False)),
        ):
            found.setdefault(cand.url, cand)
        url = next_page_url(res.content, res.url, cfg.get("next_selector"))
    return list(found.values())[:cap]


async def parse_version(
    session: AsyncSession,
    archive: ArchiveStore,
    version: DocumentVersion,
    language: str,
    ocr: OcrEngine | None = None,
) -> None:
    """解析尚未条款化的版本。已有条款不可原位重建，避免历史证据失效。"""
    existing = await session.scalar(
        select(Clause.id).where(Clause.version_id == version.id).limit(1)
    )
    if existing is not None:
        try:
            archive.read(version.archive_path)
        except Exception as exc:
            version.state = VersionState.FAILED.value
            version.error = str(exc)
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="parse",
                    status="error",
                    message="原文完整性检查失败，已有条款与引用保留: " + str(exc),
                )
            )
            return
        session.add(
            PipelineEvent(
                version_id=version.id,
                step="parse",
                status="ok",
                message=(
                    "preserved_existing_clauses: 已有条款保留；重新解析须建立独立解析修订并审核差异"
                ),
            )
        )
        return
    try:
        content = archive.read(version.archive_path)
        parsed = await asyncio.to_thread(parse_document, content, version.mime_type)
        for layout in parsed.layout_events:
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="parse_layout",
                    status="ok",
                    message=json.dumps(layout, ensure_ascii=False),
                )
            )
        version.page_count = len(parsed.pages)
        version.char_count = parsed.char_count
        version.text_source = "text_layer"
        version.ocr_confidence = None
        version.ocr_required = False
        version.review_status = "pending_review"
        source_pages = parsed.pages
        ocr_reason: str | None = None
        if parsed.looks_scanned:
            ocr_reason = "没有文字层,疑似扫描件"
        elif parsed.kind == "pdf":
            ocr_reason = text_layer_garbled(parsed.pages, language)
        if ocr_reason:
            version.ocr_required = True
            if ocr is None or not ocr.available:
                version.state = VersionState.NEEDS_OCR.value
                version.parse_strategy = None
                version.error = f"{ocr_reason},需要 OCR"
                session.add(
                    PipelineEvent(
                        version_id=version.id, step="parse", status="ok", message="needs_ocr"
                    )
                )
                return
            result = await asyncio.to_thread(ocr.run, content, language)
            source_pages = result.pages
            version.text_source = "ocr"
            version.ocr_confidence = result.mean_confidence
            version.ocr_required = True
            version.char_count = sum(len(p.strip()) for p in source_pages)
            note = "置信度偏低,务必人工核对" if result.mean_confidence < LOW_CONFIDENCE else ""
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="ocr",
                    status="ok",
                    message=(
                        f"原因:{ocr_reason}。OCR {len(source_pages)} 页,语言 {result.languages},"
                        f"平均置信度 {result.mean_confidence}。OCR 文本需人工核对。{note}"
                    ),
                )
            )
        pages, removed = (
            strip_running_headers(source_pages) if parsed.kind == "pdf" else (source_pages, [])
        )
        if removed:
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="clean",
                    status="ok",
                    message="移除重复页眉/页脚/页码: " + " | ".join(removed[:5]),
                )
            )
        if parsed.kind == "pdf":
            pages, margin_removed = strip_margin_line_numbers(pages)
            if margin_removed:
                session.add(
                    PipelineEvent(
                        version_id=version.id,
                        step="clean",
                        status="ok",
                        message=f"移除页边行号 {margin_removed} 个",
                    )
                )
        if version.excerpt:
            spec = version.excerpt

            def cut(source: list[str]) -> list[str]:
                return cut_excerpt(
                    source,
                    official_number=spec.get("number", ""),
                    start=spec.get("start", ""),
                    end=spec.get("end", ""),
                )

            cut_pages = cut(pages)
            if cut_pages is pages and version.text_source != "ocr" and ocr and ocr.available:
                # 文字层里数字、大写字母错位时找不到标题行：按页面图像识别后再找一次
                result = await asyncio.to_thread(ocr.run, content, language)
                version.text_source = "ocr"
                version.ocr_required = True
                version.ocr_confidence = result.mean_confidence
                session.add(
                    PipelineEvent(
                        version_id=version.id,
                        step="ocr",
                        status="ok",
                        message=f"文字层里找不到标题行，改用图像识别（{len(result.pages)} 页）",
                    )
                )
                pages, _ = strip_running_headers(result.pages)
                cut_pages = cut(pages)
            if cut_pages is pages:  # 找不到标题行就不入库，免得把别的法令的条文当成这一部
                raise ParseError("摘录页里找不到这部法令的标题行，未入库")
            pages = cut_pages
        drafts, strategy = split_clauses(
            pages, paragraph_mode="line" if parsed.kind == "html" else "blank"
        )
        if not drafts:
            raise ParseError("没有解析出任何文字内容")
        from app.ingestion.quality_card import detect_dominant_language_conflict

        effective_lang = language
        detected_lang = detect_dominant_language_conflict(
            [d.text for d in drafts[:40]], language
        )
        if detected_lang is not None:
            effective_lang = detected_lang
            parent_doc = await session.get(Document, version.document_id)
            if parent_doc is not None:
                parent_doc.language = detected_lang
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="language_guard",
                    status="ok",
                    message=(
                        f"正文文字与原语种标注（{language}）明显不符，"
                        f"已自动校正为 {detected_lang}"
                    ),
                )
            )
        for d in drafts:
            session.add(
                Clause(
                    version_id=version.id,
                    ordinal=d.ordinal,
                    clause_number=d.clause_number,
                    heading=d.heading,
                    section_path=d.section_path,
                    original_text=clean_text(d.text),
                    page_start=d.page_start,
                    page_end=d.page_end,
                    text_hash=ArchiveStore.sha256(clean_text(d.text).encode("utf-8")),
                    language=effective_lang,
                    ocr_required=bool(version.ocr_required),
                    needs_review=True,
                )
            )
        version.state = VersionState.PARSED.value
        version.parsed_at = _now()
        version.parse_strategy = strategy
        version.error = None
        session.add(
            PipelineEvent(
                version_id=version.id,
                step="parse",
                status="ok",
                message=f"{len(drafts)} 条,策略 {strategy}",
            )
        )
        if version.text_source == "ocr":  # 扫描件：解析完就做识别质量检查，通过的记为已核对
            await session.flush()
            from app.ingestion.ocr_check import apply_recognition_check

            await apply_recognition_check(session, version)
        if version.version_no > 1:
            await session.flush()
            from app.knowledge.extractor import handle_new_version_linkage

            link_res = await handle_new_version_linkage(session, version)
            if any(link_res.values()):
                session.add(
                    PipelineEvent(
                        version_id=version.id,
                        step="linkage",
                        status="ok",
                        message=(
                            f"版本更新联动: 复用未变译文 {link_res['reused_translations']} 条, "
                            f"失效旧译文 {link_res['stale_translations']} 条, "
                            f"失效图谱边 {link_res['stale_edges']} 条"
                        ),
                    )
                )
    except Exception as e:  # noqa: BLE001 - 单个版本失败不能拖垮整次运行
        from app.core.jargon import scrub_engineering_jargon

        clean_err = scrub_engineering_jargon(str(e))
        version.state = VersionState.FAILED.value
        version.error = f"{type(e).__name__}: {clean_err or '版面解析失败'}"[:2000]
        session.add(
            PipelineEvent(
                version_id=version.id, step="parse", status="error", message=version.error
            )
        )
        log.warning("解析失败 version=%s: %s", version.id, clean_err)

    if version.state == VersionState.PARSED.value:
        await session.flush()
        try:
            async with session.begin_nested():
                from app.knowledge.legal_terms import rebuild_library

                result = await rebuild_library(session, document_id=version.document_id)
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="terminology",
                    status="ok",
                    message=f"新增来源定义 {result['definitions_added']} 条",
                )
            )
        except (
            Exception
        ) as exc:  # A derived index failure must not discard successfully parsed sources.
            session.add(
                PipelineEvent(
                    version_id=version.id,
                    step="terminology",
                    status="error",
                    message=f"术语索引待重试: {type(exc).__name__}",
                )
            )
            log.warning("术语索引失败 version=%s: %s", version.id, type(exc).__name__)


async def screen_document(
    s: AsyncSession, doc: Document, version: DocumentVersion, stats: Stats | None = None
) -> None:
    """入库把关：文件是不是法律文书；同一份文件是否被挂在了别的标题下。

    1. 文书性质（legal_nature）：非法律资料（白皮书、研究报告、机构介绍页、办事表格）不进入法律库。
       这里不新增状态：直接标成 out_of_scope 并写明理由，法律库检索本来就会跳过它，文件原样留档。
       人工设定过的判定（relevance_source='manual'）不会被覆盖；模型不可用或没把握时保持原状，不猜。
    2. 重复挂载：不同文档下出现完全相同的文件哈希，说明有一方挂错了（实测发生过：
       个人数据保护法条目下存的是自动驾驶申请表）。只记录告警事件，由人决定哪个是对的，不自动改库。
    """
    if version.state != VersionState.PARSED.value:
        return
    # 2. 重复挂载
    twins = (
        await s.execute(
            select(Document.id, Document.title)
            .join(DocumentVersion, DocumentVersion.document_id == Document.id)
            .where(DocumentVersion.content_hash == version.content_hash, Document.id != doc.id)
            .distinct()
        )
    ).all()
    if twins:
        s.add(
            PipelineEvent(
                version_id=version.id,
                step="duplicate_file",
                status="error",
                message="同一份文件同时挂在多个文档下，其中必有一处挂错，请核对: "
                + doc.title[:60]
                + " <-> "
                + " | ".join(t[:60] for _, t in twins),
            )
        )
    # 1. 文书性质
    if doc.relevance_source == "manual":
        return
    sample_rows = (
        (
            await s.execute(
                select(Clause.original_text)
                .where(Clause.version_id == version.id)
                .order_by(Clause.ordinal)
                .limit(4)
            )
        )
        .scalars()
        .all()
    )
    verdict = await classify_legal_nature(
        title=doc.title,
        source_url=doc.source_url,
        document_type=doc.document_type,
        country_code=doc.country_code,
        sample_text="\n".join(t[:450] for t in sample_rows),
        pages=version.page_count,
    )
    if verdict is None:
        return
    s.add(
        PipelineEvent(
            version_id=version.id,
            step="legal_nature",
            status="ok",
            message=f"{NATURE_LABEL[verdict.nature]}（{verdict.confidence}）：{verdict.reason}",
        )
    )
    if verdict.nature == "non_legal" and verdict.confidence == "high":
        from app.ingestion.safety import cascade_retire_for_inactive_document

        doc.relevance = "out_of_scope"
        doc.relevance_source = "llm"
        doc.relevance_note = f"非法律资料，不进入法律库：{verdict.reason}"
        await cascade_retire_for_inactive_document(s, doc.id, reason="判定为非法律资料自动退场")
    elif verdict.confidence == "low" and doc.relevance == "relevant":
        # 没把握：不擅自排除，但也不当作已确认——放进待确认，由管理端处理
        doc.relevance = "needs_review"
        doc.relevance_note = (
            f"文书性质判定把握不足（{NATURE_LABEL[verdict.nature]}）：{verdict.reason}"
        )
    if stats is not None and verdict.nature == "non_legal":
        stats.messages.append(f"{doc.source_url}: 判定为非法律资料")


class _PrecomputedOcr:
    """把已经跑完的 OCR 结果交给 parse_version，避免同一份扫描件再识别一遍（一页要近一分钟）。"""

    available = True

    def __init__(self, result) -> None:
        self._result = result

    def run(self, content: bytes, language: str, max_pages: int | None = None):
        return self._result


async def upgrade_ocr_version(
    session: AsyncSession,
    archive: ArchiveStore,
    version: DocumentVersion,
    language: str,
    ocr: OcrEngine,
    *,
    accept_equal: bool = False,
) -> dict:
    """用更好的 OCR 重新识别一份扫描件，识别结果确实更好才替换旧条款。

    “已有条款不可原位重建”保护的是被引用的证据；扫描件早期的识别结果常常残缺
    （埃及法 31 页只读出 15 条）。
    所以：新结果在“可用页数 → 条号数 → 字符数”上严格更好才替换；旧条款原文先整体留档到流水线记录；
    如果旧条款已被证据台账引用，数据库外键会拒绝删除，此时整体回滚、保持原样，不会留下半截数据。"""
    from sqlalchemy import delete

    from app.ingestion.page_quality import document_quality

    if version.text_source != "ocr":
        return {"status": "skipped", "reason": "不是 OCR 版本"}
    rows = (
        await session.execute(
            select(Clause.page_start, Clause.original_text)
            .where(Clause.version_id == version.id)
            .order_by(Clause.ordinal)
        )
    ).all()
    by_page: dict[int, list[str]] = {}
    for page, text in rows:
        by_page.setdefault(page or 0, []).append(text)
    n_pages = version.page_count or max(by_page, default=0)
    old_pages = ["\n".join(by_page.get(p, [])) for p in range(1, n_pages + 1)]
    content = archive.read(version.archive_path)
    result = await asyncio.to_thread(ocr.run, content, language)
    old_q = document_quality(old_pages, language)
    new_q = document_quality(result.pages, language)
    # accept_equal：识别引擎本身改进了（如新增预处理），但“可读页数、条号数”没有变化时，
    # 这两项指标量不出文字准确率的提升，允许在不变差的前提下替换。
    worse = new_q[:2] < old_q[:2] if accept_equal else new_q <= old_q
    if worse:
        return {"status": "kept_old", "old": old_q, "new": new_q}
    old_clauses = len(rows)
    old_snapshot = json.dumps(
        [{"page": p, "text": t[:300]} for p, t in rows[:200]], ensure_ascii=False
    )
    try:
        async with session.begin_nested():
            await session.execute(delete(Clause).where(Clause.version_id == version.id))
    except Exception as exc:  # noqa: BLE001 - 外键拒绝删除=旧条款已被引用，原样保留
        return {
            "status": "kept_old_referenced",
            "old": old_q,
            "new": new_q,
            "error": str(exc)[:200],
        }
    session.add(
        PipelineEvent(
            version_id=version.id,
            step="ocr_upgrade",
            status="ok",
            message=(
                f"重新识别：可读页数 {old_q[0]}→{new_q[0]}，条号 {old_q[1]}→{new_q[1]}；"
                f"替换旧条款 {old_clauses} 条。旧条款开头存档：{old_snapshot}"
            ),
        )
    )
    version.state = VersionState.DOWNLOADED.value
    await parse_version(session, archive, version, language, _PrecomputedOcr(result))  # type: ignore[arg-type]
    return {"status": "upgraded", "old": old_q, "new": new_q, "old_clauses": old_clauses}


async def _process_candidate(
    sf: SessionFactory,
    fetcher: PoliteFetcher,
    archive: ArchiveStore,
    site: SiteSnapshot,
    cand: Candidate,
    stats: Stats,
    ocr: OcrEngine | None = None,
) -> None:
    from app.updates.service import note_discovery, observe_fetch

    await note_discovery(sf, site, cand)
    async with sf() as s:
        doc = (
            await s.execute(
                select(Document).where(Document.site_id == site.id, Document.source_url == cand.url)
            )
        ).scalar_one_or_none()
        if doc is None:
            title = _title_from(cand)
            doc_type = cand.document_type or site.document_type
            rel_val, rel_note = assess_document_relevance(title, cand.url, doc_type)
            doc = Document(
                site_id=site.id,
                country_code=site.country_code,
                source_url=cand.url,
                title=title,
                language=site.language,
                document_type=doc_type,
                instrument_family=cand.instrument_family,
                instrument_kind=cand.instrument_kind,
                relevance=rel_val,
                relevance_note=rel_note,
            )
            s.add(doc)
            await s.flush()
            stats.documents_new += 1
        else:
            if cand.instrument_family and not doc.instrument_family:
                doc.instrument_family = cand.instrument_family
            if cand.instrument_kind and not doc.instrument_kind:
                doc.instrument_kind = cand.instrument_kind
            if not doc.relevance_note:
                doc.relevance, doc.relevance_note = assess_document_relevance(
                    doc.title, doc.source_url, doc.document_type
                )
        latest = (
            await s.execute(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == doc.id)
                .order_by(DocumentVersion.version_no.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        try:
            res = await fetcher.get(
                cand.url,
                etag=latest.http_etag if latest else None,
                last_modified=latest.http_last_modified if latest else None,
            )
        except (BlockedError, FetchError) as e:
            if site.strategy == Strategy.DIRECT.value and latest is None:
                await s.rollback()
                raise
            # Already-parsed official regulations remain intact in the archive; do not overwrite
            # their clean state with routine anti-bot/robots revisit blocks.
            if latest is None or latest.state != VersionState.PARSED.value:
                doc.last_error = str(e)[:2000]
            doc.last_checked_at = _now()
            stats.errors += 1
            stats.messages.append(f"{cand.url}: {e}")
            await s.commit()
            return

        doc.last_checked_at = _now()
        observed_at = _now()
        doc.last_error = None
        if res.not_modified or res.content is None:
            if latest is not None:
                body = archive.read(latest.archive_path)
                if ArchiveStore.sha256(body) != latest.content_hash:
                    raise ValueError("已有归档哈希不匹配，不能记录来源观察")
                await observe_fetch(s, doc, latest, observed_at=observed_at)
            await s.commit()
            return

        existing = (
            await s.execute(
                select(DocumentVersion)
                .where(
                    DocumentVersion.document_id == doc.id,
                    DocumentVersion.content_hash == ArchiveStore.sha256(res.content),
                )
                .order_by(DocumentVersion.version_no.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:  # 内容与某个已有版本完全相同,不产生新版本
            body = archive.read(existing.archive_path)
            if ArchiveStore.sha256(body) != existing.content_hash:
                raise ValueError("已有归档哈希不匹配，不能记录来源观察")
            await observe_fetch(s, doc, existing, archived_previous=latest, observed_at=observed_at)
            s.add(
                PipelineEvent(
                    version_id=existing.id,
                    step="refetch",
                    status="ok",
                    message=f"真实重新下载与已有归档一致，sha256={existing.content_hash}；"
                    f"final_url={res.url}",
                )
            )
            await s.commit()
            return

        from sqlalchemy import text as sa_text

        await s.execute(
            sa_text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"doc_ver:{site.country_code}:{cand.url}"},
        )
        await s.scalar(select(Document.id).where(Document.id == doc.id).with_for_update())
        latest_no = (
            await s.execute(
                select(DocumentVersion.version_no)
                .where(DocumentVersion.document_id == doc.id)
                .order_by(DocumentVersion.version_no.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        digest, rel = archive.put(res.content)
        version = DocumentVersion(
            document_id=doc.id,
            version_no=(latest_no + 1) if latest_no else 1,
            content_hash=digest,
            archive_path=rel,
            size_bytes=len(res.content),
            mime_type=res.mime or "application/octet-stream",
            final_url=res.url[:2048],
            http_etag=res.etag,
            http_last_modified=res.last_modified,
            published_date=cand.published_date,
            official_number=cand.official_number,
            metadata_source="official_index"
            if (cand.published_date or cand.official_number)
            else None,
        )
        s.add(version)
        await s.flush()
        s.add(
            PipelineEvent(
                version_id=version.id,
                step="download",
                status="ok",
                message=f"{len(res.content)} 字节,sha256={digest[:12]}",
            )
        )
        stats.versions_new += 1
        await parse_version(s, archive, version, site.language, ocr)
        await screen_document(s, doc, version, stats)
        await observe_fetch(s, doc, version, archived_previous=latest, observed_at=observed_at)
        if version.state in (VersionState.FAILED.value, VersionState.NEEDS_OCR.value):
            doc.last_error = version.error or f"原文尚未解析完成: {version.state}"
            stats.errors += 1
            stats.messages.append(f"{cand.url}: {doc.last_error}")
        await s.commit()


async def ingest_site(
    sf: SessionFactory,
    fetcher: PoliteFetcher,
    archive: ArchiveStore,
    site_id: uuid.UUID,
    *,
    trigger: str,
    ocr: OcrEngine | None = None,
) -> uuid.UUID:
    """执行一次站点采集,返回运行记录 id。"""
    async with sf() as s:
        site_row = await s.get(SourceSite, site_id)
        if site_row is None:
            raise LookupError(f"站点不存在: {site_id}")
        run = CrawlRun(site_id=site_id, trigger=trigger)
        s.add(run)
        await s.flush()
        run_id = run.id
        if not terms_permit_crawl(site_row):
            run.status = RunStatus.SKIPPED.value
            run.finished_at = _now()
            run.message = "来源使用条款尚未确认或确认范围不适用于当前环境,未执行抓取"
            await s.commit()
            return run_id
        site = SiteSnapshot(
            id=site_row.id,
            country_code=site_row.country_code,
            language=site_row.language,
            document_type=site_row.document_type,
            publisher=site_row.publisher,
            entry_url=site_row.entry_url,
            strategy=site_row.strategy,
            config=dict(site_row.config or {}),
        )
        await s.commit()

    stats = Stats()
    status = RunStatus.SUCCESS
    message: str | None = None
    try:
        candidates = await discover(fetcher, site, stats)
        stats.links_found = len(candidates)
        for cand in candidates:
            await _process_candidate(sf, fetcher, archive, site, cand, stats, ocr)
        if stats.errors:
            status = RunStatus.PARTIAL
            message = "; ".join(stats.messages[:5])
        elif not candidates:
            status = RunStatus.PARTIAL
            message = "未发现任何原文链接,请检查站点配置或页面结构是否变化"
    except (BlockedError, FetchError) as e:
        status = RunStatus.FAILED
        stats.errors += 1
        message = str(e)[:2000]
    except Exception as e:  # noqa: BLE001
        status = RunStatus.FAILED
        stats.errors += 1
        message = f"{type(e).__name__}: {e}"[:2000]
        log.exception("站点采集异常 site=%s", site_id)

    async with sf() as s:
        run = await s.get(CrawlRun, run_id)
        site_row = await s.get(SourceSite, site_id)
        assert run is not None and site_row is not None
        run.status = status.value
        run.finished_at = _now()
        run.pages_read = stats.pages_read
        run.links_found = stats.links_found
        run.documents_new = stats.documents_new
        run.versions_new = stats.versions_new
        run.errors = stats.errors
        run.message = message
        site_row.last_run_at = run.finished_at
        site_row.last_status = status.value
        site_row.consecutive_failures = (
            0
            if status in (RunStatus.SUCCESS, RunStatus.PARTIAL)
            else site_row.consecutive_failures + 1
        )
        await s.commit()
    return run_id
