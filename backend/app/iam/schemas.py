import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.iam.models import Role


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: Role
    org_id: uuid.UUID | None
    can_export: bool = True


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID | None
    email: str
    display_name: str
    role: Role
    is_active: bool
    signup_source: str = "admin"
    can_export: bool = False
    enterprise_doc_vault_enabled: bool = True

    @model_validator(mode="after")
    def _effective_export_flag(self) -> "UserOut":
        from app.core.config import get_settings

        if self.role != Role.VIEWER:
            self.can_export = True
        self.enterprise_doc_vault_enabled = bool(get_settings().enterprise_doc_vault_enabled)
        return self


class OrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class OrgUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    is_active: bool | None = None


class OrgOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    is_active: bool
    is_demo: bool = False
    llm_redaction_terms: list[str] = Field(default_factory=list)
    builtin_redaction_enabled: bool = True
    custom_llm_enabled: bool = False
    custom_llm_configured: bool = False
    custom_llm_provider: str = "deepseek"
    custom_llm_model: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _derive_org_llm_flags(cls, data):
        if hasattr(data, "id") and not isinstance(data, dict):
            has_cfg = bool(
                getattr(data, "custom_llm_base_url", None)
                and getattr(data, "custom_llm_model", None)
                and getattr(data, "custom_llm_api_key_enc", None)
            )
            return {
                "id": data.id,
                "name": data.name,
                "is_active": data.is_active,
                "is_demo": bool(getattr(data, "is_demo", False)),
                "llm_redaction_terms": list(getattr(data, "llm_redaction_terms", None) or []),
                "builtin_redaction_enabled": bool(getattr(data, "builtin_redaction_enabled", True)),
                "custom_llm_enabled": bool(getattr(data, "custom_llm_enabled", False) and has_cfg),
                "custom_llm_configured": has_cfg,
                "custom_llm_provider": getattr(data, "custom_llm_provider", None) or "deepseek",
                "custom_llm_model": getattr(data, "custom_llm_model", None),
            }
        return data


class RedactionTermsIn(BaseModel):
    terms: list[str] = Field(max_length=100)
    builtin_redaction_enabled: bool | None = None

    @field_validator("terms")
    @classmethod
    def validate_terms(cls, terms):
        from app.core.redaction import normalize_redaction_term

        cleaned: list[str] = []
        for raw in terms:
            v = normalize_redaction_term(raw)
            if not 2 <= len(v) <= 200 or "\x00" in v or "\n" in v or "\r" in v:
                raise ValueError("每个词应为 2–200 字符")
            if "*" in v and len(v.replace("*", "").strip()) < 2:
                raise ValueError("通配脱敏规则至少须包含 2 个有效前缀或关键词字符（例如 QH-*）")
            cleaned.append(v)
        return list(dict.fromkeys(cleaned))


class RedactionPreviewIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    terms: list[str] | None = Field(default=None, max_length=100)
    builtin_redaction_enabled: bool | None = None


class EnterpriseLlmConfigIn(BaseModel):
    enabled: bool = True
    provider: str = Field(default="deepseek", min_length=2, max_length=32)
    base_url: str = Field(min_length=8, max_length=480)
    model: str = Field(min_length=1, max_length=120)
    api_key: str | None = Field(default=None, max_length=512)


class EnterpriseLlmTestIn(BaseModel):
    provider: str = Field(default="deepseek", min_length=2, max_length=32)
    base_url: str = Field(min_length=8, max_length=480)
    model: str = Field(min_length=1, max_length=120)
    api_key: str | None = Field(default=None, max_length=512)


class UserCreate(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=12, max_length=256)
    role: Role
    org_id: uuid.UUID | None = None
    # 开通企业用户时可直接填公司全称：库里没有这家企业就新建（门户注册走同一个开通函数）
    org_name: str | None = Field(default=None, max_length=200)
    # 普通查看者能否下载（其他角色忽略）
    can_export: bool = False


class UserUpdate(BaseModel):
    """改账号的角色（同一端内换：超级/运维管理员，企业用户/普通查看者）、查看者下载权限、姓名、启停与重置密码。"""

    role: Role | None = None
    can_export: bool | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None
    new_password: str | None = Field(default=None, min_length=12, max_length=256)


class PortalRegisterRequest(BaseModel):
    email: EmailStr
    display_name: str = Field(min_length=1, max_length=100)
    org_name: str = Field(min_length=2, max_length=200)
    password: str = Field(min_length=12, max_length=256)


class PortalExchangeRequest(BaseModel):
    ticket: str = Field(min_length=10, max_length=2048)


class AccountProfileOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    role: Role
    role_zh: str
    org_id: uuid.UUID | None = None
    org_name: str | None = None
    signup_source: str = "admin"
    can_export: bool = False
    is_trial: bool = False
    custom_llm_enabled: bool = False
    enterprise_doc_vault_enabled: bool = True


class TrialUserOut(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    org_id: uuid.UUID | None = None
    org_name: str = ""
    is_active: bool = True


class TrialPromoteIn(BaseModel):
    org_id: uuid.UUID
    role: Role = Role.MEMBER
    can_export: bool = False


class AccountProfileUpdate(BaseModel):
    display_name: str = Field(min_length=1, max_length=100)


class PasswordChangeRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)
