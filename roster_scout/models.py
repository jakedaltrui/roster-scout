"""Canonical organization-owned snapshot schema."""

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    FetchedValue,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .enums import (
    COLLECTION_CONTRACT_VERSIONS,
    ARTIFACT_STATUSES,
    ARTIFACT_TYPES,
    BUILD_PROFILES,
    IDENTITY_STATUSES,
    JOB_STATUSES,
    METRIC_STATUSES,
    SECTION_STATUSES,
    SNAPSHOT_STATUSES,
)


AUTHORITATIVE_SOURCE_PLAYER_TRIGGER_NAMES = (
    "trg_source_records_authoritative_source_player",
    "trg_players_authoritative_source_player",
    "trg_player_team_seasons_authoritative_source_player",
)

SCOPE_STATUSES = ("complete", "partial", "unavailable", "failed")


def _allowed(column, values):
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Base(DeclarativeBase):
    pass


class UUIDPrimaryKey:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class Timestamped:
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Organization(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "organizations"
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class OrganizationDomain(UUIDPrimaryKey, Timestamped, Base):
    """Verified institutional domain routed to one local organization."""

    __tablename__ = "organization_domains"
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", name="fk_organization_domains_organization"),
        nullable=False,
    )
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    root_domain: Mapped[str] = mapped_column(String(253), nullable=False)
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    __table_args__ = (
        UniqueConstraint("domain", name="uq_organization_domains_domain"),
        CheckConstraint(
            "domain = lower(domain) AND root_domain = lower(root_domain)",
            name="ck_organization_domains_canonical",
        ),
        Index("ix_organization_domains_root", "root_domain"),
    )


class OrganizationMembership(UUIDPrimaryKey, Timestamped, Base):
    """Canonical local authorization relationship for one account and tenant."""

    __tablename__ = "organization_memberships"
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", name="fk_memberships_organization"),
        nullable=False,
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.id", name="fk_memberships_account"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="member", server_default="member"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    deactivated_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    membership_source: Mapped[str] = mapped_column(
        String(24), nullable=False, default="invitation", server_default="invitation"
    )
    source_domain: Mapped[str | None] = mapped_column(String(253))
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "account_id",
            name="uq_memberships_organization_account",
        ),
        UniqueConstraint(
            "account_id",
            "organization_id",
            name="uq_memberships_account_organization",
        ),
        UniqueConstraint(
            "id",
            "organization_id",
            name="uq_memberships_id_organization",
        ),
        CheckConstraint(
            _allowed("role", ("admin", "member")),
            name="ck_memberships_role",
        ),
        CheckConstraint(
            _allowed("status", ("active", "inactive")),
            name="ck_memberships_status",
        ),
        CheckConstraint(
            "(status = 'active' AND deactivated_at IS NULL) OR "
            "(status = 'inactive' AND deactivated_at IS NOT NULL)",
            name="ck_memberships_deactivated_at",
        ),
        CheckConstraint(
            "(membership_source = 'invitation' AND source_domain IS NULL) OR "
            "(membership_source = 'verified_domain' AND source_domain IS NOT NULL)",
            name="ck_memberships_source",
        ),
        Index("ix_memberships_account_status", "account_id", "status"),
        Index("ix_memberships_source_domain", "source_domain"),
        Index(
            "ix_memberships_organization_status_role",
            "organization_id",
            "status",
            "role",
        ),
    )


class OrganizationIdentityConnection(UUIDPrimaryKey, Timestamped, Base):
    """Provider organization mirror used only for delivery and SSO routing."""

    __tablename__ = "organization_identity_connections"
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", name="fk_org_identity_connections_organization"),
        nullable=False,
    )
    provider_organization_id: Mapped[str] = mapped_column(
        String(255), nullable=False
    )
    mirrored_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    __table_args__ = (
        UniqueConstraint(
            "organization_id", name="uq_org_identity_connections_organization"
        ),
        UniqueConstraint(
            "provider_organization_id",
            name="uq_org_identity_connections_provider_organization",
        ),
        UniqueConstraint(
            "id", "organization_id", name="uq_org_identity_connections_id_org"
        ),
    )


class Account(UUIDPrimaryKey, Timestamped, Base):
    """Canonical local customer identity, independent of any provider."""

    __tablename__ = "accounts"
    normalized_email: Mapped[str] = mapped_column(String(320), nullable=False)
    email_verified_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    disabled_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("normalized_email", name="uq_accounts_normalized_email"),
        CheckConstraint(
            _allowed("status", ("active", "disabled")),
            name="ck_accounts_status",
        ),
        CheckConstraint(
            "(status = 'active' AND disabled_at IS NULL) OR "
            "(status = 'disabled' AND disabled_at IS NOT NULL)",
            name="ck_accounts_disabled_at",
        ),
    )


class ExternalIdentity(UUIDPrimaryKey, Timestamped, Base):
    """Verified provider subject mapped to exactly one canonical account."""

    __tablename__ = "external_identities"
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.id", name="fk_external_identities_account"),
        nullable=False,
    )
    issuer: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    provider_user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    last_verified_email: Mapped[str] = mapped_column(String(320), nullable=False)
    verified_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "issuer",
            "subject",
            name="uq_external_identities_issuer_subject",
        ),
        UniqueConstraint(
            "provider_user_id",
            name="uq_external_identities_provider_user",
        ),
        Index("ix_external_identities_account_id", "account_id"),
    )


class OrganizationInvitation(UUIDPrimaryKey, Timestamped, Base):
    """Locally authoritative exact-address organization invitation."""

    __tablename__ = "organization_invitations"
    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", name="fk_organization_invitations_organization"),
        nullable=False,
    )
    normalized_email: Mapped[str] = mapped_column(String(320), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    invited_by_account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    accepted_account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    provider_invitation_id: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_expires_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    delivery_claim_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    delivery_claimed_until: Mapped[object | None] = mapped_column(
        DateTime(timezone=True)
    )
    delivery_started_at: Mapped[object | None] = mapped_column(
        DateTime(timezone=True)
    )
    accepted_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        ForeignKeyConstraint(
            ["invited_by_account_id", "organization_id"],
            [
                "organization_memberships.account_id",
                "organization_memberships.organization_id",
            ],
            name="fk_organization_invitations_inviter_membership",
        ),
        ForeignKeyConstraint(
            ["accepted_account_id", "organization_id"],
            [
                "organization_memberships.account_id",
                "organization_memberships.organization_id",
            ],
            name="fk_organization_invitations_accepted_membership",
        ),
        UniqueConstraint(
            "id", "organization_id", name="uq_organization_invitations_id_org"
        ),
        CheckConstraint(
            _allowed("role", ("admin", "member")),
            name="ck_organization_invitations_role",
        ),
        CheckConstraint(
            _allowed("status", ("pending", "accepted", "revoked", "expired")),
            name="ck_organization_invitations_status",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_organization_invitations_expiry",
        ),
        CheckConstraint(
            "(status = 'accepted' AND accepted_account_id IS NOT NULL "
            "AND accepted_at IS NOT NULL AND revoked_at IS NULL) OR "
            "(status = 'revoked' AND revoked_at IS NOT NULL "
            "AND accepted_account_id IS NULL AND accepted_at IS NULL) OR "
            "(status IN ('pending', 'expired') AND accepted_account_id IS NULL "
            "AND accepted_at IS NULL AND revoked_at IS NULL)",
            name="ck_organization_invitations_lifecycle",
        ),
        CheckConstraint(
            "(delivery_claim_token IS NULL AND delivery_claimed_until IS NULL) OR "
            "(delivery_claim_token IS NOT NULL AND delivery_claimed_until IS NOT NULL)",
            name="ck_organization_invitations_delivery_claim",
        ),
        Index(
            "uq_organization_invitations_active_email",
            "organization_id",
            "normalized_email",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "uq_organization_invitations_provider_id",
            "provider_invitation_id",
            unique=True,
            postgresql_where=text("provider_invitation_id IS NOT NULL"),
        ),
        Index(
            "ix_organization_invitations_org_status",
            "organization_id",
            "status",
        ),
    )


