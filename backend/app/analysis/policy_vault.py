# ruff: noqa: E501
"""Enterprise Compliance Policy Vault (`企业合规制度资料库`).

Allows an enterprise (under strict tenant RLS isolation and controlled by
``CYSH_ENTERPRISE_DOC_VAULT_ENABLED``) to archive its internal data security and cross-border
management policies once, manage them (list / upload / rename / delete), and import any archived
policy into a consultation conversation in one click without re-uploading.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy import (
    text as sql_text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.analysis import attachment_jobs as jobs
from app.analysis import attachments as att
from app.core.config import get_settings
from app.core.db import Base, get_session
from app.core.rls import TenantOwnedMixin
from app.iam.deps import Principal, require_user_side
from app.iam.models import Role

MAX_VAULT_DOCS_PER_ORG = 50


class EnterprisePolicyDoc(TenantOwnedMixin, Base):
    __tablename__ = "enterprise_policy_docs"
    __table_args__ = (
        UniqueConstraint("org_id", "sha256", name="uq_enterprise_policy_docs_org_sha"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(64), default="数据安全管理制度", server_default="数据安全管理制度")
    mime: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    pages: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    text: Mapped[str] = mapped_column(Text)
    readable: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sql_text("true"))
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PolicyDocUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, min_length=1, max_length=64)


router = APIRouter(tags=["enterprise-policy-vault"])
UserDep = Annotated[Principal, Depends(require_user_side)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _ensure_vault_enabled() -> None:
    if not get_settings().enterprise_doc_vault_enabled:
        raise HTTPException(404, "当前部署环境未开启企业制度资料库功能")


def _doc_out(row: EnterprisePolicyDoc) -> dict:
    return {
        "id": str(row.id),
        "filename": row.filename,
        "title": row.title,
        "category": row.category,
        "size_bytes": row.size_bytes,
        "pages": row.pages,
        "chars": len(row.text or ""),
        "readable": row.readable,
        "note": row.note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/api/user/policy-docs", summary="读取本企业归档合规制度列表")
async def list_policy_docs(user: UserDep, session: SessionDep) -> list[dict]:
    _ensure_vault_enabled()
    if user.org_id is None:
        return []
    rows = (
        await session.scalars(
            select(EnterprisePolicyDoc)
            .where(EnterprisePolicyDoc.org_id == user.org_id)
            .order_by(EnterprisePolicyDoc.created_at.desc())
        )
    ).all()
    return [_doc_out(r) for r in rows]


@router.post("/api/user/policy-docs", status_code=201, summary="上传归档本企业合规制度文档")
async def upload_policy_doc(
    request: Request,
    user: UserDep,
    session: SessionDep,
    filename: str = Query(min_length=1, max_length=255),
    category: str = Query(default="数据安全管理制度", max_length=64),
) -> dict:
    _ensure_vault_enabled()
    if user.role != Role.MEMBER or user.org_id is None:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    clean_filename = filename.strip().replace("\\", "/").rsplit("/", 1)[-1][:255]
    if not clean_filename or "\x00" in clean_filename:
        raise HTTPException(422, "请提供有效的文件名")
    try:
        kind = att.kind_of(clean_filename)
    except att.UploadError as exc:
        raise HTTPException(422, str(exc)) from exc

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > att.MAX_BYTES:
        raise HTTPException(413, f"文件超过 {att.MAX_BYTES // 1024 // 1024} MB，请压缩或拆分后再传")
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > att.MAX_BYTES:
            raise HTTPException(413, f"文件超过 {att.MAX_BYTES // 1024 // 1024} MB，请压缩或拆分后再传")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(422, "文件内容为空")

    sha = att.digest(data)
    existing = await session.scalar(
        select(EnterprisePolicyDoc).where(
            EnterprisePolicyDoc.org_id == user.org_id,
            EnterprisePolicyDoc.sha256 == sha,
        )
    )
    if existing is not None:
        return _doc_out(existing)

    cur_count = await session.scalar(
        select(func.count(EnterprisePolicyDoc.id)).where(EnterprisePolicyDoc.org_id == user.org_id)
    )
    if (cur_count or 0) >= MAX_VAULT_DOCS_PER_ORG:
        raise HTTPException(409, f"本企业制度资料库最多存放 {MAX_VAULT_DOCS_PER_ORG} 份文档，请先清理旧文件")

    try:
        extracted_text, pages, readable, note = att.extract(clean_filename, data)
    except att.UploadError as exc:
        raise HTTPException(422, str(exc)) from exc

    stem = Path(clean_filename).stem.strip()[:200] or clean_filename[:200]
    clean_cat = (category or "").strip()[:64] or "数据安全管理制度"
    row = EnterprisePolicyDoc(
        org_id=user.org_id,
        filename=clean_filename,
        title=stem,
        category=clean_cat,
        mime=att.ALLOWED[kind],
        size_bytes=len(data),
        sha256=sha,
        pages=pages,
        text=extracted_text,
        readable=readable,
        note=note,
        created_by=user.user_id,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await session.scalar(
            select(EnterprisePolicyDoc).where(
                EnterprisePolicyDoc.org_id == user.org_id,
                EnterprisePolicyDoc.sha256 == sha,
            )
        )
        if existing is not None:
            return _doc_out(existing)
        raise HTTPException(409, "该制度文件已存在于资料库中") from None
    await session.refresh(row)
    return _doc_out(row)


@router.patch("/api/user/policy-docs/{doc_id}", summary="修改企业制度文档名称或分类")
async def update_policy_doc(
    doc_id: uuid.UUID,
    body: PolicyDocUpdateIn,
    user: UserDep,
    session: SessionDep,
) -> dict:
    _ensure_vault_enabled()
    if user.role != Role.MEMBER or user.org_id is None:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    row = await session.get(EnterprisePolicyDoc, doc_id)
    if row is None or row.org_id != user.org_id:
        raise HTTPException(404, "该制度文档不存在")
    if body.title is not None:
        t = body.title.strip()
        if not t or "\x00" in t:
            raise HTTPException(422, "文档名称不能为空")
        row.title = t[:200]
    if body.category is not None:
        c = body.category.strip()
        if not c or "\x00" in c:
            raise HTTPException(422, "文档分类不能为空")
        row.category = c[:64]
    await session.commit()
    return _doc_out(row)


@router.delete("/api/user/policy-docs/{doc_id}", summary="从企业制度资料库移除文档")
async def delete_policy_doc(
    doc_id: uuid.UUID,
    user: UserDep,
    session: SessionDep,
) -> dict:
    _ensure_vault_enabled()
    if user.role != Role.MEMBER or user.org_id is None:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    row = await session.get(EnterprisePolicyDoc, doc_id)
    if row is None or row.org_id != user.org_id:
        raise HTTPException(404, "该制度文档不存在")
    await session.delete(row)
    await session.commit()
    return {"ok": True}


@router.post("/api/analysis/tasks/{task_id}/attachments/from-vault/{doc_id}", status_code=201, summary="从企业制度资料库选用文档加入当前对话")
async def attach_from_policy_vault(
    task_id: uuid.UUID,
    doc_id: uuid.UUID,
    user: UserDep,
    session: SessionDep,
) -> dict:
    from app.analysis.attachments_router import _task, _view, _writable

    _ensure_vault_enabled()
    if user.role != Role.MEMBER or user.org_id is None:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    task = _writable(await _task(session, task_id, user, for_update=True))
    doc = await session.get(EnterprisePolicyDoc, doc_id)
    if doc is None or doc.org_id != user.org_id:
        raise HTTPException(404, "该制度文档不存在")

    existing = await session.scalar(
        select(att.TaskAttachment).where(
            att.TaskAttachment.task_id == task.id,
            att.TaskAttachment.sha256 == doc.sha256,
        )
    )
    if existing is not None:
        return _view(existing, await jobs.latest_review(session, existing.id))

    count = await session.scalar(select(func.count(att.TaskAttachment.id)).where(att.TaskAttachment.task_id == task.id))
    if (count or 0) >= att.MAX_FILES:
        raise HTTPException(409, f"一次对话最多放 {att.MAX_FILES} 份文件，请先删除不需要的")

    row = att.TaskAttachment(
        org_id=task.org_id,
        task_id=task.id,
        filename=doc.filename,
        mime=doc.mime,
        size_bytes=doc.size_bytes,
        sha256=doc.sha256,
        pages=doc.pages,
        text=doc.text,
        readable=doc.readable,
        note=doc.note,
        created_by=user.user_id,
    )
    session.add(row)
    await session.flush()
    await session.commit()
    await session.refresh(row)
    return _view(row)
