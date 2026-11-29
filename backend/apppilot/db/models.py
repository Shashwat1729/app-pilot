"""SQLAlchemy 2.0 models (SQLite for local, Postgres-compatible). Large artifacts live on disk."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from apppilot.core.util import new_id, utcnow


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON, datetime: DateTime(timezone=True)}


def pk(prefix: str) -> Mapped[str]:
    return mapped_column(String(40), primary_key=True, default=lambda: new_id(prefix))


class Stamped:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Workspace(Base, Stamped):
    __tablename__ = "workspaces"
    id: Mapped[str] = pk("ws_")
    name: Mapped[str] = mapped_column(String(120))


class User(Base, Stamped):
    __tablename__ = "users"
    id: Mapped[str] = pk("usr_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20), default="member")  # admin | member


class ApiToken(Base, Stamped):
    __tablename__ = "api_tokens"
    id: Mapped[str] = pk("tok_")
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    label: Mapped[str] = mapped_column(String(80), default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Application(Base, Stamped):
    """An application AppPilot may operate: base URL, domain allowlist, permissions, risk policy."""
    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    id: Mapped[str] = pk("app_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    base_url: Mapped[str] = mapped_column(String(500))
    allowed_domains: Mapped[list[Any]] = mapped_column(JSON, default=list)
    granted_permissions: Mapped[list[Any]] = mapped_column(JSON, default=list)  # browser_read/write/submit
    profile: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # notes, oracle url, sample hooks
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    session_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)  # encrypted storage-state id


class Skill(Base, Stamped):
    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("workspace_id", "slug"),)
    id: Mapped[str] = pk("sk_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    active_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    versions: Mapped[list[SkillVersion]] = relationship(back_populates="skill", cascade="all, delete-orphan", order_by="SkillVersion.created_at")


class SkillVersion(Base, Stamped):
    __tablename__ = "skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "version"),)
    id: Mapped[str] = pk("sv_")
    skill_id: Mapped[str] = mapped_column(ForeignKey("skills.id", ondelete="CASCADE"), index=True)
    version: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", index=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    spec_hash: Mapped[str] = mapped_column(String(64))
    change_description: Mapped[str] = mapped_column(Text, default="")
    parent_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_by: Mapped[str] = mapped_column(String(40), default="")
    approved_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    validation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # last validation + test report
    runs: Mapped[int] = mapped_column(Integer, default=0)
    successes: Mapped[int] = mapped_column(Integer, default=0)  # provider-completed
    verified_successes: Mapped[int] = mapped_column(Integer, default=0)
    total_duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    imported_from: Mapped[str | None] = mapped_column(String(200), nullable=True)
    skill: Mapped[Skill] = relationship(back_populates="versions")


class SkillTest(Base, Stamped):
    __tablename__ = "skill_tests"
    id: Mapped[str] = pk("st_")
    version_id: Mapped[str] = mapped_column(ForeignKey("skill_versions.id", ondelete="CASCADE"), index=True)
    scenario_id: Mapped[str] = mapped_column(String(60))
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    expected: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    origin: Mapped[str] = mapped_column(String(20), default="generated")
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Demonstration(Base, Stamped):
    __tablename__ = "demonstrations"
    id: Mapped[str] = pk("demo_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    application_slug: Mapped[str | None] = mapped_column(String(60), nullable=True)
    mode: Mapped[str] = mapped_column(String(20))  # browser | guided | execution
    intent: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="RECORDING")  # RECORDING|STOPPED|EXTRACTED|DISCARDED
    trace_ref: Mapped[str | None] = mapped_column(String(300), nullable=True)  # artifact path
    trace_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    skill_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    extraction_report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Task(Base, Stamped):
    """A user request and its lifecycle (state machine persisted; every transition is an event)."""
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_ws_state", "workspace_id", "state"), Index("uq_tasks_ws_idem", "workspace_id", "idempotency_key", unique=True))
    id: Mapped[str] = pk("task_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(40))
    request: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(30), default="CREATED")
    application_slug: Mapped[str | None] = mapped_column(String(60), nullable=True)
    skill_version_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    missing_inputs: Mapped[list[Any]] = mapped_column(JSON, default=list)
    outputs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_class: Mapped[str | None] = mapped_column(String(40), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)  # unique per workspace via uq_tasks_ws_idem
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    budget: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Execution(Base, Stamped):
    """One provider run attempt for a task."""
    __tablename__ = "executions"
    id: Mapped[str] = pk("ex_")
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    provider: Mapped[str] = mapped_column(String(40))
    provider_task_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="RUNNING")
    steps: Mapped[list[Any]] = mapped_column(JSON, default=list)
    trace_ref: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_started_step: Mapped[str | None] = mapped_column(String(60), nullable=True)
    irreversible_in_flight: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)


class ExecutionEvent(Base):
    __tablename__ = "execution_events"
    __table_args__ = (Index("ix_events_task_seq", "task_id", "seq", unique=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    type: Mapped[str] = mapped_column(String(40))  # transition | step | approval | verification | note
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class VerificationResult(Base, Stamped):
    __tablename__ = "verification_results"
    id: Mapped[str] = pk("vr_")
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(20))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    report: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Approval(Base, Stamped):
    __tablename__ = "approvals"
    id: Mapped[str] = pk("apr_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # task_plan | skill_promotion | skill_import | skill_revision
    subject_id: Mapped[str] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(15), default="PENDING", index=True)  # PENDING|APPROVED|REJECTED|EXPIRED|SUPERSEDED (by a retry)
    summary: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    decided_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str] = mapped_column(Text, default="")


class Memory(Base, Stamped):
    __tablename__ = "memories"
    id: Mapped[str] = pk("mem_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    layer: Mapped[str] = mapped_column(String(20), index=True)  # user|application|skill|history|community
    scope_key: Mapped[str] = mapped_column(String(80), default="", index=True)  # app slug, skill id, ...
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class FailureRecord(Base, Stamped):
    __tablename__ = "failure_records"
    id: Mapped[str] = pk("fail_")
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    task_id: Mapped[str] = mapped_column(String(40), index=True)
    skill_slug: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    skill_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    failed_step: Mapped[str | None] = mapped_column(String(60), nullable=True)
    classification: Mapped[str] = mapped_column(String(40), index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    previous_observation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    recovery_attempts: Mapped[int] = mapped_column(Integer, default=0)
    final_outcome: Mapped[str] = mapped_column(String(30), default="")
    user_correction: Mapped[str | None] = mapped_column(Text, nullable=True)
    correction_worked: Mapped[bool | None] = mapped_column(Boolean, nullable=True)


class ProviderConfig(Base, Stamped):
    __tablename__ = "provider_configs"
    __table_args__ = (UniqueConstraint("workspace_id", "name", "kind"),)
    id: Mapped[str] = pk("prv_")
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(20))  # execution | inference | retrieval
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # non-secret
    secret_ref: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet-encrypted blob


class UsageRecord(Base, Stamped):
    __tablename__ = "usage_records"
    id: Mapped[str] = pk("use_")
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    task_id: Mapped[str | None] = mapped_column(String(40), index=True, nullable=True)
    provider: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(20))
    units: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # null = provider reported none


class Artifact(Base, Stamped):
    __tablename__ = "artifacts"
    id: Mapped[str] = pk("art_")
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    owner_kind: Mapped[str] = mapped_column(String(20))  # task | demonstration | skill
    owner_id: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # screenshot | trace | package
    path: Mapped[str] = mapped_column(String(400))
    sha256: Mapped[str] = mapped_column(String(64), default="")
    size: Mapped[int] = mapped_column(Integer, default=0)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    workspace_id: Mapped[str] = mapped_column(String(40), index=True)
    actor: Mapped[str] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(60), index=True)
    subject: Mapped[str] = mapped_column(String(80), default="")
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    hash: Mapped[str] = mapped_column(String(64), default="")  # hash chain → tamper evidence
    __table_args__ = (UniqueConstraint("workspace_id", "prev_hash", name="uq_audit_chain"),)  # a chain cannot fork under concurrent writers