class SecurityAuditEvent(UUIDPrimaryKey, Base):
    """Append-only allowlisted security evidence without request payloads."""

    __tablename__ = "security_audit_events"
    actor_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", name="fk_security_audit_events_actor")
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", name="fk_security_audit_events_organization")
    )
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        CheckConstraint(
            _allowed(
                "target_type",
                (
                    "account",
                    "organization",
                    "invitation",
                    "membership",
                    "report",
                    "job",
                    "snapshot",
                    "dashboard",
                    "artifact",
                    "session",
                ),
            ),
            name="ck_security_audit_events_target_type",
        ),
        CheckConstraint(
            _allowed(
                "action",
                (
                    "identity.sign_in",
                    "organization.bootstrap",
                    "organization.switch",
                    "invitation.create",
                    "invitation.deliver",
                    "invitation.accept",
                    "invitation.revoke",
                    "membership.create",
                    "membership.remove",
                    "membership.role_change",
                    "report.create",
                    "report.refresh",
                    "report.retry",
                    "snapshot.access",
                    "dashboard.embed_token",
                    "artifact.download",
                    "authorization.deny",
                ),
            ),
            name="ck_security_audit_events_action",
        ),
        CheckConstraint(
            _allowed("outcome", ("allowed", "denied", "succeeded", "failed", "pending")),
            name="ck_security_audit_events_outcome",
        ),
        Index(
            "ix_security_audit_events_organization_time",
            "organization_id",
            "occurred_at",
        ),
        {
            "info": {
                "database_triggers": ("trg_security_audit_events_append_only",)
            }
        },
    )


class AuthTransaction(UUIDPrimaryKey, Base):
    """One-time server-side state for a managed-identity callback."""

    __tablename__ = "auth_transactions"
    state_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    invitation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "organization_invitations.id",
            name="fk_auth_transactions_invitation",
        )
    )
    return_path: Mapped[str] = mapped_column(
        String(500), nullable=False, default="/", server_default="/"
    )
    auth_method: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="authorization_code",
        server_default="authorization_code",
    )
    normalized_email: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("state_digest", name="uq_auth_transactions_state_digest"),
        CheckConstraint(
            "char_length(state_digest) = 64",
            name="ck_auth_transactions_state_digest_length",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_auth_transactions_expiry",
        ),
        CheckConstraint(
            "(auth_method = 'authorization_code' AND normalized_email IS NULL) OR "
            "(auth_method = 'magic_auth' AND normalized_email IS NOT NULL)",
            name="ck_auth_transactions_method",
        ),
        Index("ix_auth_transactions_expires_at", "expires_at"),
    )


class AuthRequestLimit(Base):
    """Shared bounded auth-attempt window keyed by a private client digest."""

    __tablename__ = "auth_request_limits"
    scope: Mapped[str] = mapped_column(String(16), primary_key=True)
    client_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_started_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    __table_args__ = (
        CheckConstraint(
            _allowed("scope", ("start", "callback")),
            name="ck_auth_request_limits_scope",
        ),
        CheckConstraint(
            "char_length(client_digest) = 64",
            name="ck_auth_request_limits_client_digest_length",
        ),
        CheckConstraint(
            "attempt_count > 0",
            name="ck_auth_request_limits_attempt_count",
        ),
        Index("ix_auth_request_limits_updated_at", "updated_at"),
    )


class AccountSession(UUIDPrimaryKey, Timestamped, Base):
    """Opaque local server session; the browser verifier is never persisted."""

    __tablename__ = "account_sessions"
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.id", name="fk_account_sessions_account"),
        nullable=False,
    )
    lookup_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    verifier_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    sealed_provider_state: Mapped[str] = mapped_column(Text, nullable=False)
    csrf_secret: Mapped[str] = mapped_column(String(200), nullable=False)
    rotation_family: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    active_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid
    )
    last_seen_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_refreshed_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    idle_expires_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    absolute_expires_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rotated_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("lookup_id", name="uq_account_sessions_lookup_id"),
        UniqueConstraint(
            "verifier_digest", name="uq_account_sessions_verifier_digest"
        ),
        CheckConstraint(
            "char_length(verifier_digest) = 64",
            name="ck_account_sessions_verifier_digest_length",
        ),
        CheckConstraint(
            "idle_expires_at > created_at "
            "AND absolute_expires_at > created_at "
            "AND idle_expires_at <= absolute_expires_at",
            name="ck_account_sessions_expiry",
        ),
        ForeignKeyConstraint(
            ["account_id", "active_organization_id"],
            [
                "organization_memberships.account_id",
                "organization_memberships.organization_id",
            ],
            name="fk_account_sessions_active_membership",
        ),
        Index("ix_account_sessions_account_id", "account_id"),
        Index("ix_account_sessions_absolute_expires_at", "absolute_expires_at"),
    )


class Team(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "teams"
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    __table_args__ = (UniqueConstraint("source", "source_team_id", name="uq_teams_source_identity"),)


class Season(UUIDPrimaryKey, Base):
    __tablename__ = "seasons"
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_season_id: Mapped[str] = mapped_column(String(100), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("source", "source_season_id", name="uq_seasons_source_identity"),)


class TeamSeason(UUIDPrimaryKey, Base):
    __tablename__ = "team_seasons"
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", name="fk_team_seasons_team"), nullable=False)
    season_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("seasons.id", name="fk_team_seasons_season"), nullable=False)
    source_season_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    division: Mapped[str] = mapped_column(String(16), nullable=False)
    batting_stat_category_id: Mapped[str | None] = mapped_column(String(100))
    pitching_stat_category_id: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (
        UniqueConstraint("team_id", "season_id", name="uq_team_seasons_team_season"),
        UniqueConstraint("source_season_team_id", name="uq_team_seasons_source_id"),
    )


class Player(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "players"
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_player_id: Mapped[str | None] = mapped_column(String(100))
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    __table_args__ = (
        Index(
            "uq_players_authoritative_source_id",
            "source",
            "source_player_id",
            unique=True,
            postgresql_where=text("source_player_id IS NOT NULL"),
        ),
        {
            "info": {
                "database_triggers": (
                    "trg_players_authoritative_source_player",
                )
            }
        },
    )


class Report(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "reports"
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", name="fk_reports_organization"), nullable=False)
    team_season_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("team_seasons.id", name="fk_reports_team_season"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_reports_id_organization"),
        UniqueConstraint("organization_id", "team_season_id", name="uq_reports_organization_team_season"),
    )


class ReportSnapshot(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "report_snapshots"
    __mapper_args__ = {"eager_defaults": False}
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    report_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    predecessor_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft", server_default="draft")
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    collection_contract_version: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="legacy-core-v1",
    )
    source_collected_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(String(200))
    created_by_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", name="fk_report_snapshots_creator_account"),
        server_default=text(
            "NULLIF('00000000-0000-0000-0000-000000000000'::uuid, "
            "'00000000-0000-0000-0000-000000000000'::uuid)"
        ),
    )
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_report_snapshots_id_organization"),
        UniqueConstraint("id", "report_id", "organization_id", name="uq_report_snapshots_lineage_key"),
        ForeignKeyConstraint(
            ["report_id", "organization_id"], ["reports.id", "reports.organization_id"],
            name="fk_report_snapshots_report_organization",
        ),
        ForeignKeyConstraint(
            ["predecessor_snapshot_id", "report_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.report_id", "report_snapshots.organization_id"],
            name="fk_report_snapshots_predecessor_lineage",
        ),
        ForeignKeyConstraint(
            ["created_by_account_id", "organization_id"],
            ["organization_memberships.account_id", "organization_memberships.organization_id"],
            name="fk_report_snapshots_creator_membership",
        ),
        CheckConstraint(_allowed("status", SNAPSHOT_STATUSES), name="ck_report_snapshots_status"),
        CheckConstraint(
            _allowed("collection_contract_version", COLLECTION_CONTRACT_VERSIONS),
            name="ck_report_snapshots_collection_contract_version",
        ),
        CheckConstraint(
            "(status IN ('ready', 'partial') AND published_at IS NOT NULL) OR "
            "(status IN ('draft', 'failed') AND published_at IS NULL)",
            name="ck_report_snapshots_publication_time",
        ),
    )


class PlayerTeamSeason(UUIDPrimaryKey, Base):
    __tablename__ = "player_team_seasons"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("players.id", name="fk_player_team_seasons_player"), nullable=False)
    team_season_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("team_seasons.id", name="fk_player_team_seasons_team_season"), nullable=False)
    identity_status: Mapped[str] = mapped_column(String(20), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(300), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    jersey_number: Mapped[str | None] = mapped_column(String(20))
    position: Mapped[str | None] = mapped_column(String(50))
    __table_args__ = (
        UniqueConstraint("id", "snapshot_id", "organization_id", name="uq_player_team_seasons_snapshot_owner"),
        UniqueConstraint("snapshot_id", "identity_key", name="uq_player_team_seasons_snapshot_identity"),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_player_team_seasons_snapshot_organization",
        ),
        CheckConstraint(_allowed("identity_status", IDENTITY_STATUSES), name="ck_player_team_seasons_identity_status"),
        {
            "info": {
                "database_triggers": (
                    "trg_player_team_seasons_authoritative_source_player",
                )
            }
        },
    )


