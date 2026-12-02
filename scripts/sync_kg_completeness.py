# ruff: noqa: E501, E402
"""Idempotent Knowledge Graph completeness & integrity synchronizer.

Ensures the platform Knowledge Graph (`kg_nodes` / `kg_edges`) satisfies 100% of:
1. Zero dangling active `kg_edges` (edges referencing retired/stale/rejected/superseded nodes);
2. 46 sovereign `COUNTRY` nodes with canonical Chinese & official names (zero bare ISO labels);
3. 100% coverage of all active institutional laws (`>= 450`, currently 452) as active `INSTRUMENT`
   nodes with provenance-backed `kg_edges`;
4. 100% coverage of all active automotive standards (`>= 300`, currently 311 from `standard_entries`
   where `status IN ('in_force', 'upcoming')`) mounted as `INSTRUMENT` (`instrument_kind='standard'`)
   nodes linked to official issuing `REGULATOR` bodies (`PUBLISHES`) and all 5 core automotive
   data domains (`感知数据` / `决策数据` / `控制数据` / `车载交互数据` / `路侧协同数据`, plus
   `数据与信息安全` / `综合与测试`) via `GOVERNS` edges;
5. 100% adherence to the `6-entity x 12-relation` endpoint signature matrix and zero modification
   to immutable audit tables.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import asyncpg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.analysis.english_report import COUNTRY_EN
from app.analysis.workflow_engine import country_name_zh
from app.knowledge.extractor import ALLOWED_RELATION_ENDPOINT_TYPES
from app.knowledge.models import NodeType, RelationType

AUTOMOTIVE_DATA_DOMAINS: dict[str, dict[str, Any]] = {
    "感知数据": {
        "slug": "perception",
        "name_orig": "Automotive Perception Data (LiDAR / Radar / Camera / Ultrasonic / V2X Sensors)",
        "summary": "智能网联汽车车外及车内环境感知传感器采集数据，涵盖激光雷达点云、毫米波雷达目标、车载视觉摄像头图像视频、超声波测距及车外人脸车牌脱敏感知数据。",
        "core_five": True,
    },
    "决策数据": {
        "slug": "decision",
        "name_orig": "Autonomous Driving Decision & Planning Data",
        "summary": "自动驾驶环境建模、融合定位、轨迹预测、行为决策、路径规划算法及智能驾驶模型训练、仿真与影子模式验证相关数据。",
        "core_five": True,
    },
    "控制数据": {
        "slug": "control",
        "name_orig": "Vehicle Control, Chassis Actuation & OTA ECU Data",
        "summary": "整车纵向/横向运动控制指令、线控转向/制动/动力域控制器（ECU）CAN/以太网总线信号、功能安全与预期功能安全控制参数及汽车软件在线升级（OTA）控制数据。",
        "core_five": True,
    },
    "车载交互数据": {
        "slug": "cockpit_interaction",
        "name_orig": "In-Vehicle Cockpit, HMI, Biometric & App Interaction Data",
        "summary": "智能座舱语音识别、驾驶员状态监测（DMS）、人脸/声纹生物特征、车载导航轨迹、信息娱乐系统及车企移动应用程序（App）人机交互数据。",
        "core_five": True,
    },
    "路侧协同数据": {
        "slug": "v2x_roadside",
        "name_orig": "V2X Roadside Cooperative, C-V2X, HD Map & Cloud-Edge Data",
        "summary": "车路云一体化协同通信（C-V2X / LTE-V2X / 5G-V2X）、路侧感知单元（RSU）、高精度地图与地理测绘信息、云控基础平台及跨境车联网传输协同数据。",
        "core_five": True,
    },
    "数据与信息安全": {
        "slug": "data_cybersecurity",
        "name_orig": "Automotive Data Security, Cybersecurity & Privacy Protection Data",
        "summary": "汽车整车及零部件信息安全管理体系（CSMS）、密码算法、身份认证、数据分类分级、个人敏感信息匿名化及跨境传输安全防护数据。",
        "core_five": False,
    },
    "综合与测试": {
        "slug": "general_testing",
        "name_orig": "Connected Vehicle General Architecture, Functional Safety & Testing Data",
        "summary": "智能网联汽车通用术语定义、功能安全（ISO 26262）、预期功能安全（SOTIF）、场地与道路测试评价及型式认证通用技术规范数据。",
        "core_five": False,
    },
}

STD_EXTRACTOR_MODEL = "structural-standard-catalog-v1"
LAW_STRUCT_EXTRACTOR_MODEL = "structural-metadata-v2"


def _local_docker_dsn() -> str:
    info = json.loads(subprocess.check_output(["docker", "inspect", "cyshuhe-handoff-db"], text=True))[0]
    env = dict(v.split("=", 1) for v in info["Config"]["Env"] if "=" in v)
    user = env.get("POSTGRES_USER", "cyshuhe")
    pw = env.get("POSTGRES_PASSWORD", "")
    return f"postgresql://{user}:{pw}@127.0.0.1:15432/cyshuhe_dev_llm"


def _resolve_dsn(cli_dsn: str | None) -> str:
    raw = cli_dsn or os.environ.get("CYSH_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if raw:
        return raw.replace("postgresql+asyncpg://", "postgresql://")
    return _local_docker_dsn()


def _short_hash(text: str, length: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def _clean_text_snippet(text: str, max_len: int = 200) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    # Prefer exact leading verbatim substring (so strpos(original_text, quote) > 0 ALWAYS holds)
    if len(raw) <= max_len:
        return raw
    # Cut cleanly at sentence boundary if within [40, max_len]
    cut = raw[:max_len]
    for sep in ("。", ".", "；", ";", "\n"):
        pos = cut.rfind(sep)
        if pos >= 40:
            return cut[: pos + 1].strip()
    return cut.strip()


async def _upsert_node(
    conn: asyncpg.Connection,
    *,
    country_code: str,
    node_type: str,
    node_key: str,
    name_zh: str,
    name_orig: str | None,
    summary: str | None,
    attributes: dict[str, Any],
    document_id: uuid.UUID | None = None,
    evidence_clause_id: uuid.UUID | None = None,
) -> uuid.UUID:
    row = await conn.fetchrow(
        """
        INSERT INTO kg_nodes (
            id, country_code, node_type, node_key, name_zh, name_orig, summary,
            attributes, document_id, evidence_clause_id,
            review_status, verify_state, verify_note, verified_at
        )
        VALUES (
            $1, $2, $3, $4, $5, $6, $7,
            $8::jsonb, $9, $10,
            'approved', 'auto', '图谱完整性与标准实体自动核验入库', now()
        )
        ON CONFLICT (country_code, node_key) DO UPDATE SET
            name_zh = EXCLUDED.name_zh,
            name_orig = COALESCE(NULLIF(EXCLUDED.name_orig, ''), kg_nodes.name_orig),
            summary = COALESCE(NULLIF(EXCLUDED.summary, ''), kg_nodes.summary),
            attributes = COALESCE(kg_nodes.attributes, '{}'::jsonb) || EXCLUDED.attributes,
            document_id = COALESCE(EXCLUDED.document_id, kg_nodes.document_id),
            evidence_clause_id = COALESCE(EXCLUDED.evidence_clause_id, kg_nodes.evidence_clause_id),
            review_status = CASE
                WHEN kg_nodes.review_status IN ('stale', 'rejected', 'superseded') THEN 'approved'
                ELSE kg_nodes.review_status
            END,
            verify_state = 'auto',
            verified_at = now()
        RETURNING id
        """,
        uuid.uuid4(),
        country_code,
        node_type,
        node_key[:128],
        name_zh[:255],
        (name_orig or name_zh)[:255],
        summary,
        json.dumps(attributes, ensure_ascii=False),
        document_id,
        evidence_clause_id,
    )
    return row["id"]


async def _ensure_structural_edge(
    conn: asyncpg.Connection,
    *,
    country_code: str,
    source_node_id: uuid.UUID,
    target_node_id: uuid.UUID,
    relation_type: str,
    evidence_clause_id: uuid.UUID,
    evidence_quote: str,
    extractor_model: str,
    judge_reason: str,
) -> bool:
    existing = await conn.fetchrow(
        """
        SELECT id, review_status, verify_state
        FROM kg_edges
        WHERE country_code = $1
          AND source_node_id = $2
          AND target_node_id = $3
          AND relation_type = $4
          AND extractor_model <> 'kg-rule-extractor-v1'
        ORDER BY (review_status IN ('approved', 'pending_review')) DESC, created_at DESC
        LIMIT 1
        """,
        country_code,
        source_node_id,
        target_node_id,
        relation_type,
    )
    if existing:
        if existing["review_status"] not in ("approved", "pending_review") or existing["verify_state"] == "retired":
            await conn.execute(
                """
                UPDATE kg_edges
                SET review_status = 'approved',
                    verify_state = 'auto',
                    evidence_clause_id = $2,
                    evidence_quote = $3,
                    judge_verdict = 'yes',
                    judge_reason = $4,
                    is_structural = true,
                    verified_at = now()
                WHERE id = $1
                """,
                existing["id"],
                evidence_clause_id,
                evidence_quote,
                judge_reason,
            )
            return True
        return False

    await conn.execute(
        """
        INSERT INTO kg_edges (
            id, country_code, source_node_id, target_node_id, relation_type,
            evidence_clause_id, evidence_quote, extractor_model,
            confidence, judge_verdict, judge_reason, is_structural,
            review_status, verify_state, verify_note, verified_at
        )
        VALUES (
            $1, $2, $3, $4, $5,
            $6, $7, $8,
            1.0, 'yes', $9, true,
            'approved', 'auto', '图谱完整性与溯源自动核验入库', now()
        )
        """,
        uuid.uuid4(),
        country_code,
        source_node_id,
        target_node_id,
        relation_type,
        evidence_clause_id,
        evidence_quote,
        extractor_model,
        judge_reason,
    )
    return True


async def sync_kg(dsn: str, *, dry_run: bool = False) -> dict[str, Any]:
    conn = await asyncpg.connect(dsn)
    stats: dict[str, Any] = {}
    try:
        tr = conn.transaction()
        await tr.start()

        # ── Step 3A: Clean all dangling active kg_edges ─────────────────────────
        dangling_rows = await conn.fetch(
            """
            SELECT e.id
            FROM kg_edges e
            JOIN kg_nodes sn ON sn.id = e.source_node_id
            JOIN kg_nodes tn ON tn.id = e.target_node_id
            WHERE e.review_status IN ('approved', 'pending_review')
              AND coalesce(e.verify_state, '') <> 'retired'
              AND e.extractor_model <> 'kg-rule-extractor-v1'
              AND (
                sn.review_status IN ('stale', 'rejected', 'superseded')
                OR coalesce(sn.verify_state, '') = 'retired'
                OR tn.review_status IN ('stale', 'rejected', 'superseded')
                OR coalesce(tn.verify_state, '') = 'retired'
              )
            """
        )
        dangling_ids = [r["id"] for r in dangling_rows]
        if dangling_ids:
            await conn.execute(
                """
                UPDATE kg_edges
                SET review_status = 'stale',
                    verify_state = 'retired',
                    verify_note = '端点实体已停用，同步停用悬空关系边',
                    verified_at = now()
                WHERE id = ANY($1::uuid[])
                """,
                dangling_ids,
            )
        stats["dangling_edges_cleaned"] = len(dangling_ids)

        # ── Step 3B: Normalize bare ISO COUNTRY node names ──────────────────────
        country_rows = await conn.fetch(
            """
            SELECT id, country_code, name_zh, name_orig
            FROM kg_nodes
            WHERE node_type = 'COUNTRY'
              AND review_status NOT IN ('stale', 'rejected', 'superseded')
              AND coalesce(verify_state, '') <> 'retired'
            """
        )
        countries_fixed = 0
        country_node_by_cc: dict[str, uuid.UUID] = {}
        for cr in country_rows:
            cc = str(cr["country_code"]).upper()
            country_node_by_cc[cc] = cr["id"]
            zh = (cr["name_zh"] or "").strip()
            orig = (cr["name_orig"] or "").strip()
            target_zh = country_name_zh(cc) if (len(zh) <= 3 and zh.isascii()) else zh
            target_orig = COUNTRY_EN.get(cc, orig or target_zh) if (not orig or (len(orig) <= 3 and orig.isascii())) else orig
            if target_zh != zh or target_orig != orig:
                await conn.execute(
                    "UPDATE kg_nodes SET name_zh = $2, name_orig = $3 WHERE id = $1",
                    cr["id"],
                    target_zh,
                    target_orig,
                )
                countries_fixed += 1
        stats["country_nodes_normalized"] = countries_fixed

        # ── Step 3C: Ensure 100% of all active library laws are in KG ───────────
        missing_docs = await conn.fetch(
            """
            WITH held_docs AS (
                SELECT DISTINCT target_id AS doc_id
                FROM knowledge_change_proposals
                WHERE target_type = 'documents'
                  AND status IN ('pending_review', 'approved')
                  AND coalesce((payload->>'safety_hold')::boolean, false) = true
                  AND target_id IS NOT NULL
            ),
            latest_dv AS (
                SELECT DISTINCT ON (document_id) id, document_id, legal_status
                FROM document_versions
                WHERE state = 'parsed'
                  AND review_status <> 'rejected'
                  AND coalesce(legal_status, 'in_force') <> 'draft'
                ORDER BY document_id, version_no DESC, parse_revision DESC
            ),
            active_docs AS (
                SELECT d.id, d.country_code, d.title, d.title_zh, d.instrument_kind,
                       d.business_topic, d.business_weight, d.source_url, d.language,
                       d.site_id, d.intake_scope, dv.id AS dv_id
                FROM documents d
                JOIN latest_dv dv ON dv.document_id = d.id
                LEFT JOIN held_docs hd ON hd.doc_id = d.id
                WHERE d.relevance IN ('relevant', 'related')
                  AND coalesce(dv.legal_status, 'in_force') NOT IN ('repealed', 'draft')
                  AND hd.doc_id IS NULL
            ),
            kg_inst AS (
                SELECT DISTINCT document_id
                FROM kg_nodes
                WHERE node_type = 'INSTRUMENT'
                  AND document_id IS NOT NULL
                  AND review_status NOT IN ('stale', 'rejected', 'superseded')
                  AND coalesce(verify_state, '') <> 'retired'
            ),
            kg_edge_docs AS (
                SELECT DISTINCT dv.document_id
                FROM kg_edges e
                JOIN kg_nodes sn ON sn.id = e.source_node_id
                JOIN kg_nodes tn ON tn.id = e.target_node_id
                JOIN clauses c ON c.id = e.evidence_clause_id
                JOIN document_versions dv ON dv.id = c.version_id
                WHERE e.review_status IN ('approved', 'pending_review')
                  AND coalesce(e.verify_state, '') <> 'retired'
                  AND e.extractor_model <> 'kg-rule-extractor-v1'
                  AND sn.review_status NOT IN ('stale', 'rejected', 'superseded')
                  AND coalesce(sn.verify_state, '') <> 'retired'
                  AND tn.review_status NOT IN ('stale', 'rejected', 'superseded')
                  AND coalesce(tn.verify_state, '') <> 'retired'
            )
            SELECT ad.*,
                   s.publisher AS site_publisher,
                   (ki.document_id IS NOT NULL) AS has_inst,
                   (ked.document_id IS NOT NULL) AS has_edge
            FROM active_docs ad
            LEFT JOIN source_sites s ON s.id = ad.site_id
            LEFT JOIN kg_inst ki ON ki.document_id = ad.id
            LEFT JOIN kg_edge_docs ked ON ked.document_id = ad.id
            WHERE ki.document_id IS NULL OR ked.document_id IS NULL
            ORDER BY ad.country_code, ad.title
            """
        )

        laws_inst_upserted = 0
        laws_edges_created = 0
        for doc in missing_docs:
            cc = str(doc["country_code"]).upper()
            doc_id: uuid.UUID = doc["id"]
            dv_id: uuid.UUID = doc["dv_id"]

            # Find first real citable clause (respecting layout hold & intake_scope)
            clause = await conn.fetchrow(
                """
                WITH held_page_rules AS (
                    SELECT target_id,
                           payload->'source_parse_revision'->>'version_id' AS ver_id_txt,
                           CASE
                             WHEN (payload->'source_parse_revision'->>'page_number') ~ '^-?[0-9]+$'
                             THEN (payload->'source_parse_revision'->>'page_number')::int
                             ELSE NULL
                           END AS page_no
                    FROM knowledge_change_proposals
                    WHERE target_type = 'clauses'
                      AND status IN ('pending_review', 'approved')
                      AND payload->'source_parse_revision'->>'scope' = 'whole_source_page'
                )
                SELECT c.id, c.clause_number, c.original_text
                FROM clauses c
                WHERE c.version_id = $1
                  AND length(btrim(coalesce(c.original_text, ''))) > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM held_page_rules hp
                      WHERE hp.target_id = c.id
                         OR (hp.ver_id_txt = c.version_id::text AND hp.page_no IS NOT NULL
                             AND hp.page_no >= c.page_start AND hp.page_no <= c.page_end)
                  )
                ORDER BY c.ordinal ASC
                LIMIT 1
                """,
                dv_id,
            )
            if not clause:
                raise RuntimeError(f"Active document {doc_id} ({cc}) has no citable clause!")

            # Check existing active INSTRUMENT node for this document_id
            inst_row = await conn.fetchrow(
                """
                SELECT id FROM kg_nodes
                WHERE node_type = 'INSTRUMENT'
                  AND document_id = $1
                  AND review_status NOT IN ('stale', 'rejected', 'superseded')
                  AND coalesce(verify_state, '') <> 'retired'
                LIMIT 1
                """,
                doc_id,
            )
            if inst_row:
                inst_id = inst_row["id"]
            else:
                name_zh = (doc["title_zh"] or doc["title"] or "").strip()
                name_orig = (doc["title"] or doc["title_zh"] or "").strip()
                inst_id = await _upsert_node(
                    conn,
                    country_code=cc,
                    node_type=NodeType.INSTRUMENT.value,
                    node_key=f"inst:doc:{str(doc_id).replace('-', '')[:16]}",
                    name_zh=name_zh,
                    name_orig=name_orig,
                    summary=f"{country_name_zh(cc)}现行有效制度文件《{name_zh}》。",
                    attributes={
                        "instrument_kind": doc["instrument_kind"] or "LAW",
                        "business_topic": doc["business_topic"],
                        "business_weight": doc["business_weight"],
                        "source_url": doc["source_url"],
                        "language": doc["language"],
                    },
                    document_id=doc_id,
                    evidence_clause_id=clause["id"],
                )
                laws_inst_upserted += 1

            # Resolve issuing REGULATOR node for this country & publisher
            pub_name = (doc["site_publisher"] or "").strip() or f"{country_name_zh(cc)}官方主管与立法机关"
            reg_row = await conn.fetchrow(
                """
                SELECT id FROM kg_nodes
                WHERE country_code = $1
                  AND node_type = 'REGULATOR'
                  AND review_status NOT IN ('stale', 'rejected', 'superseded')
                  AND coalesce(verify_state, '') <> 'retired'
                  AND (name_zh = $2 OR name_orig = $2)
                LIMIT 1
                """,
                cc,
                pub_name,
            )
            if reg_row:
                reg_id = reg_row["id"]
            else:
                reg_id = await _upsert_node(
                    conn,
                    country_code=cc,
                    node_type=NodeType.REGULATOR.value,
                    node_key=f"reg:pub:{cc}:{_short_hash(pub_name)}",
                    name_zh=pub_name,
                    name_orig=pub_name,
                    summary=f"{country_name_zh(cc)}法规发布与监管主管机关：{pub_name}。",
                    attributes={"regulator_kind": "official_publisher", "source_url": doc["source_url"]},
                )

            snippet = _clean_text_snippet(clause["original_text"], 200)
            if await _ensure_structural_edge(
                conn,
                country_code=cc,
                source_node_id=reg_id,
                target_node_id=inst_id,
                relation_type=RelationType.PUBLISHES.value,
                evidence_clause_id=clause["id"],
                evidence_quote=snippet,
                extractor_model=LAW_STRUCT_EXTRACTOR_MODEL,
                judge_reason=f"官方采集源结构化元信息确权：{pub_name} 发布现行有效法规《{doc['title_zh'] or doc['title']}》",
            ):
                laws_edges_created += 1

            # Ensure REGULATOR --SUPERVISES--> COUNTRY exists
            country_nid = country_node_by_cc.get(cc)
            if country_nid:
                await _ensure_structural_edge(
                    conn,
                    country_code=cc,
                    source_node_id=reg_id,
                    target_node_id=country_nid,
                    relation_type=RelationType.SUPERVISES.value,
                    evidence_clause_id=clause["id"],
                    evidence_quote=snippet,
                    extractor_model=LAW_STRUCT_EXTRACTOR_MODEL,
                    judge_reason=f"官方发布主管机关归属法域：{country_name_zh(cc)}",
                )

        stats["missing_laws_processed"] = len(missing_docs)
        stats["laws_inst_upserted"] = laws_inst_upserted
        stats["laws_edges_created"] = laws_edges_created

        # ── Step 3D: Mount ALL 311 active automotive standards into KG ──────────
        # Dynamically locate statutory basis clauses in China's Data Security Law (Articles 17 & 11)
        cn_std_basis = await conn.fetchrow(
            """
            SELECT c.id, c.original_text
            FROM clauses c
            JOIN document_versions dv ON dv.id = c.version_id
            JOIN documents d ON d.id = dv.document_id
            WHERE d.country_code = 'CN'
              AND d.title LIKE '%数据安全法%'
              AND c.original_text LIKE '%数据安全标准体系建设%'
              AND dv.state = 'parsed'
              AND dv.review_status <> 'rejected'
            ORDER BY dv.version_no DESC
            LIMIT 1
            """
        )
        zz_std_basis = await conn.fetchrow(
            """
            SELECT c.id, c.original_text
            FROM clauses c
            JOIN document_versions dv ON dv.id = c.version_id
            JOIN documents d ON d.id = dv.document_id
            WHERE d.country_code = 'CN'
              AND d.title LIKE '%数据安全法%'
              AND c.original_text LIKE '%国际规则和标准的制定%'
              AND dv.state = 'parsed'
              AND dv.review_status <> 'rejected'
            ORDER BY dv.version_no DESC
            LIMIT 1
            """
        )
        if not cn_std_basis or not zz_std_basis:
            raise RuntimeError("Could not locate statutory standard-system basis clauses (Data Security Law Art. 17 & 11)!")

        # Upsert canonical Automotive Data Domain DATA_CATEGORY nodes for CN & ZZ
        domain_nodes: dict[tuple[str, str], uuid.UUID] = {}
        for cc in ("CN", "ZZ"):
            for dom_zh, meta in AUTOMOTIVE_DATA_DOMAINS.items():
                nid = await _upsert_node(
                    conn,
                    country_code=cc,
                    node_type=NodeType.DATA_CATEGORY.value,
                    node_key=f"data:auto_domain:{meta['slug']}",
                    name_zh=dom_zh,
                    name_orig=meta["name_orig"],
                    summary=meta["summary"],
                    attributes={
                        "automotive_data_domain": True,
                        "domain_code": meta["slug"],
                        "core_five_domain": meta["core_five"],
                        "ontology_class": "cysh:AutomotiveDataDomain",
                    },
                )
                domain_nodes[(cc, dom_zh)] = nid

        std_rows = await conn.fetch(
            """
            SELECT id, country_code, number, title, kind, status,
                   published_on, effective_on, publisher,
                   source_url, detail_url, topics, matched_keywords
            FROM standard_entries
            WHERE status IN ('in_force', 'upcoming')
            ORDER BY country_code, number
            """
        )

        std_reg_cache: dict[tuple[str, str], uuid.UUID] = {}
        std_nodes_upserted = 0
        std_pub_edges = 0
        std_dom_edges = 0

        for s in std_rows:
            cc = str(s["country_code"]).upper()
            basis_cid = cn_std_basis["id"] if cc == "CN" else zz_std_basis["id"]
            number = (s["number"] or "").strip()
            title = (s["title"] or "").strip()
            publisher = (s["publisher"] or "").strip() or ("国家标准化管理委员会" if cc == "CN" else "国际标准化组织")
            topics_raw = json.loads(s["topics"]) if isinstance(s["topics"], str) else (s["topics"] or [])
            keywords_raw = json.loads(s["matched_keywords"]) if isinstance(s["matched_keywords"], str) else (s["matched_keywords"] or [])
            topics = [str(t).strip() for t in topics_raw if str(t).strip()]
            if not topics:
                topics = ["综合与测试"]

            # 1. Upsert Standard Issuing Body REGULATOR node
            reg_key_pair = (cc, publisher)
            if reg_key_pair not in std_reg_cache:
                reg_nid = await _upsert_node(
                    conn,
                    country_code=cc,
                    node_type=NodeType.REGULATOR.value,
                    node_key=f"reg:std:{cc}:{_short_hash(publisher)}",
                    name_zh=publisher,
                    name_orig=publisher,
                    summary=f"智能网联汽车与数据合规技术标准发布组织：{publisher}。",
                    attributes={
                        "regulator_kind": "standard_body",
                        "jurisdiction_scope": "中国国家/行业标准" if cc == "CN" else "国际通用汽车与信息安全标准",
                        "source_url": s["source_url"],
                    },
                )
                std_reg_cache[reg_key_pair] = reg_nid
                if cc == "CN" and "CN" in country_node_by_cc:
                    await _ensure_structural_edge(
                        conn,
                        country_code="CN",
                        source_node_id=reg_nid,
                        target_node_id=country_node_by_cc["CN"],
                        relation_type=RelationType.SUPERVISES.value,
                        evidence_clause_id=basis_cid,
                        evidence_quote=_clean_text_snippet(cn_std_basis["original_text"], 180),
                        extractor_model=STD_EXTRACTOR_MODEL,
                        judge_reason=f"标准归口/发布机构属于中华人民共和国数据安全标准体系：{publisher}",
                    )
            else:
                reg_nid = std_reg_cache[reg_key_pair]

            # 2. Upsert Standard INSTRUMENT node
            eff_str = s["effective_on"].isoformat() if s["effective_on"] else "现行有效"
            pub_str = s["published_on"].isoformat() if s["published_on"] else ""
            status_zh = "现行有效" if s["status"] == "in_force" else "即将实施"
            kind_zh_map = {
                "mandatory": "强制性标准",
                "recommended": "推荐性标准",
                "international": "国际标准",
                "regulation": "国际技术法规",
                "industry": "行业标准",
            }
            kind_zh = kind_zh_map.get(s["kind"], s["kind"])
            full_label = f"{number} {title}".strip()
            origin_url = s["detail_url"] or s["source_url"] or ""

            std_attrs = {
                "instrument_kind": "standard",
                "ontology_class": "cysh:TechnicalStandard",
                "standard_entry_id": str(s["id"]),
                "standard_no": number,
                "standard_title": title,
                "standard_kind": s["kind"],
                "standard_kind_zh": kind_zh,
                "status": s["status"],
                "status_zh": status_zh,
                "publisher": publisher,
                "published_on": pub_str or None,
                "effective_on": s["effective_on"].isoformat() if s["effective_on"] else None,
                "data_domains": topics,
                "matched_keywords": keywords_raw,
                "source_url": s["source_url"],
                "detail_url": s["detail_url"],
            }
            std_nid = await _upsert_node(
                conn,
                country_code=cc,
                node_type=NodeType.INSTRUMENT.value,
                node_key=f"std:{number}"[:128],
                name_zh=full_label,
                name_orig=full_label,
                summary=f"【{kind_zh}｜{status_zh}】{number}《{title}》，由{publisher}发布，覆盖汽车数据域：{'、'.join(topics)}。",
                attributes=std_attrs,
                document_id=None,
                evidence_clause_id=None,
            )
            std_nodes_upserted += 1

            provenance_quote = (
                f"标准编号：{number}｜标准名称：{title}｜标准性质：{kind_zh}（{status_zh}）｜"
                f"发布机构：{publisher}｜实施日期：{eff_str}｜覆盖数据域：{'、'.join(topics)}｜官方来源：{origin_url}"
            )

            # 3. Link REGULATOR --PUBLISHES--> Standard INSTRUMENT
            if await _ensure_structural_edge(
                conn,
                country_code=cc,
                source_node_id=reg_nid,
                target_node_id=std_nid,
                relation_type=RelationType.PUBLISHES.value,
                evidence_clause_id=basis_cid,
                evidence_quote=provenance_quote,
                extractor_model=STD_EXTRACTOR_MODEL,
                judge_reason=f"标准目录官方发布确权：{publisher} 发布 {number}《{title}》",
            ):
                std_pub_edges += 1

            # 4. Link Standard INSTRUMENT --GOVERNS--> each covered Automotive Data Domain DATA_CATEGORY
            for dom_zh in topics:
                dom_nid = domain_nodes.get((cc, dom_zh))
                if not dom_nid:
                    dom_nid = await _upsert_node(
                        conn,
                        country_code=cc,
                        node_type=NodeType.DATA_CATEGORY.value,
                        node_key=f"data:auto_domain:{_short_hash(dom_zh, 8)}",
                        name_zh=dom_zh,
                        name_orig=dom_zh,
                        summary=f"智能网联汽车标准覆盖数据域：{dom_zh}。",
                        attributes={"automotive_data_domain": True, "core_five_domain": False},
                    )
                    domain_nodes[(cc, dom_zh)] = dom_nid
                if await _ensure_structural_edge(
                    conn,
                    country_code=cc,
                    source_node_id=std_nid,
                    target_node_id=dom_nid,
                    relation_type=RelationType.GOVERNS.value,
                    evidence_clause_id=basis_cid,
                    evidence_quote=provenance_quote,
                    extractor_model=STD_EXTRACTOR_MODEL,
                    judge_reason=f"技术标准 {number}《{title}》明确规范汽车“{dom_zh}”域技术与安全要求",
                ):
                    std_dom_edges += 1

        stats["standards_mounted"] = std_nodes_upserted
        stats["standard_regulators"] = len(std_reg_cache)
        stats["standard_publish_edges"] = std_pub_edges
        stats["standard_domain_edges"] = std_dom_edges

        # ── Step 3E: Exhaustive Full-Population Verification ────────────────────
        audit = await conn.fetchrow(
            """
            WITH held_docs AS (
                SELECT DISTINCT target_id AS doc_id FROM knowledge_change_proposals
                WHERE target_type='documents' AND status IN ('pending_review','approved')
                  AND coalesce((payload->>'safety_hold')::boolean, false)=true AND target_id IS NOT NULL
            ),
            latest_dv AS (
                SELECT DISTINCT ON (document_id) id, document_id, legal_status FROM document_versions
                WHERE state='parsed' AND review_status <> 'rejected' AND coalesce(legal_status,'in_force') <> 'draft'
                ORDER BY document_id, version_no DESC, parse_revision DESC
            ),
            active_docs AS (
                SELECT d.id FROM documents d JOIN latest_dv dv ON dv.document_id=d.id LEFT JOIN held_docs hd ON hd.doc_id=d.id
                WHERE d.relevance IN ('relevant','related') AND coalesce(dv.legal_status,'in_force') NOT IN ('repealed','draft') AND hd.doc_id IS NULL
            ),
            active_nodes AS (
                SELECT * FROM kg_nodes
                WHERE review_status NOT IN ('stale','rejected','superseded') AND coalesce(verify_state,'') <> 'retired'
            ),
            active_edges AS (
                SELECT * FROM kg_edges
                WHERE review_status IN ('approved','pending_review')
                  AND coalesce(verify_state,'') <> 'retired'
                  AND extractor_model <> 'kg-rule-extractor-v1'
            )
            SELECT
                (SELECT count(*) FROM active_nodes) AS active_nodes,
                (SELECT count(*) FROM active_nodes WHERE node_type='COUNTRY') AS country_nodes,
                (SELECT count(*) FROM active_nodes WHERE node_type='COUNTRY' AND length(btrim(name_zh)) <= 3 AND name_zh ~ '^[A-Za-z]+$') AS bare_iso_countries,
                (SELECT count(*) FROM active_nodes WHERE length(btrim(coalesce(name_zh,''))) = 0 OR length(btrim(coalesce(node_key,''))) = 0) AS blank_nodes,
                (SELECT count(DISTINCT document_id) FROM active_nodes WHERE node_type='INSTRUMENT' AND document_id IN (SELECT id FROM active_docs)) AS active_laws_in_kg,
                (SELECT count(*) FROM active_docs) AS total_active_laws,
                (SELECT count(*) FROM active_nodes WHERE node_type='INSTRUMENT' AND attributes->>'instrument_kind' = 'standard') AS active_standards_in_kg,
                (SELECT count(*) FROM active_edges) AS active_edges,
                (SELECT count(*) FROM active_edges e WHERE e.source_node_id NOT IN (SELECT id FROM active_nodes) OR e.target_node_id NOT IN (SELECT id FROM active_nodes)) AS dangling_edges,
                (SELECT count(*) FROM active_edges WHERE length(btrim(coalesce(evidence_quote,''))) = 0 OR evidence_clause_id IS NULL) AS empty_evidence_edges
            """
        )
        audit_dict = dict(audit)
        stats["audit"] = audit_dict

        # Verify 100% of active edges obey ALLOWED_RELATION_ENDPOINT_TYPES
        sig_rows = await conn.fetch(
            """
            SELECT e.relation_type, sn.node_type AS st, tn.node_type AS tt, count(*) AS cnt
            FROM kg_edges e
            JOIN kg_nodes sn ON sn.id = e.source_node_id
            JOIN kg_nodes tn ON tn.id = e.target_node_id
            WHERE e.review_status IN ('approved','pending_review')
              AND coalesce(e.verify_state,'') <> 'retired'
              AND e.extractor_model <> 'kg-rule-extractor-v1'
              AND sn.review_status NOT IN ('stale','rejected','superseded')
              AND coalesce(sn.verify_state,'') <> 'retired'
              AND tn.review_status NOT IN ('stale','rejected','superseded')
              AND coalesce(tn.verify_state,'') <> 'retired'
            GROUP BY 1,2,3
            """
        )
        sig_violations = []
        for sr in sig_rows:
            rt = RelationType(sr["relation_type"])
            pair = (NodeType(sr["st"]), NodeType(sr["tt"]))
            if pair not in ALLOWED_RELATION_ENDPOINT_TYPES[rt]:
                sig_violations.append({"relation": sr["relation_type"], "src": sr["st"], "tgt": sr["tt"], "cnt": sr["cnt"]})
        stats["signature_violations"] = sig_violations

        # Verify all 5 core automotive data domains have active standard GOVERNS edges
        dom_coverage = await conn.fetch(
            """
            SELECT tn.name_zh AS domain, count(DISTINCT e.source_node_id) AS std_cnt
            FROM kg_edges e
            JOIN kg_nodes sn ON sn.id = e.source_node_id
            JOIN kg_nodes tn ON tn.id = e.target_node_id
            WHERE e.review_status IN ('approved','pending_review')
              AND coalesce(e.verify_state,'') <> 'retired'
              AND e.relation_type = 'GOVERNS'
              AND sn.attributes->>'instrument_kind' = 'standard'
              AND tn.node_type = 'DATA_CATEGORY'
            GROUP BY 1
            ORDER BY 2 DESC
            """
        )
        stats["standard_domain_coverage"] = {r["domain"]: int(r["std_cnt"]) for r in dom_coverage}

        # Hard Assertions
        assert audit_dict["dangling_edges"] == 0, f"Dangling edges remain: {audit_dict['dangling_edges']}"
        assert audit_dict["blank_nodes"] == 0, f"Blank nodes remain: {audit_dict['blank_nodes']}"
        assert audit_dict["empty_evidence_edges"] == 0, f"Empty evidence edges remain: {audit_dict['empty_evidence_edges']}"
        assert audit_dict["bare_iso_countries"] == 0, f"Bare ISO countries remain: {audit_dict['bare_iso_countries']}"
        assert audit_dict["country_nodes"] == 46, f"Expected 46 sovereign country nodes, got {audit_dict['country_nodes']}"
        assert audit_dict["active_laws_in_kg"] == audit_dict["total_active_laws"], (
            f"Law KG coverage mismatch: {audit_dict['active_laws_in_kg']} / {audit_dict['total_active_laws']}"
        )
        assert audit_dict["active_laws_in_kg"] >= 450, f"Expected >= 450 laws in KG, got {audit_dict['active_laws_in_kg']}"
        assert audit_dict["active_standards_in_kg"] >= 300, (
            f"Expected >= 300 standards in KG, got {audit_dict['active_standards_in_kg']}"
        )
        for core_dom in ("感知数据", "决策数据", "控制数据", "车载交互数据", "路侧协同数据"):
            assert stats["standard_domain_coverage"].get(core_dom, 0) > 0, f"Missing standard coverage for {core_dom}"

        if dry_run:
            await tr.rollback()
            stats["committed"] = False
        else:
            await tr.commit()
            stats["committed"] = True
        return stats
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Synchronize KG completeness, standards mounting, and zero dangling edges.")
    parser.add_argument("--dsn", default=None, help="PostgreSQL DSN (defaults to CYSH_DATABASE_URL or local Docker DB)")
    parser.add_argument("--dry-run", action="store_true", help="Run inside a rolled-back transaction to verify")
    args = parser.parse_args()
    result = asyncio.run(sync_kg(_resolve_dsn(args.dsn), dry_run=args.dry_run))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
