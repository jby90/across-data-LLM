# ruff: noqa: E501
import hashlib
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import AUD_ADMIN, AUD_USER, hash_password_async
from app.iam import service
from app.iam.deps import (
    Principal,
    principal_for,
    require_self_account,
    require_super_admin,
)
from app.iam.models import ADMIN_ROLES, ROLE_ZH, USER_ROLES, Organization, Role, User
from app.iam.schemas import (
    AccountProfileOut,
    AccountProfileUpdate,
    EnterpriseLlmConfigIn,
    EnterpriseLlmTestIn,
    LoginRequest,
    OrgCreate,
    OrgOut,
    OrgUpdate,
    PasswordChangeRequest,
    PortalExchangeRequest,
    PortalRegisterRequest,
    RedactionPreviewIn,
    RedactionTermsIn,
    TokenResponse,
    TrialPromoteIn,
    TrialUserOut,
    UserCreate,
    UserOut,
    UserUpdate,
)

auth_router = APIRouter(prefix="/api/auth", tags=["auth"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])
user_router = APIRouter(prefix="/api/user", tags=["user"])

_LOGIN_FAILED = HTTPException(status.HTTP_401_UNAUTHORIZED, "账号或密码错误")


def _token_out(user: User, token: str) -> TokenResponse:
    role = Role(user.role)
    return TokenResponse(
        access_token=token,
        role=role,
        org_id=user.org_id,
        can_export=role != Role.VIEWER or bool(user.can_export),
    )


async def _login(body: LoginRequest, session: AsyncSession, audience: str) -> TokenResponse:
    try:
        user, token = await service.authenticate(
            session, email=body.email, password=body.password, audience=audience
        )
    except service.AuthError:
        raise _LOGIN_FAILED from None
    return _token_out(user, token)


@auth_router.post("/user/login", response_model=TokenResponse, summary="用户端登录")
async def user_login(
    body: LoginRequest, request: Request, session: AsyncSession = Depends(get_session)
):
    request.state.audit_email = body.email.strip().lower()
    return await _login(body, session, AUD_USER)


@auth_router.post("/admin/login", response_model=TokenResponse, summary="管理端登录")
async def admin_login(
    body: LoginRequest, request: Request, session: AsyncSession = Depends(get_session)
):
    request.state.audit_email = body.email.strip().lower()
    return await _login(body, session, AUD_ADMIN)


@auth_router.post("/user/register", response_model=TokenResponse, status_code=201, summary="普通用户自助注册体验账号")
async def user_register(
    body: PortalRegisterRequest, request: Request, session: AsyncSession = Depends(get_session)
):
    request.state.audit_email = body.email.strip().lower()
    try:
        user, token = await service.register_portal_user(
            session,
            email=body.email,
            display_name=body.display_name,
            org_name=body.org_name,
            password=body.password,
        )
    except service.ConflictError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    except service.RuleError as e:
        raise HTTPException(422, str(e)) from None
    return _token_out(user, token)


@auth_router.post("/portal/exchange", response_model=TokenResponse, summary="门户单点票据换取登录令牌")
async def portal_exchange(
    body: PortalExchangeRequest, request: Request, session: AsyncSession = Depends(get_session)
):
    try:
        user, token = await service.exchange_portal_ticket(session, ticket=body.ticket)
    except service.AuthError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e) or "门户登录凭证无效") from None
    except service.ConflictError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    except service.RuleError as e:
        raise HTTPException(422, str(e)) from None
    request.state.audit_email = user.email
    return _token_out(user, token)


@auth_router.post("/admin/exchange", response_model=TokenResponse, summary="管理端单点票据换取登录令牌")
async def admin_exchange(
    body: PortalExchangeRequest, request: Request, session: AsyncSession = Depends(get_session)
):
    try:
        user, token = await service.exchange_admin_ticket(session, ticket=body.ticket)
    except service.AuthError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e) or "管理端登录凭证无效") from None
    request.state.audit_email = user.email
    return _token_out(user, token)


def _profile_out(user: User, org: Organization | None) -> AccountProfileOut:
    from app.core.config import get_settings
    from app.core.org_llm_crypto import org_llm_status_summary

    role = Role(user.role)
    is_trial = bool(org is not None and service.is_trial_org_name(org.name))
    llm_st = org_llm_status_summary(org) if org is not None else {"enabled": False}
    return AccountProfileOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=role,
        role_zh=ROLE_ZH.get(role, user.role),
        org_id=user.org_id,
        org_name=service.strip_trial_org_suffix(org.name) if org is not None else None,
        signup_source=user.signup_source,
        can_export=role != Role.VIEWER or bool(user.can_export),
        is_trial=is_trial,
        custom_llm_enabled=bool(llm_st.get("enabled")),
        enterprise_doc_vault_enabled=bool(get_settings().enterprise_doc_vault_enabled),
    )