class ReportSection(UUIDPrimaryKey, Base):
    __tablename__ = "report_sections"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    section: Mapped[str] = mapped_column(String(50), nullable=False)
    critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    verified_empty: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    collected_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    failure_category: Mapped[str | None] = mapped_column(String(100))
    job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_team_id: Mapped[str | None] = mapped_column(String(100))
    source_season_id: Mapped[str | None] = mapped_column(String(100))
    source_season_team_id: Mapped[str | None] = mapped_column(String(100))
    source_stat_category_id: Mapped[str | None] = mapped_column(String(100))
    schema_version: Mapped[str | None] = mapped_column(String(32))
    parser_version: Mapped[str | None] = mapped_column(String(32))
    __table_args__ = (
        UniqueConstraint("snapshot_id", "section", name="uq_report_sections_snapshot_section"),
        UniqueConstraint("id", "snapshot_id", "organization_id", name="uq_report_sections_snapshot_owner"),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"], ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_report_sections_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["job_id", "organization_id"], ["report_jobs.id", "report_jobs.organization_id"],
            name="fk_report_sections_job_organization",
        ),
        CheckConstraint(_allowed("status", SECTION_STATUSES), name="ck_report_sections_status"),
        CheckConstraint("row_count >= 0", name="ck_report_sections_row_count_nonnegative"),
        CheckConstraint("NOT verified_empty OR row_count = 0", name="ck_report_sections_verified_empty"),
    )


class SourceRecord(UUIDPrimaryKey, Base):
    __tablename__ = "source_records"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    section: Mapped[str] = mapped_column(String(50), nullable=False)
    row_ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_season_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_season_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_stat_category_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_player_id: Mapped[str | None] = mapped_column(String(100))
    collected_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_values: Mapped[dict] = mapped_column(JSONB, nullable=False)
    __table_args__ = (
        UniqueConstraint("id", "snapshot_id", "organization_id", name="uq_source_records_snapshot_owner"),
        UniqueConstraint(
            "id",
            "player_team_season_id",
            "snapshot_id",
            "organization_id",
            name="uq_source_records_identity_owner",
        ),
        UniqueConstraint("snapshot_id", "section", "row_ordinal", name="uq_source_records_snapshot_row"),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"], ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_source_records_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            [
                "player_team_seasons.id",
                "player_team_seasons.snapshot_id",
                "player_team_seasons.organization_id",
            ],
            name="fk_source_records_player_snapshot_organization",
        ),
        CheckConstraint("row_ordinal >= 0", name="ck_source_records_row_ordinal_nonnegative"),
        CheckConstraint("char_length(payload_sha256) = 64", name="ck_source_records_sha256_length"),
        {
            "info": {
                "database_triggers": (
                    "trg_source_records_authoritative_source_player",
                )
            }
        },
    )


class BattingFact(UUIDPrimaryKey, Base):
    __tablename__ = "batting_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    games: Mapped[int | None] = mapped_column(Integer)
    games_started: Mapped[int | None] = mapped_column(Integer)
    plate_appearances: Mapped[int | None] = mapped_column(Integer)
    at_bats: Mapped[int | None] = mapped_column(Integer)
    runs: Mapped[int | None] = mapped_column(Integer)
    hits: Mapped[int | None] = mapped_column(Integer)
    doubles: Mapped[int | None] = mapped_column(Integer)
    triples: Mapped[int | None] = mapped_column(Integer)
    home_runs: Mapped[int | None] = mapped_column(Integer)
    runs_batted_in: Mapped[int | None] = mapped_column(Integer)
    walks: Mapped[int | None] = mapped_column(Integer)
    hit_by_pitch: Mapped[int | None] = mapped_column(Integer)
    strikeouts: Mapped[int | None] = mapped_column(Integer)
    sacrifice_flies: Mapped[int | None] = mapped_column(Integer)
    sacrifice_hits: Mapped[int | None] = mapped_column(Integer)
    stolen_bases: Mapped[int | None] = mapped_column(Integer)
    caught_stealing: Mapped[int | None] = mapped_column(Integer)
    total_bases: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"], ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_batting_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_batting_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            [
                "source_record_id",
                "player_team_season_id",
                "snapshot_id",
                "organization_id",
            ],
            [
                "source_records.id",
                "source_records.player_team_season_id",
                "source_records.snapshot_id",
                "source_records.organization_id",
            ],
            name="fk_batting_facts_source_identity",
        ),
        CheckConstraint("at_bats IS NULL OR at_bats >= 0", name="ck_batting_facts_at_bats_nonnegative"),
        CheckConstraint("hits IS NULL OR hits >= 0", name="ck_batting_facts_hits_nonnegative"),
        CheckConstraint("walks IS NULL OR walks >= 0", name="ck_batting_facts_walks_nonnegative"),
        CheckConstraint(
            "strikeouts IS NULL OR strikeouts >= 0",
            name="ck_batting_facts_strikeouts_nonnegative",
        ),
        *(
            CheckConstraint(
                f"{column} IS NULL OR {column} >= 0",
                name=f"ck_batting_facts_{column}_nonnegative",
            )
            for column in (
                "games",
                "games_started",
                "plate_appearances",
                "runs",
                "doubles",
                "triples",
                "home_runs",
                "runs_batted_in",
                "hit_by_pitch",
                "sacrifice_flies",
                "sacrifice_hits",
                "stolen_bases",
                "caught_stealing",
                "total_bases",
            )
        ),
    )


class PitchingFact(UUIDPrimaryKey, Base):
    __tablename__ = "pitching_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    appearances: Mapped[int | None] = mapped_column(Integer)
    games_started: Mapped[int | None] = mapped_column(Integer)
    innings_outs: Mapped[int | None] = mapped_column(Integer)
    hits_allowed: Mapped[int | None] = mapped_column(Integer)
    runs_allowed: Mapped[int | None] = mapped_column(Integer)
    earned_runs: Mapped[int | None] = mapped_column(Integer)
    walks: Mapped[int | None] = mapped_column(Integer)
    strikeouts: Mapped[int | None] = mapped_column(Integer)
    home_runs_allowed: Mapped[int | None] = mapped_column(Integer)
    hit_batters: Mapped[int | None] = mapped_column(Integer)
    batters_faced: Mapped[int | None] = mapped_column(Integer)
    opponent_at_bats: Mapped[int | None] = mapped_column(Integer)
    opponent_sacrifice_flies: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"], ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_pitching_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_pitching_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            [
                "source_record_id",
                "player_team_season_id",
                "snapshot_id",
                "organization_id",
            ],
            [
                "source_records.id",
                "source_records.player_team_season_id",
                "source_records.snapshot_id",
                "source_records.organization_id",
            ],
            name="fk_pitching_facts_source_identity",
        ),
        CheckConstraint("innings_outs IS NULL OR innings_outs >= 0", name="ck_pitching_facts_innings_outs_nonnegative"),
        CheckConstraint(
            "hits_allowed IS NULL OR hits_allowed >= 0",
            name="ck_pitching_facts_hits_allowed_nonnegative",
        ),
        CheckConstraint(
            "earned_runs IS NULL OR earned_runs >= 0",
            name="ck_pitching_facts_earned_runs_nonnegative",
        ),
        CheckConstraint("walks IS NULL OR walks >= 0", name="ck_pitching_facts_walks_nonnegative"),
        CheckConstraint(
            "strikeouts IS NULL OR strikeouts >= 0",
            name="ck_pitching_facts_strikeouts_nonnegative",
        ),
        *(
            CheckConstraint(
                f"{column} IS NULL OR {column} >= 0",
                name=f"ck_pitching_facts_{column}_nonnegative",
            )
            for column in (
                "appearances",
                "games_started",
                "runs_allowed",
                "home_runs_allowed",
                "hit_batters",
                "batters_faced",
                "opponent_at_bats",
                "opponent_sacrifice_flies",
            )
        ),
    )


class FieldingFact(UUIDPrimaryKey, Base):
    __tablename__ = "fielding_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    games: Mapped[int | None] = mapped_column(Integer)
    games_started: Mapped[int | None] = mapped_column(Integer)
    putouts: Mapped[int | None] = mapped_column(Integer)
    assists: Mapped[int | None] = mapped_column(Integer)
    errors: Mapped[int | None] = mapped_column(Integer)
    total_chances: Mapped[int | None] = mapped_column(Integer)
    double_plays: Mapped[int | None] = mapped_column(Integer)
    fielding_percentage: Mapped[object | None] = mapped_column(Numeric(6, 5))
    passed_balls: Mapped[int | None] = mapped_column(Integer)
    stolen_base_attempts: Mapped[int | None] = mapped_column(Integer)
    caught_stealing_by: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_fielding_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_fielding_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "player_team_season_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.player_team_season_id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_fielding_facts_source_identity",
        ),
        CheckConstraint(
            "fielding_percentage IS NULL OR "
            "(fielding_percentage >= 0 AND fielding_percentage <= 1)",
            name="ck_fielding_facts_fielding_percentage_range",
        ),
        *(
            CheckConstraint(
                f"{column} IS NULL OR {column} >= 0",
                name=f"ck_fielding_facts_{column}_nonnegative",
            )
            for column in (
                "games",
                "games_started",
                "putouts",
                "assists",
                "errors",
                "total_chances",
                "double_plays",
                "passed_balls",
                "stolen_base_attempts",
                "caught_stealing_by",
            )
        ),
        {
            "info": {
                "database_triggers": ("trg_fielding_facts_immutable",)
            }
        },
    )


class SeasonConferenceEvidence(UUIDPrimaryKey, Base):
    __tablename__ = "season_conference_evidence"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_season_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_season_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    conference_id: Mapped[str | None] = mapped_column(String(100))
    evidence_status: Mapped[str] = mapped_column(String(20), nullable=False)
    collected_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "id", "snapshot_id", "organization_id",
            name="uq_season_conference_evidence_snapshot_owner",
        ),
        UniqueConstraint(
            "snapshot_id", "source_season_id", "source_season_team_id",
            name="uq_season_conference_evidence_team_season",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_season_conference_evidence_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_season_conference_evidence_source_owner",
        ),
        CheckConstraint(
            _allowed("evidence_status", ("present", "source_absent")),
            name="ck_season_conference_evidence_status",
        ),
        CheckConstraint(
            "(evidence_status = 'present' AND conference_id IS NOT NULL) OR "
            "(evidence_status = 'source_absent' AND conference_id IS NULL)",
            name="ck_season_conference_evidence_value_status",
        ),
        CheckConstraint(
            "char_length(payload_sha256) = 64",
            name="ck_season_conference_evidence_sha256_length",
        ),
        {"info": {"database_triggers": ("trg_season_conference_evidence_immutable",)}},
    )


class Game(UUIDPrimaryKey, Base):
    __tablename__ = "games"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_season_id: Mapped[str] = mapped_column(String(100), nullable=False)
    game_date: Mapped[object] = mapped_column(Date, nullable=False)
    completed_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    result_code: Mapped[str | None] = mapped_column(String(16))
    result_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    opponent_team_id: Mapped[str | None] = mapped_column(String(100))
    opponent_season_team_id: Mapped[str | None] = mapped_column(String(100))
    report_team_conference_evidence_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    opponent_conference_evidence_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    doubleheader_ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    venue: Mapped[str] = mapped_column(String(16), nullable=False)
    source_game_id: Mapped[str | None] = mapped_column(String(100))
    fixture_fallback_key: Mapped[str | None] = mapped_column(String(300))
    identity_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    fixture_test_mode: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    __table_args__ = (
        UniqueConstraint(
            "id", "snapshot_id", "organization_id",
            name="uq_games_snapshot_owner",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_games_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_games_source_owner",
        ),
        ForeignKeyConstraint(
            ["report_team_conference_evidence_id", "snapshot_id", "organization_id"],
            ["season_conference_evidence.id", "season_conference_evidence.snapshot_id", "season_conference_evidence.organization_id"],
            name="fk_games_report_conference_owner",
        ),
        ForeignKeyConstraint(
            ["opponent_conference_evidence_id", "snapshot_id", "organization_id"],
            ["season_conference_evidence.id", "season_conference_evidence.snapshot_id", "season_conference_evidence.organization_id"],
            name="fk_games_opponent_conference_owner",
        ),
        CheckConstraint(
            _allowed("status", ("scheduled", "completed", "canceled", "postponed", "no_contest")),
            name="ck_games_status",
        ),
        CheckConstraint(
            _allowed("venue", ("home", "away", "neutral")),
            name="ck_games_venue",
        ),
        CheckConstraint(
            "doubleheader_ordinal >= 1",
            name="ck_games_doubleheader_ordinal_positive",
        ),
        CheckConstraint(
            "char_length(result_sha256) = 64",
            name="ck_games_result_sha256_length",
        ),
        CheckConstraint(
            "(identity_kind = 'source' AND source_game_id IS NOT NULL "
            "AND fixture_fallback_key IS NULL AND NOT fixture_test_mode) OR "
            "(identity_kind = 'fixture_fallback' AND source_game_id IS NULL "
            "AND fixture_fallback_key IS NOT NULL AND fixture_test_mode)",
            name="ck_games_identity_contract",
        ),
        Index(
            "uq_games_snapshot_source_identity",
            "organization_id", "snapshot_id", "source_game_id",
            unique=True,
            postgresql_where=text("source_game_id IS NOT NULL"),
        ),
        Index(
            "uq_games_snapshot_fixture_identity",
            "organization_id", "snapshot_id", "fixture_fallback_key",
            unique=True,
            postgresql_where=text(
                "source_game_id IS NULL AND identity_kind = 'fixture_fallback'"
            ),
        ),
        {"info": {"database_triggers": ("trg_games_immutable",)}},
    )


class StatisticScope(UUIDPrimaryKey, Base):
    __tablename__ = "statistic_scopes"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    scope_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_code: Mapped[str] = mapped_column(String(64), nullable=False)
    stat_type: Mapped[str] = mapped_column(String(16), nullable=False)
    display_label: Mapped[str] = mapped_column(String(120), nullable=False)
    source_identifier: Mapped[str | None] = mapped_column(String(100))
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_season_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_season_team_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_stat_category_id: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    availability_reason: Mapped[str | None] = mapped_column(String(100))
    collected_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    parser_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    sample_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    source_payload_sha256: Mapped[str | None] = mapped_column(String(64))
    schedule_source_record_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    start_date: Mapped[object | None] = mapped_column(Date)
    end_date: Mapped[object | None] = mapped_column(Date)
    actual_game_count: Mapped[int | None] = mapped_column(Integer)
    report_conference_id: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (
        UniqueConstraint(
            "id", "snapshot_id", "organization_id",
            name="uq_statistic_scopes_snapshot_owner",
        ),
        UniqueConstraint(
            "snapshot_id", "stat_type", "scope_code",
            name="uq_statistic_scopes_snapshot_type_code",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_statistic_scopes_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["schedule_source_record_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_statistic_scopes_schedule_source_owner",
        ),
        CheckConstraint(
            _allowed("scope_kind", ("source_split", "computed_game")),
            name="ck_statistic_scopes_kind",
        ),
        CheckConstraint(
            _allowed("stat_type", ("batting", "pitching", "fielding")),
            name="ck_statistic_scopes_stat_type",
        ),
        CheckConstraint(
            _allowed("status", SCOPE_STATUSES),
            name="ck_statistic_scopes_status",
        ),
        CheckConstraint(
            "(scope_kind = 'source_split' AND status IN ('complete', 'partial') "
            "AND source_identifier IS NOT NULL) OR "
            "(scope_kind = 'computed_game' AND source_identifier IS NULL) OR "
            "status IN ('unavailable', 'failed')",
            name="ck_statistic_scopes_source_status",
        ),
        CheckConstraint(
            "(status = 'complete' AND availability_reason IS NULL) OR "
            "(status <> 'complete' AND availability_reason IS NOT NULL)",
            name="ck_statistic_scopes_reason_status",
        ),
        CheckConstraint(
            "jsonb_typeof(sample_json) = 'object'",
            name="ck_statistic_scopes_sample_object",
        ),
        CheckConstraint(
            "source_payload_sha256 IS NULL OR char_length(source_payload_sha256) = 64",
            name="ck_statistic_scopes_sha256_length",
        ),
        CheckConstraint(
            "actual_game_count IS NULL OR actual_game_count >= 0",
            name="ck_statistic_scopes_game_count_nonnegative",
        ),
        CheckConstraint(
            "scope_kind <> 'computed_game' OR "
            "(schedule_source_record_id IS NOT NULL AND actual_game_count IS NOT NULL)",
            name="ck_statistic_scopes_computed_source",
        ),
        CheckConstraint(
            "(actual_game_count IS NULL) OR "
            "(actual_game_count = 0 AND start_date IS NULL AND end_date IS NULL) OR "
            "(actual_game_count > 0 AND start_date IS NOT NULL AND end_date IS NOT NULL "
            "AND start_date <= end_date)",
            name="ck_statistic_scopes_date_range",
        ),
        {"info": {"database_triggers": ("trg_statistic_scopes_immutable",)}},
    )


class StatisticScopeGame(UUIDPrimaryKey, Base):
    __tablename__ = "statistic_scope_games"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    statistic_scope_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    game_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    membership_ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "statistic_scope_id", "game_id",
            name="uq_statistic_scope_games_scope_game",
        ),
        UniqueConstraint(
            "statistic_scope_id", "membership_ordinal",
            name="uq_statistic_scope_games_scope_ordinal",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_statistic_scope_games_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["statistic_scope_id", "snapshot_id", "organization_id"],
            ["statistic_scopes.id", "statistic_scopes.snapshot_id", "statistic_scopes.organization_id"],
            name="fk_statistic_scope_games_scope_owner",
        ),
        ForeignKeyConstraint(
            ["game_id", "snapshot_id", "organization_id"],
            ["games.id", "games.snapshot_id", "games.organization_id"],
            name="fk_statistic_scope_games_game_owner",
        ),
        CheckConstraint(
            "membership_ordinal >= 1",
            name="ck_statistic_scope_games_ordinal_positive",
        ),
        {"info": {"database_triggers": ("trg_statistic_scope_games_immutable",)}},
    )