@auth_router.get("/account", response_model=AccountProfileOut, summary="读取当前本人账号信息")
async def get_self_account(ctx=Depends(require_self_account)):
    _, user, org = ctx
    return _profile_out(user, org)


@auth_router.patch("/account", response_model=AccountProfileOut, summary="修改当前本人姓名")
async def update_self_account(
    body: AccountProfileUpdate,
    ctx=Depends(require_self_account),
    session: AsyncSession = Depends(get_session),
):
    _, user, org = ctx
    clean_name = body.display_name.strip()
    if not clean_name:
        raise HTTPException(422, "姓名不能为空")
    user.display_name = clean_name
    await session.commit()
    return _profile_out(user, org)


@auth_router.post("/password", summary="修改当前本人登录密码")
async def change_self_password(
    body: PasswordChangeRequest,
    ctx=Depends(require_self_account),
    session: AsyncSession = Depends(get_session),
):
    _, user, _ = ctx
    try:
        await service.change_own_password(
            session,
            user=user,
            old_password=body.old_password,
            new_password=body.new_password,
        )
    except service.AuthError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e) or "当前密码不正确") from None
    except service.RuleError as e:
        raise HTTPException(422, str(e)) from None
    return {"ok": True}


# ---- 管理端 ----


@admin_router.get("/me", response_model=UserOut, summary="当前管理端账号")
async def admin_me(
    p: Principal = Depends(principal_for(AUD_ADMIN, Role.PLATFORM_ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    return await session.get(User, p.user_id)


@admin_router.post("/orgs", response_model=OrgOut, status_code=201, summary="创建企业")
async def create_org(
    body: OrgCreate,
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await service.create_org(session, body.name)
    except service.RuleError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    except service.ConflictError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None


@admin_router.get("/orgs", response_model=list[OrgOut], summary="企业列表")
async def list_orgs(
    include_inactive: bool = False,
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    # 默认仅列在用签约企业；门户个人体验沙箱空间始终不列入签约企业列表
    stmt = select(Organization).where(~Organization.name.like(f"%{service.TRIAL_ORG_MARKER}%"))
    if not include_inactive:
        stmt = stmt.where(Organization.is_active.is_(True))
    stmt = stmt.order_by(Organization.is_active.desc(), Organization.name)
    return (await session.execute(stmt)).scalars().all()


@admin_router.patch("/orgs/{org_id}", response_model=OrgOut, summary="修改企业名称或启停状态")
async def update_org(
    org_id: uuid.UUID,
    body: OrgUpdate,
    request: Request,
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    from app.audit.service import set_detail

    org = await session.get(Organization, org_id)
    if org is None or service.is_trial_org_name(org.name):
        raise HTTPException(404, "企业不存在")
    before = {"name": org.name, "is_active": org.is_active}
    if body.name is not None:
        clean = service.full_name(body.name)
        if len(clean) < 2:
            raise HTTPException(422, "请填写公司全称")
        if service.is_trial_org_name(clean):
            raise HTTPException(422, "企业名称不可包含系统体验空间保留标识")
        dup = (
            await session.execute(
                select(Organization.id).where(Organization.name == clean, Organization.id != org.id)
            )
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "企业名称已存在")
        org.name = clean
    if body.is_active is not None:
        org.is_active = body.is_active
    after = {"name": org.name, "is_active": org.is_active}
    set_detail(request, summary=f"修改企业“{org.name}”信息或启用状态", before=before, after=after)
    from sqlalchemy.exc import IntegrityError

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "企业名称已存在") from None
    return org


async def _save_redaction_terms(
    session,
    org_id,
    terms,
    actor_id,
    *,
    builtin_redaction_enabled: bool | None = None,
    allow_trial_org: bool = False,
):
    from app.knowledge.models import KnowledgeAuditRecord

    org = await session.get(Organization, org_id)
    if org is None or (not allow_trial_org and service.is_trial_org_name(org.name)):
        raise HTTPException(404, "企业不存在")
    next_builtin = (
        bool(getattr(org, "builtin_redaction_enabled", True))
        if builtin_redaction_enabled is None
        else bool(builtin_redaction_enabled)
    )
    payload = {
        "before": org.llm_redaction_terms or [],
        "after": terms,
        "builtin_before": bool(getattr(org, "builtin_redaction_enabled", True)),
        "builtin_after": next_builtin,
    }
    session.add(
        KnowledgeAuditRecord(
            target_type="organization_redaction",
            target_id=org.id,
            action="redaction_terms_changed",
            actor_id=actor_id,
            payload=payload,
            content_hash=hashlib.sha256(
                json.dumps(payload, ensure_ascii=False).encode()
            ).hexdigest(),
        )
    )
    org.llm_redaction_terms = terms
    org.builtin_redaction_enabled = next_builtin
    await session.commit()
    return org


@admin_router.patch("/orgs/{org_id}/redaction", response_model=OrgOut)
async def set_org_redaction(
    org_id: uuid.UUID,
    body: RedactionTermsIn,
    principal: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    return await _save_redaction_terms(
        session,
        org_id,
        body.terms,
        principal.user_id,
        builtin_redaction_enabled=body.builtin_redaction_enabled,
    )



@admin_router.post("/users", response_model=UserOut, status_code=201, summary="创建账号")
async def create_user(
    body: UserCreate,
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await service.create_user(session, **body.model_dump())
    except service.ConflictError as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from None
    except service.RuleError as e:
        raise HTTPException(422, str(e)) from None


@admin_router.patch("/users/{user_id}", response_model=UserOut, summary="修改账号角色、下载权限、启停或重置密码")
async def update_user(
    user_id: uuid.UUID,
    body: UserUpdate,
    principal: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    user = await session.get(User, user_id)
    if user is None or user.role not in {r.value for r in Role}:
        raise HTTPException(404, "账号不存在")
    target_org = await session.get(Organization, user.org_id) if user.org_id else None
    if target_org is not None and service.is_trial_org_name(target_org.name):
        raise HTTPException(403, "个人体验空间账号受隔离保护，不支持后台变更角色或权限")
    if body.role is not None:
        same_side = ADMIN_ROLES if Role(user.role) in ADMIN_ROLES else USER_ROLES
        if body.role not in same_side:
            raise HTTPException(422, "管理端账号和企业账号不能互换")
        if user.id == principal.user_id and body.role != Role(user.role):
            raise HTTPException(422, "不能改自己的角色")
        user.role = body.role.value
    if body.display_name is not None:
        clean = body.display_name.strip()
        if not clean:
            raise HTTPException(422, "姓名不能为空")
        user.display_name = clean
    if body.is_active is not None:
        if user.id == principal.user_id and not body.is_active:
            raise HTTPException(422, "不能停用当前登录的管理员账号")
        user.is_active = body.is_active
    if body.new_password is not None:
        user.password_hash = await hash_password_async(body.new_password)
    if body.can_export is not None:
        user.can_export = body.can_export
    if user.role != Role.VIEWER.value:
        user.can_export = False
    await session.commit()
    return user


@admin_router.get("/users", response_model=list[UserOut], summary="账号列表")
async def list_users(
    org_id: uuid.UUID | None = None,
    include_inactive_orgs: bool = False,
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    # 只列现行的两类账号；默认不列已停用企业的账号（旧数据行留在库里供审计）
    stmt = select(User).outerjoin(Organization, Organization.id == User.org_id).where(
        User.role.in_([r.value for r in Role]),
        or_(User.org_id.is_(None), ~Organization.name.like(f"%{service.TRIAL_ORG_MARKER}%")),
    )
    if not include_inactive_orgs:
        stmt = stmt.where(or_(User.org_id.is_(None), Organization.is_active.is_(True)))
    stmt = stmt.order_by(User.created_at)
    if org_id is not None:
        stmt = stmt.where(User.org_id == org_id)
    return (await session.execute(stmt)).scalars().all()


@admin_router.get("/trial-users", response_model=list[TrialUserOut], summary="门户独立体验空间账号列表")
async def list_trial_users(
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    rows = (
        await session.execute(
            select(User, Organization)
            .join(Organization, Organization.id == User.org_id)
            .where(Organization.name.like(f"%{service.TRIAL_ORG_MARKER}%"))
            .order_by(User.created_at.desc())
        )
    ).all()
    return [
        TrialUserOut(
            id=u.id,
            email=u.email,
            display_name=u.display_name,
            org_id=u.org_id,
            org_name=service.strip_trial_org_suffix(o.name),
            is_active=u.is_active,
        )
        for u, o in rows
    ]


@admin_router.post("/users/{user_id}/promote", response_model=UserOut, summary="将体验空间账号转入正式签约企业")
async def promote_trial_user(
    user_id: uuid.UUID,
    body: TrialPromoteIn,
    request: Request,
    _: Principal = Depends(require_super_admin),
    session: AsyncSession = Depends(get_session),
):
    from app.audit.service import set_detail

    if body.role not in USER_ROLES:
        raise HTTPException(422, "仅可转入企业用户（编辑者）或普通查看者角色")
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(404, "账号不存在")
    cur_org = await session.get(Organization, user.org_id) if user.org_id else None
    if cur_org is None or not service.is_trial_org_name(cur_org.name):
        raise HTTPException(422, "该账号已归属正式单位，请直接在企业账号列表中调整角色")
    dest_org = await session.get(Organization, body.org_id)
    if dest_org is None or service.is_trial_org_name(dest_org.name) or not dest_org.is_active:
        raise HTTPException(404, "目标签约企业不存在或已停用")
    user.org_id = dest_org.id
    user.role = body.role.value
    user.signup_source = "admin"
    user.can_export = bool(body.can_export) and body.role == Role.VIEWER
    user.is_active = True
    set_detail(
        request,
        summary=f"将体验空间账号“{user.email}”转入签约企业“{dest_org.name}”（{ROLE_ZH.get(body.role, body.role.value)}）",
        after={"org_id": str(dest_org.id), "role": user.role, "can_export": user.can_export},
    )
    await session.commit()
    return user


# ---- 用户端 ----


@user_router.get("/me", response_model=UserOut, summary="当前用户端账号")
async def user_me(
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    return await session.get(User, p.user_id)


async def _require_user_org(p: Principal, session: AsyncSession) -> Organization:
    if p.org_id is None:
        raise HTTPException(403, "当前账号未归属企业单位")
    org = await session.get(Organization, p.org_id)
    if org is None or not org.is_active:
        raise HTTPException(404, "所属企业不存在或已停用")
    return org


def _build_org_settings_out(org: Organization, role: Role) -> dict:
    from app.core.config import get_settings
    from app.core.org_llm_crypto import ORG_LLM_PRESETS, org_llm_status_summary
    from app.core.redaction import (
        AUTOMOTIVE_REDACTION_PRESET_PACKS,
        REDACTION_DEMO_SAMPLE,
        REDACTION_USAGE_GUIDE,
    )

    can_manage = role == Role.MEMBER
    llm_info = org_llm_status_summary(org)
    if not can_manage:
        # 只读查看者不回显具体接口地址与掩码，仅可见本企业当前是否已启用自有模型服务
        llm_info = {
            **llm_info,
            "base_url": "",
            "key_hint": "已由企业管理员配置" if llm_info.get("configured") else "",
        }
    return {
        "org_id": str(org.id),
        "org_name": service.strip_trial_org_suffix(org.name),
        "is_trial": service.is_trial_org_name(org.name),
        "can_manage": can_manage,
        "llm": llm_info,
        "llm_presets": ORG_LLM_PRESETS,
        "redaction": {
            "builtin_enabled": bool(getattr(org, "builtin_redaction_enabled", True)),
            "custom_terms": list(org.llm_redaction_terms or []),
            "preset_packs": AUTOMOTIVE_REDACTION_PRESET_PACKS,
            "usage_guide": REDACTION_USAGE_GUIDE,
            "demo_sample": REDACTION_DEMO_SAMPLE,
        },
        "enterprise_doc_vault_enabled": bool(get_settings().enterprise_doc_vault_enabled),
    }


@user_router.get("/org-settings", summary="读取本企业智能模型与出站脱敏设置")
async def get_user_org_settings(
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    org = await _require_user_org(p, session)
    return _build_org_settings_out(org, p.role)


@user_router.put("/org-settings/llm", summary="保存本企业自定义智能模型连接配置")
async def save_user_org_llm(
    body: EnterpriseLlmConfigIn,
    request: Request,
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from datetime import UTC, datetime

    from app.audit.service import set_detail
    from app.core.config import get_settings
    from app.core.org_llm_crypto import (
        LOCAL_NO_AUTH_KEY,
        ORG_LLM_PRESETS,
        encrypt_api_key,
        is_private_or_loopback_url,
        mask_api_key,
        validate_custom_llm_base_url,
        validate_custom_llm_model,
    )
    from app.knowledge.models import KnowledgeAuditRecord

    if p.role != Role.MEMBER:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    org = await _require_user_org(p, session)

    valid_providers = {item["provider"] for item in ORG_LLM_PRESETS}
    provider = body.provider.strip().lower()
    if provider not in valid_providers:
        provider = "custom"
    try:
        clean_url = validate_custom_llm_base_url(body.base_url)
        clean_model = validate_custom_llm_model(body.model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    allow_local_no_key = bool(get_settings().allow_private_llm_endpoints) and is_private_or_loopback_url(clean_url)
    raw_key = (body.api_key or "").strip()
    if raw_key:
        try:
            enc_key = encrypt_api_key(raw_key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        key_hint = mask_api_key(raw_key)
    elif org.custom_llm_api_key_enc:
        enc_key = org.custom_llm_api_key_enc
        key_hint = org.custom_llm_key_hint or "已配置密钥"
    elif allow_local_no_key:
        enc_key = encrypt_api_key(LOCAL_NO_AUTH_KEY)
        key_hint = mask_api_key(LOCAL_NO_AUTH_KEY)
    else:
        raise HTTPException(422, "首次配置请填写有效的模型服务访问密钥")

    audit_payload = {
        "enabled": bool(body.enabled),
        "provider": provider,
        "base_url": clean_url,
        "model": clean_model,
        "key_updated": bool(raw_key),
    }
    session.add(
        KnowledgeAuditRecord(
            target_type="organization_llm_config",
            target_id=org.id,
            action="org_custom_llm_saved",
            actor_id=p.user_id,
            payload=audit_payload,
            content_hash=hashlib.sha256(
                json.dumps(audit_payload, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest(),
        )
    )
    org.custom_llm_enabled = bool(body.enabled)
    org.custom_llm_provider = provider
    org.custom_llm_base_url = clean_url
    org.custom_llm_model = clean_model
    org.custom_llm_api_key_enc = enc_key
    org.custom_llm_key_hint = key_hint
    org.custom_llm_updated_at = datetime.now(UTC)
    set_detail(
        request,
        summary=f"更新企业“{service.strip_trial_org_suffix(org.name)}”智能模型连接配置（模型：{clean_model}，启用：{'是' if body.enabled else '否'}）",
    )
    await session.commit()
    return _build_org_settings_out(org, p.role)


@user_router.delete("/org-settings/llm", summary="清除本企业自定义智能模型配置")
async def clear_user_org_llm(
    request: Request,
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from datetime import UTC, datetime

    from app.audit.service import set_detail
    from app.knowledge.models import KnowledgeAuditRecord

    if p.role != Role.MEMBER:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    org = await _require_user_org(p, session)
    audit_payload = {"action": "cleared"}
    session.add(
        KnowledgeAuditRecord(
            target_type="organization_llm_config",
            target_id=org.id,
            action="org_custom_llm_cleared",
            actor_id=p.user_id,
            payload=audit_payload,
            content_hash=hashlib.sha256(b'{"action":"cleared"}').hexdigest(),
        )
    )
    org.custom_llm_enabled = False
    org.custom_llm_provider = "deepseek"
    org.custom_llm_base_url = None
    org.custom_llm_model = None
    org.custom_llm_api_key_enc = None
    org.custom_llm_key_hint = None
    org.custom_llm_updated_at = datetime.now(UTC)
    set_detail(request, summary=f"清除企业“{service.strip_trial_org_suffix(org.name)}”自定义智能模型配置")
    await session.commit()
    return _build_org_settings_out(org, p.role)


@user_router.post("/org-settings/llm/test", summary="一键测试本企业智能模型连接")
async def test_user_org_llm(
    body: EnterpriseLlmTestIn,
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    import httpx
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.analysis.llm import LlmUnavailableError, post_model
    from app.core.config import get_settings
    from app.core.org_llm_crypto import (
        LOCAL_NO_AUTH_KEY,
        decrypt_api_key,
        is_private_or_loopback_url,
        validate_custom_llm_base_url,
        validate_custom_llm_model,
    )
    from app.core.redaction import llm_scope, org_redaction_aliases

    if p.role != Role.MEMBER:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    org = await _require_user_org(p, session)
    try:
        clean_url = validate_custom_llm_base_url(body.base_url)
        clean_model = validate_custom_llm_model(body.model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    raw_key = (body.api_key or "").strip()
    if not raw_key:
        raw_key = decrypt_api_key(org.custom_llm_api_key_enc) or ""
    if not raw_key and bool(get_settings().allow_private_llm_endpoints) and is_private_or_loopback_url(clean_url):
        raw_key = LOCAL_NO_AUTH_KEY
    if not raw_key:
        raise HTTPException(422, "请先输入访问密钥后再测试连接")

    probe_payload = {
        "model": clean_model,
        "messages": [
            {"role": "system", "content": "请仅回复“正常”两个字。"},
            {"role": "user", "content": "连通性检测"},
        ],
        "max_tokens": 16,
        "temperature": 0.0,
    }
    try:
        with llm_scope(
            org_id=org.id,
            aliases=org_redaction_aliases(org),
            session_factory=async_sessionmaker(session.bind, expire_on_commit=False),
            has_org_context=True,
            custom_llm_base_url=clean_url,
            custom_llm_model=clean_model,
            custom_llm_api_key=raw_key,
        ):
            resp = await post_model(probe_payload, timeout=25.0, purpose="org_llm_connectivity_test")
        if resp.status_code in (401, 403):
            raise HTTPException(400, "访问密钥无效或无访问权限，请核对密钥后重试")
        if resp.status_code == 404:
            raise HTTPException(400, "接口地址或模型名称不存在，请检查服务路径与模型标识")
        if resp.status_code == 429:
            raise HTTPException(400, "模型账户额度不足或请求受限，请检查账户余额与并发配额")
        if not resp.is_success:
            raise HTTPException(400, f"远端模型服务未正常响应（状态码 {resp.status_code}），请核对配置")
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(400, "连接模型服务超时，请检查接口地址与网络连通性") from None
    except (httpx.HTTPError, LlmUnavailableError, ValueError):
        raise HTTPException(400, "无法连接至所填写的模型服务地址，请检查域名、协议与模型配置") from None

    return {
        "ok": True,
        "message": f"连接测试成功，模型「{clean_model}」响应正常，可保存启用",
        "model": clean_model,
    }


@user_router.put("/org-settings/redaction", summary="保存本企业数据出站脱敏词库")
async def save_user_org_redaction(
    body: RedactionTermsIn,
    request: Request,
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from app.audit.service import set_detail

    if p.role != Role.MEMBER:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    org = await _require_user_org(p, session)
    updated_org = await _save_redaction_terms(
        session,
        org.id,
        body.terms,
        p.user_id,
        builtin_redaction_enabled=body.builtin_redaction_enabled,
        allow_trial_org=True,
    )
    set_detail(
        request,
        summary=f"更新企业“{service.strip_trial_org_suffix(updated_org.name)}”出站脱敏保护词库（自定义词 {len(body.terms)} 条）",
    )
    return _build_org_settings_out(updated_org, p.role)


@user_router.post("/org-settings/redaction/preview", summary="本地试算数据出站脱敏效果（不发送外部请求）")
async def preview_user_org_redaction(
    body: RedactionPreviewIn,
    p: Principal = Depends(principal_for(AUD_USER, Role.MEMBER)),
    session: AsyncSession = Depends(get_session),
) -> dict:
    from types import SimpleNamespace

    from app.core.redaction import (
        normalize_redaction_term,
        org_redaction_aliases,
        preview_redaction,
    )

    if p.role != Role.MEMBER:
        raise HTTPException(403, "查看账号只能查看，不能新建或修改")
    org = await _require_user_org(p, session)
    if "\x00" in body.text:
        raise HTTPException(422, "试测文本包含无效控制字符")
    if body.terms is not None:
        eff_terms = []
        for raw_t in body.terms:
            if "\x00" in raw_t:
                raise HTTPException(422, "试测词条包含无效控制字符")
            nt = normalize_redaction_term(raw_t)
            if nt and len(nt.replace("*", "")) >= 2:
                eff_terms.append(nt)
    else:
        eff_terms = list(org.llm_redaction_terms or [])
    eff_builtin = (
        bool(getattr(org, "builtin_redaction_enabled", True))
        if body.builtin_redaction_enabled is None
        else bool(body.builtin_redaction_enabled)
    )
    probe_org = SimpleNamespace(
        name=org.name,
        builtin_redaction_enabled=eff_builtin,
        llm_redaction_terms=eff_terms,
    )
    return preview_redaction(body.text, org_redaction_aliases(probe_org))