class ScopedBattingFact(UUIDPrimaryKey, Base):
    __tablename__ = "scoped_batting_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    statistic_scope_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    at_bats: Mapped[int | None] = mapped_column(Integer)
    hits: Mapped[int | None] = mapped_column(Integer)
    sample_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    counts_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    contributing_fact_ids: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    __table_args__ = (
        UniqueConstraint(
            "statistic_scope_id", "player_team_season_id",
            name="uq_scoped_batting_facts_scope_player",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_scoped_batting_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["statistic_scope_id", "snapshot_id", "organization_id"],
            ["statistic_scopes.id", "statistic_scopes.snapshot_id", "statistic_scopes.organization_id"],
            name="fk_scoped_batting_facts_scope_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_scoped_batting_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "player_team_season_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.player_team_season_id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_scoped_batting_facts_source_identity",
        ),
        CheckConstraint(
            "at_bats IS NULL OR at_bats >= 0",
            name="ck_scoped_batting_facts_at_bats_nonnegative",
        ),
        CheckConstraint(
            "hits IS NULL OR hits >= 0",
            name="ck_scoped_batting_facts_hits_nonnegative",
        ),
        CheckConstraint(
            "hits IS NULL OR at_bats IS NULL OR hits <= at_bats",
            name="ck_scoped_batting_facts_hits_lte_at_bats",
        ),
        CheckConstraint(
            "jsonb_typeof(sample_json) = 'object'",
            name="ck_scoped_batting_facts_sample_object",
        ),
        CheckConstraint(
            "jsonb_typeof(counts_json) = 'object'",
            name="ck_scoped_batting_facts_counts_object",
        ),
        CheckConstraint(
            "jsonb_typeof(contributing_fact_ids) = 'array'",
            name="ck_scoped_batting_facts_contributions_array",
        ),
        {"info": {"database_triggers": ("trg_scoped_batting_facts_immutable",)}},
    )


class ScopedPitchingFact(UUIDPrimaryKey, Base):
    __tablename__ = "scoped_pitching_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    statistic_scope_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    opponent_at_bats: Mapped[int | None] = mapped_column(Integer)
    hits_allowed: Mapped[int | None] = mapped_column(Integer)
    sample_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    counts_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    contributing_fact_ids: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    __table_args__ = (
        UniqueConstraint(
            "statistic_scope_id", "player_team_season_id",
            name="uq_scoped_pitching_facts_scope_player",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_scoped_pitching_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["statistic_scope_id", "snapshot_id", "organization_id"],
            ["statistic_scopes.id", "statistic_scopes.snapshot_id", "statistic_scopes.organization_id"],
            name="fk_scoped_pitching_facts_scope_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_scoped_pitching_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "player_team_season_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.player_team_season_id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_scoped_pitching_facts_source_identity",
        ),
        CheckConstraint(
            "opponent_at_bats IS NULL OR opponent_at_bats >= 0",
            name="ck_scoped_pitching_facts_opponent_at_bats_nonnegative",
        ),
        CheckConstraint(
            "hits_allowed IS NULL OR hits_allowed >= 0",
            name="ck_scoped_pitching_facts_hits_allowed_nonnegative",
        ),
        CheckConstraint(
            "hits_allowed IS NULL OR opponent_at_bats IS NULL "
            "OR hits_allowed <= opponent_at_bats",
            name="ck_scoped_pitching_facts_hits_lte_at_bats",
        ),
        CheckConstraint(
            "jsonb_typeof(sample_json) = 'object'",
            name="ck_scoped_pitching_facts_sample_object",
        ),
        CheckConstraint(
            "jsonb_typeof(counts_json) = 'object'",
            name="ck_scoped_pitching_facts_counts_object",
        ),
        CheckConstraint(
            "jsonb_typeof(contributing_fact_ids) = 'array'",
            name="ck_scoped_pitching_facts_contributions_array",
        ),
        {"info": {"database_triggers": ("trg_scoped_pitching_facts_immutable",)}},
    )


class ScopedFieldingFact(UUIDPrimaryKey, Base):
    __tablename__ = "scoped_fielding_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    statistic_scope_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    putouts: Mapped[int | None] = mapped_column(Integer)
    assists: Mapped[int | None] = mapped_column(Integer)
    errors: Mapped[int | None] = mapped_column(Integer)
    total_chances: Mapped[int | None] = mapped_column(Integer)
    sample_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    counts_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    contributing_fact_ids: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    __table_args__ = (
        UniqueConstraint(
            "statistic_scope_id", "player_team_season_id",
            name="uq_scoped_fielding_facts_scope_player",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_scoped_fielding_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["statistic_scope_id", "snapshot_id", "organization_id"],
            ["statistic_scopes.id", "statistic_scopes.snapshot_id", "statistic_scopes.organization_id"],
            name="fk_scoped_fielding_facts_scope_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_scoped_fielding_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "player_team_season_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.player_team_season_id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_scoped_fielding_facts_source_identity",
        ),
        *(
            CheckConstraint(
                f"{column} IS NULL OR {column} >= 0",
                name=f"ck_scoped_fielding_facts_{column}_nonnegative",
            )
            for column in ("putouts", "assists", "errors", "total_chances")
        ),
        CheckConstraint(
            "jsonb_typeof(sample_json) = 'object'",
            name="ck_scoped_fielding_facts_sample_object",
        ),
        CheckConstraint(
            "jsonb_typeof(counts_json) = 'object'",
            name="ck_scoped_fielding_facts_counts_object",
        ),
        CheckConstraint(
            "jsonb_typeof(contributing_fact_ids) = 'array'",
            name="ck_scoped_fielding_facts_contributions_array",
        ),
        {"info": {"database_triggers": ("trg_scoped_fielding_facts_immutable",)}},
    )


class CareerSeasonFact(UUIDPrimaryKey, Base):
    __tablename__ = "career_season_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    row_id: Mapped[str] = mapped_column(String(64), nullable=False)
    stat_type: Mapped[str] = mapped_column(String(16), nullable=False)
    season_label: Mapped[str] = mapped_column(String(32), nullable=False)
    source_season_id: Mapped[str | None] = mapped_column(String(100))
    school_name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_season_team_id: Mapped[str | None] = mapped_column(String(100))
    division: Mapped[str | None] = mapped_column(String(16))
    source_stat_category_id: Mapped[str] = mapped_column(String(100), nullable=False)
    counts_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    rates_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    at_bats: Mapped[int | None] = mapped_column(Integer)
    hits: Mapped[int | None] = mapped_column(Integer)
    innings_outs: Mapped[int | None] = mapped_column(Integer)
    earned_runs: Mapped[int | None] = mapped_column(Integer)
    putouts: Mapped[int | None] = mapped_column(Integer)
    assists: Mapped[int | None] = mapped_column(Integer)
    errors: Mapped[int | None] = mapped_column(Integer)
    total_chances: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        UniqueConstraint(
            "snapshot_id", "player_team_season_id", "stat_type", "row_id",
            name="uq_career_season_facts_snapshot_player_type_row",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_career_season_facts_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_career_season_facts_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "player_team_season_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.player_team_season_id", "source_records.snapshot_id", "source_records.organization_id"],
            name="fk_career_season_facts_source_identity",
        ),
        CheckConstraint(
            _allowed("stat_type", ("batting", "pitching", "fielding")),
            name="ck_career_season_facts_stat_type",
        ),
        CheckConstraint(
            "division IS NULL OR division IN ('d1', 'd2', 'd3')",
            name="ck_career_season_facts_division",
        ),
        CheckConstraint("char_length(row_id) = 64", name="ck_career_season_facts_row_id_length"),
        CheckConstraint("jsonb_typeof(counts_json) = 'object'", name="ck_career_season_facts_counts_object"),
        CheckConstraint("jsonb_typeof(rates_json) = 'object'", name="ck_career_season_facts_rates_object"),
        *(
            CheckConstraint(
                f"{column} IS NULL OR {column} >= 0",
                name=f"ck_career_season_facts_{column}_nonnegative",
            )
            for column in (
                "at_bats", "hits", "innings_outs", "earned_runs", "putouts",
                "assists", "errors", "total_chances",
            )
        ),
        CheckConstraint(
            "hits IS NULL OR at_bats IS NULL OR hits <= at_bats",
            name="ck_career_season_facts_hits_lte_at_bats",
        ),
        {"info": {"database_triggers": ("trg_career_season_facts_immutable",)}},
    )


class CareerAggregate(UUIDPrimaryKey, Base):
    __tablename__ = "career_aggregates"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    stat_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    availability_reason: Mapped[str | None] = mapped_column(String(100))
    definition_version: Mapped[str] = mapped_column(String(50), nullable=False)
    counts_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    included_row_ids: Mapped[list] = mapped_column(JSONB, nullable=False)
    excluded_rows_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "snapshot_id", "player_team_season_id", "stat_type",
            name="uq_career_aggregates_snapshot_player_type",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_career_aggregates_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_career_aggregates_player_snapshot_organization",
        ),
        CheckConstraint(
            _allowed("stat_type", ("batting", "pitching", "fielding")),
            name="ck_career_aggregates_stat_type",
        ),
        CheckConstraint(
            _allowed("status", ("complete", "partial", "unavailable")),
            name="ck_career_aggregates_status",
        ),
        CheckConstraint(
            "(status = 'complete' AND availability_reason IS NULL) OR "
            "(status <> 'complete' AND availability_reason IS NOT NULL)",
            name="ck_career_aggregates_reason_status",
        ),
        CheckConstraint("jsonb_typeof(counts_json) = 'object'", name="ck_career_aggregates_counts_object"),
        CheckConstraint("jsonb_typeof(included_row_ids) = 'array'", name="ck_career_aggregates_included_array"),
        CheckConstraint("jsonb_typeof(excluded_rows_json) = 'object'", name="ck_career_aggregates_excluded_object"),
        {"info": {"database_triggers": ("trg_career_aggregates_immutable",)}},
    )


def _game_log_constraints(table_name: str, count_columns: tuple[str, ...]):
    return (
        UniqueConstraint(
            "snapshot_id", "player_team_season_id", "game_id",
            name=f"uq_{table_name}_snapshot_player_game",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name=f"fk_{table_name}_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name=f"fk_{table_name}_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["source_record_id", "player_team_season_id", "snapshot_id", "organization_id"],
            ["source_records.id", "source_records.player_team_season_id", "source_records.snapshot_id", "source_records.organization_id"],
            name=f"fk_{table_name}_source_identity",
        ),
        ForeignKeyConstraint(
            ["game_id", "snapshot_id", "organization_id"],
            ["games.id", "games.snapshot_id", "games.organization_id"],
            name=f"fk_{table_name}_game_owner",
        ),
        CheckConstraint("char_length(row_id) = 64", name=f"ck_{table_name}_row_id_length"),
        CheckConstraint("jsonb_typeof(counts_json) = 'object'", name=f"ck_{table_name}_counts_object"),
        *(
            CheckConstraint(
                f"{column} IS NULL OR {column} >= 0",
                name=f"ck_{table_name}_{column}_nonnegative",
            )
            for column in count_columns
        ),
    )


class BattingGameLogFact(UUIDPrimaryKey, Base):
    __tablename__ = "batting_game_log_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    game_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    row_id: Mapped[str] = mapped_column(String(64), nullable=False)
    at_bats: Mapped[int | None] = mapped_column(Integer)
    hits: Mapped[int | None] = mapped_column(Integer)
    runs: Mapped[int | None] = mapped_column(Integer)
    home_runs: Mapped[int | None] = mapped_column(Integer)
    walks: Mapped[int | None] = mapped_column(Integer)
    strikeouts: Mapped[int | None] = mapped_column(Integer)
    counts_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    __table_args__ = (
        *_game_log_constraints(
            "batting_game_log_facts",
            ("at_bats", "hits", "runs", "home_runs", "walks", "strikeouts"),
        ),
        CheckConstraint(
            "hits IS NULL OR at_bats IS NULL OR hits <= at_bats",
            name="ck_batting_game_log_facts_hits_lte_at_bats",
        ),
        {"info": {"database_triggers": ("trg_batting_game_log_facts_immutable",)}},
    )


class PitchingGameLogFact(UUIDPrimaryKey, Base):
    __tablename__ = "pitching_game_log_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    game_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    row_id: Mapped[str] = mapped_column(String(64), nullable=False)
    innings_outs: Mapped[int | None] = mapped_column(Integer)
    hits_allowed: Mapped[int | None] = mapped_column(Integer)
    runs_allowed: Mapped[int | None] = mapped_column(Integer)
    earned_runs: Mapped[int | None] = mapped_column(Integer)
    walks: Mapped[int | None] = mapped_column(Integer)
    strikeouts: Mapped[int | None] = mapped_column(Integer)
    batters_faced: Mapped[int | None] = mapped_column(Integer)
    counts_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    __table_args__ = (
        *_game_log_constraints(
            "pitching_game_log_facts",
            (
                "innings_outs", "hits_allowed", "runs_allowed", "earned_runs",
                "walks", "strikeouts", "batters_faced",
            ),
        ),
        {"info": {"database_triggers": ("trg_pitching_game_log_facts_immutable",)}},
    )


class FieldingGameLogFact(UUIDPrimaryKey, Base):
    __tablename__ = "fielding_game_log_facts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    player_team_season_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    source_record_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    game_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    row_id: Mapped[str] = mapped_column(String(64), nullable=False)
    putouts: Mapped[int | None] = mapped_column(Integer)
    assists: Mapped[int | None] = mapped_column(Integer)
    errors: Mapped[int | None] = mapped_column(Integer)
    total_chances: Mapped[int | None] = mapped_column(Integer)
    passed_balls: Mapped[int | None] = mapped_column(Integer)
    stolen_base_attempts: Mapped[int | None] = mapped_column(Integer)
    caught_stealing_by: Mapped[int | None] = mapped_column(Integer)
    counts_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    __table_args__ = (
        *_game_log_constraints(
            "fielding_game_log_facts",
            (
                "putouts", "assists", "errors", "total_chances", "passed_balls",
                "stolen_base_attempts", "caught_stealing_by",
            ),
        ),
        {"info": {"database_triggers": ("trg_fielding_game_log_facts_immutable",)}},
    )


class MetricDefinition(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "metric_definitions"
    code: Mapped[str] = mapped_column(String(100), nullable=False)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    formula: Mapped[str] = mapped_column(Text, nullable=False)
    weight_set_version: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (UniqueConstraint("code", "version", name="uq_metric_definitions_code_version"),)


class MetricConstantSet(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "metric_constant_sets"
    metric_definition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "metric_definitions.id",
            name="fk_metric_constant_sets_definition",
        ),
        nullable=False,
    )
    metric_code: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    season_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("seasons.id", name="fk_metric_constant_sets_season"),
        nullable=False,
    )
    division: Mapped[str] = mapped_column(String(16), nullable=False)
    constant_type: Mapped[str] = mapped_column(String(32), nullable=False)
    values_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    methodology: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_identifier: Mapped[str] = mapped_column(String(200), nullable=False)
    collected_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    verified_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    verified_by_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", name="fk_metric_constant_sets_verifier")
    )
    __table_args__ = (
        UniqueConstraint(
            "metric_definition_id",
            "season_id",
            "division",
            "version",
            name="uq_metric_constant_sets_definition_season_division_version",
        ),
        UniqueConstraint(
            "id",
            "metric_definition_id",
            name="uq_metric_constant_sets_id_definition",
        ),
        CheckConstraint(
            _allowed("metric_code", ("woba", "fip")),
            name="ck_metric_constant_sets_metric_code",
        ),
        CheckConstraint(
            _allowed("verification_status", ("pending", "verified", "rejected")),
            name="ck_metric_constant_sets_verification_status",
        ),
        CheckConstraint(
            "char_length(payload_sha256) = 64",
            name="ck_metric_constant_sets_sha256_length",
        ),
        CheckConstraint(
            "jsonb_typeof(values_json) = 'object'",
            name="ck_metric_constant_sets_values_object",
        ),
        CheckConstraint(
            "(metric_code = 'woba' AND constant_type = 'weight_set') OR "
            "(metric_code = 'fip' AND constant_type = 'additive_constant')",
            name="ck_metric_constant_sets_code_type",
        ),
        CheckConstraint(
            "(verification_status = 'verified' AND verified_at IS NOT NULL) OR "
            "(verification_status <> 'verified' AND verified_at IS NULL "
            "AND verified_by_account_id IS NULL)",
            name="ck_metric_constant_sets_verified_fields",
        ),
        {
            "info": {
                "database_triggers": (
                    "trg_metric_constant_sets_append_only",
                )
            }
        },
    )


class MetricValue(UUIDPrimaryKey, Base):
    __tablename__ = "metric_values"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    metric_definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("metric_definitions.id", name="fk_metric_values_definition"), nullable=False)
    player_team_season_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    value: Mapped[object | None] = mapped_column(Numeric(20, 8))
    unavailable_reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="available", server_default="available"
    )
    reason_code: Mapped[str | None] = mapped_column(String(100))
    inputs_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    sample_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    scope: Mapped[str | None] = mapped_column(String(64))
    statistic_scope_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    constant_set_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    __table_args__ = (
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"], ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_metric_values_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["player_team_season_id", "snapshot_id", "organization_id"],
            ["player_team_seasons.id", "player_team_seasons.snapshot_id", "player_team_seasons.organization_id"],
            name="fk_metric_values_player_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["statistic_scope_id", "snapshot_id", "organization_id"],
            ["statistic_scopes.id", "statistic_scopes.snapshot_id", "statistic_scopes.organization_id"],
            name="fk_metric_values_statistic_scope_owner",
        ),
        ForeignKeyConstraint(
            ["constant_set_id", "metric_definition_id"],
            ["metric_constant_sets.id", "metric_constant_sets.metric_definition_id"],
            name="fk_metric_values_constant_definition",
        ),
        CheckConstraint(
            _allowed("status", METRIC_STATUSES),
            name="ck_metric_values_status",
        ),
        CheckConstraint(
            "(status = 'available' AND value IS NOT NULL AND reason_code IS NULL) OR "
            "(status <> 'available' AND value IS NULL AND reason_code IS NOT NULL) OR "
            "(value IS NULL AND unavailable_reason IS NOT NULL "
            "AND reason_code IS NULL)",
            name="ck_metric_values_value_status_reason",
        ),
        CheckConstraint(
            "jsonb_typeof(inputs_json) = 'object'",
            name="ck_metric_values_inputs_object",
        ),
        CheckConstraint(
            "jsonb_typeof(sample_json) = 'object'",
            name="ck_metric_values_sample_object",
        ),
        CheckConstraint(
            "scope IS NULL OR char_length(scope) > 0",
            name="ck_metric_values_scope_nonempty",
        ),
        CheckConstraint(
            "(status = 'unavailable_constant' AND constant_set_id IS NULL) OR "
            "status <> 'unavailable_constant'",
            name="ck_metric_values_unavailable_constant_reference",
        ),
    )


class ReportJob(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "report_jobs"
    __mapper_args__ = {"eager_defaults": False}
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    report_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    result_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, unique=True)
    requested_by_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", name="fk_report_jobs_requester_account"),
        server_default=text(
            "NULLIF('00000000-0000-0000-0000-000000000000'::uuid, "
            "'00000000-0000-0000-0000-000000000000'::uuid)"
        ),
    )
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    build_profile: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="detailed"
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued", server_default="queued")
    failure_category: Mapped[str | None] = mapped_column(String(100))
    failure_message: Mapped[str | None] = mapped_column(String(200))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default="3")
    dispatch_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    started_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    phase3_live_pages_consumed: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    phase3_collection_started_at: Mapped[object | None] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue()
    )
    enqueued_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    broker_message_id: Mapped[str | None] = mapped_column(String(100))
    started_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_report_jobs_id_organization"),
        UniqueConstraint("organization_id", "idempotency_key", name="uq_report_jobs_organization_idempotency"),
        ForeignKeyConstraint(
            ["report_id", "organization_id"], ["reports.id", "reports.organization_id"],
            name="fk_report_jobs_report_organization",
        ),
        ForeignKeyConstraint(
            ["result_snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_report_jobs_result_snapshot_organization",
        ),
        ForeignKeyConstraint(
            ["requested_by_account_id", "organization_id"],
            ["organization_memberships.account_id", "organization_memberships.organization_id"],
            name="fk_report_jobs_requester_membership",
        ),
        CheckConstraint(_allowed("status", JOB_STATUSES), name="ck_report_jobs_status"),
        CheckConstraint(
            _allowed("build_profile", BUILD_PROFILES),
            name="ck_report_jobs_build_profile",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_report_jobs_attempt_count_nonnegative"),
        CheckConstraint("max_attempts BETWEEN 1 AND 10", name="ck_report_jobs_max_attempts_bounded"),
        CheckConstraint(
            "dispatch_generation >= 1",
            name="ck_report_jobs_dispatch_generation_positive",
        ),
        CheckConstraint(
            "started_generation >= 0",
            name="ck_report_jobs_started_generation_nonnegative",
        ),
        CheckConstraint(
            "started_generation <= dispatch_generation",
            name="ck_report_jobs_started_generation_current",
        ),
        CheckConstraint(
            "phase3_live_pages_consumed BETWEEN 0 AND 500",
            name="ck_report_jobs_phase3_live_pages_consumed_bounded",
        ),
    )


class ReportJobDispatch(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "report_job_dispatch_outbox"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending"
    )
    message_id: Mapped[str] = mapped_column(
        String(100), nullable=False, default=lambda: str(uuid.uuid4())
    )
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    leased_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    publish_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    acknowledged_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    redispatch_after: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "organization_id"],
            ["report_jobs.id", "report_jobs.organization_id"],
            name="fk_report_job_dispatch_job_organization",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            _allowed(
                "status", ("pending", "leased", "acknowledged", "closed")
            ),
            name="ck_report_job_dispatch_status",
        ),
        CheckConstraint(
            "publish_attempts >= 0",
            name="ck_report_job_dispatch_publish_attempts_nonnegative",
        ),
        CheckConstraint(
            "generation >= 1",
            name="ck_report_job_dispatch_generation_positive",
        ),
        CheckConstraint(
            "(status = 'leased' AND lease_token IS NOT NULL "
            "AND lease_expires_at IS NOT NULL) OR "
            "(status <> 'leased' AND lease_token IS NULL "
            "AND lease_expires_at IS NULL)",
            name="ck_report_job_dispatch_lease_state",
        ),
        Index(
            "uq_report_job_dispatch_active_job",
            "job_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending', 'leased', 'acknowledged')"
            ),
        ),
        Index(
            "ix_report_job_dispatch_due",
            "status",
            "next_attempt_at",
            "lease_expires_at",
        ),
        Index(
            "ix_report_job_dispatch_organization", "organization_id", "job_id"
        ),
    )


class RequestLedger(UUIDPrimaryKey, Base):
    """Content-free accounting for one supplemental collection request."""

    __tablename__ = "request_ledgers"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    dispatch_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    family: Mapped[str] = mapped_column(String(50), nullable=False)
    source_identity: Mapped[str] = mapped_column(String(200), nullable=False)
    request_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    safe_category: Mapped[str | None] = mapped_column(String(100))
    budget_remaining: Mapped[int] = mapped_column(Integer, nullable=False)
    pages_consumed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "job_id", "dispatch_generation",
            "family", "source_identity",
            name="uq_request_ledgers_job_generation_family_source",
        ),
        ForeignKeyConstraint(
            ["job_id", "organization_id"],
            ["report_jobs.id", "report_jobs.organization_id"],
            name="fk_request_ledgers_job_organization",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_request_ledgers_snapshot_organization",
        ),
        CheckConstraint(
            "family ~ '^[a-z][a-z0-9_:]{0,49}$'",
            name="ck_request_ledgers_family_safe",
        ),
        CheckConstraint(
            "source_identity ~ '^[a-z0-9][a-z0-9:_-]{0,199}$'",
            name="ck_request_ledgers_source_identity_safe",
        ),
        CheckConstraint(
            _allowed("request_kind", ("planned", "cache", "live")),
            name="ck_request_ledgers_request_kind",
        ),
        CheckConstraint(
            _allowed(
                "outcome",
                (
                    "planned", "cache_hit", "live_complete", "live_failed",
                    "budget_exhausted", "capacity_exhausted", "interrupted",
                ),
            ),
            name="ck_request_ledgers_outcome",
        ),
        CheckConstraint(
            "safe_category IS NULL OR "
            "safe_category ~ '^[a-z][a-z0-9_]{0,99}$'",
            name="ck_request_ledgers_safe_category",
        ),
        CheckConstraint(
            "budget_remaining BETWEEN 0 AND 500",
            name="ck_request_ledgers_budget_remaining",
        ),
        CheckConstraint(
            "dispatch_generation >= 1",
            name="ck_request_ledgers_dispatch_generation_positive",
        ),
        CheckConstraint(
            "pages_consumed BETWEEN 0 AND 500",
            name="ck_request_ledgers_pages_consumed_bounded",
        ),
        CheckConstraint(
            "(outcome = 'planned' AND completed_at IS NULL) OR "
            "(outcome <> 'planned' AND completed_at IS NOT NULL "
            "AND completed_at >= started_at)",
            name="ck_request_ledgers_lifecycle",
        ),
        Index(
            "ix_request_ledgers_job",
            "job_id",
            "dispatch_generation",
            "started_at",
        ),
    )


class ExternalRefreshDiagnostic(UUIDPrimaryKey, Base):
    """Provider-neutral, tenant-owned metadata for downstream refresh attempts."""

    __tablename__ = "external_refresh_diagnostics"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    report_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    safe_category: Mapped[str | None] = mapped_column(String(100))
    safe_reason_code: Mapped[str | None] = mapped_column(String(100))
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(120), nullable=False)
    requested_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(
            ["report_id", "organization_id"],
            ["reports.id", "reports.organization_id"],
            name="fk_external_refresh_diagnostics_report_organization",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "report_id", "organization_id"],
            ["report_snapshots.id", "report_snapshots.report_id", "report_snapshots.organization_id"],
            name="fk_external_refresh_diagnostics_snapshot_lineage",
        ),
        UniqueConstraint(
            "organization_id", "snapshot_id", "provider", "attempt_number",
            name="uq_external_refresh_diagnostics_snapshot_attempt",
        ),
        UniqueConstraint(
            "provider", "correlation_id",
            name="uq_external_refresh_diagnostics_provider_correlation",
        ),
        CheckConstraint(
            "provider ~ '^[a-z][a-z0-9_]{0,31}$'",
            name="ck_external_refresh_diagnostics_provider_safe",
        ),
        CheckConstraint(
            _allowed("status", ("pending", "completed", "failed")),
            name="ck_external_refresh_diagnostics_status",
        ),
        CheckConstraint(
            "safe_category IS NULL OR safe_category ~ '^[a-z][a-z0-9_]{0,99}$'",
            name="ck_external_refresh_diagnostics_category_safe",
        ),
        CheckConstraint(
            "safe_reason_code IS NULL OR safe_reason_code ~ '^[a-z][a-z0-9_]{0,99}$'",
            name="ck_external_refresh_diagnostics_reason_safe",
        ),
        CheckConstraint(
            "correlation_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$'",
            name="ck_external_refresh_diagnostics_correlation_safe",
        ),
        CheckConstraint(
            "attempt_number > 0",
            name="ck_external_refresh_diagnostics_attempt_positive",
        ),
        CheckConstraint(
            "updated_at >= requested_at AND "
            "(started_at IS NULL OR started_at >= requested_at) AND "
            "(completed_at IS NULL OR "
            "(started_at IS NOT NULL AND completed_at >= started_at))",
            name="ck_external_refresh_diagnostics_timestamp_order",
        ),
        CheckConstraint(
            "(status = 'pending' AND completed_at IS NULL) OR "
            "(status IN ('completed', 'failed') AND completed_at IS NOT NULL)",
            name="ck_external_refresh_diagnostics_lifecycle",
        ),
        Index(
            "ix_external_refresh_diagnostics_snapshot",
            "organization_id", "snapshot_id", "requested_at",
        ),
    )


class ReportArtifact(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "report_artifacts"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    schema_version: Mapped[str | None] = mapped_column(String(32))
    sha256: Mapped[str | None] = mapped_column(String(64))
    object_key: Mapped[str | None] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_attempt_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    failure_category: Mapped[str | None] = mapped_column(String(100))
    __table_args__ = (
        UniqueConstraint("snapshot_id", "artifact_type", name="uq_report_artifacts_snapshot_type"),
        ForeignKeyConstraint(
            ["snapshot_id", "organization_id"], ["report_snapshots.id", "report_snapshots.organization_id"],
            name="fk_report_artifacts_snapshot_organization",
        ),
        CheckConstraint(_allowed("artifact_type", ARTIFACT_TYPES), name="ck_report_artifacts_type"),
        CheckConstraint(_allowed("status", ARTIFACT_STATUSES), name="ck_report_artifacts_status"),
        CheckConstraint("sha256 IS NULL OR char_length(sha256) = 64", name="ck_report_artifacts_sha256_length"),
        CheckConstraint(
            "attempt_count >= 0 AND attempt_count <= 10",
            name="ck_report_artifacts_attempt_count",
        ),
    )


class FailureEvidence(UUIDPrimaryKey, Timestamped, Base):
    __tablename__ = "failure_evidence"
    organization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    compressed_html: Mapped[bytes | None] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    section: Mapped[str] = mapped_column(String(50), nullable=False, default="unknown", server_default="unknown")
    source_url: Mapped[str | None] = mapped_column(Text)
    failure_category: Mapped[str] = mapped_column(String(100), nullable=False, default="unknown", server_default="unknown")
    collected_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[object] = mapped_column(DateTime(timezone=True), nullable=False)
    purged_at: Mapped[object | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "organization_id"], ["report_jobs.id", "report_jobs.organization_id"],
            name="fk_failure_evidence_job_organization",
        ),
        CheckConstraint("char_length(sha256) = 64", name="ck_failure_evidence_sha256_length"),
        CheckConstraint("purged_at IS NULL OR compressed_html IS NULL", name="ck_failure_evidence_purged_payload"),
        CheckConstraint(
            "expires_at > collected_at "
            "AND expires_at <= collected_at + INTERVAL '28 days'",
            name="ck_failure_evidence_retention_window",
        ),
    )


class WorkbookObject(Base):
    """Private workbook bytes for deployments with PostgreSQL storage."""

    __tablename__ = "workbook_objects"
    storage_key: Mapped[str] = mapped_column(Text, primary_key=True)
    payload: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)


class ProductUsageEvent(UUIDPrimaryKey, Base):
    """Minimal aggregate-only event ledger; never stores fallback identity data."""

    __tablename__ = "product_usage_events"
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    event_key: Mapped[str] = mapped_column(String(200), nullable=False)
    occurred_at: Mapped[object] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    actor_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("accounts.id", name="fk_product_usage_events_actor")
    )
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "organizations.id",
            name="fk_product_usage_events_organization",
        )
    )
    __table_args__ = (
        UniqueConstraint(
            "event_type",
            "event_key",
            name="uq_product_usage_events_type_key",
        ),
        CheckConstraint(
            _allowed(
                "event_type",
                ("authenticated_use", "workbook_download_served"),
            ),
            name="ck_product_usage_events_type",
        ),
        CheckConstraint(
            "(actor_account_id IS NULL) = (organization_id IS NULL)",
            name="ck_product_usage_events_actor_scope",
        ),
        CheckConstraint(
            "event_type <> 'authenticated_use' "
            "OR (actor_account_id IS NOT NULL AND organization_id IS NOT NULL)",
            name="ck_product_usage_events_authenticated_scope",
        ),
        ForeignKeyConstraint(
            ["actor_account_id", "organization_id"],
            ["organization_memberships.account_id", "organization_memberships.organization_id"],
            name="fk_product_usage_events_actor_membership",
        ),
        Index("ix_product_usage_events_occurred_at", "occurred_at"),
        Index(
            "ix_product_usage_events_organization_occurred_at",
            "organization_id",
            "occurred_at",
        ),
    )


class EvidencePurgeState(Base):
    __tablename__ = "evidence_purge_state"
    singleton_key: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        default=1,
        server_default="1",
    )
    last_success_at: Mapped[object] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    last_purged_count: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    __table_args__ = (
        CheckConstraint(
            "singleton_key = 1",
            name="ck_evidence_purge_state_singleton",
        ),
        CheckConstraint(
            "last_purged_count >= 0",
            name="ck_evidence_purge_state_count_nonnegative",
        ),
    )
