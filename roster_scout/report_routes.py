"""Protected, active-organization report-library routes."""

from __future__ import annotations

from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
import uuid
from datetime import timedelta

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from roster_scraper import NcaaError, list_ncaa_teams

from .audit import append_security_audit_event
from .authorization import record_scoped_not_found
from .jobs import drain_report_dispatch_outbox
from .google_sheets import GoogleSheetsFailure, GoogleSheetsOAuthClient
from .institution_registry import identity_for_verified_email
from .native_dashboard import NativeDashboardNotFound, load_native_dashboard
from .models import (
    Account,
    ExternalRefreshDiagnostic,
    Organization,
    ReportSnapshot,
)
from .power_bi import PowerBIClient, PowerBIFailure
from .power_bi_refresh import reconcile_dashboard_refresh
from .player_detail import (
    PLAYER_DETAIL_VIEWS,
    PlayerDetailFailure,
    load_snapshot_player_detail,
)
from .reports import (
    CanonicalReportRequest,
    ReportAcceptanceFailure,
    ReportLibraryFailure,
    accept_authorized_report_refresh,
    accept_authorized_report_request,
    accept_authorized_report_retry,
    load_report_detail,
    load_report_library,
    load_report_status,
    resolve_authorized_artifact,
)
from .tasks import dispatch_report_job
from .workbooks import workbook_download_name


report_blueprint = Blueprint("reports", __name__)
_DIVISIONS = frozenset({"d1", "d2", "d3"})
_SELECTOR_ERROR = "Choose an NCAA team from the list."
_SERVICE_ERROR = "We couldn’t accept the report request. Try again."
_ARTIFACT_ERROR = "The saved workbook is temporarily unavailable. Try again."
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_GOOGLE_STATE_SALT = "roster-scout-google-sheets-v1"
_GOOGLE_STATE_MAX_AGE_SECONDS = 10 * 60


def _unconfigured_artifact_reader(_object_key):
    raise RuntimeError("artifact reader is not configured")


def _session_factory():
    configured = current_app.extensions["roster_scout_report_session_factory"]
    return configured if hasattr(configured, "begin") else configured()


def _google_sheets_client():
    return current_app.extensions["roster_scout_google_sheets_oauth"]


def _power_bi_client():
    return current_app.extensions["roster_scout_power_bi"]


def _dashboard_state(session, context, report_id, snapshot_id):
    provider = _power_bi_client()
    if provider.settings.mode == "fake":
        return "ready"
    if not provider.configured:
        return "disabled"
    diagnostic = session.scalar(
        select(ExternalRefreshDiagnostic)
        .where(
            ExternalRefreshDiagnostic.organization_id == context.organization_id,
            ExternalRefreshDiagnostic.report_id == report_id,
            ExternalRefreshDiagnostic.snapshot_id == snapshot_id,
            ExternalRefreshDiagnostic.provider == "power_bi",
        )
        .order_by(ExternalRefreshDiagnostic.attempt_number.desc())
        .limit(1)
    )
    if diagnostic is None or diagnostic.status == "pending":
        return "pending"
    return "ready" if diagnostic.status == "completed" else "failed"


def _google_state_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt=_GOOGLE_STATE_SALT)


def _load_artifact_payload(artifact):
    payload = current_app.extensions["roster_scout_artifact_reader"](
        artifact.object_key
    )
    if (
        not isinstance(payload, bytes)
        or not payload
        or len(payload) > _MAX_ARTIFACT_BYTES
        or not compare_digest(sha256(payload).hexdigest(), artifact.sha256)
    ):
        raise RuntimeError("stored artifact failed integrity validation")
    return payload


def _record_not_found(context, *, target_type, target_id=None):
    """Best-effort append of one fixed denial without changing its response."""
    try:
        with _session_factory().begin() as session:
            record_scoped_not_found(
                session,
                context=context,
                target_type=target_type,
                target_id=target_id,
            )
    except (SQLAlchemyError, RuntimeError, ValueError):
        current_app.logger.warning("authorization_denial_audit_failed")


def _html_not_found(context, *, target_type, target_id=None):
    _record_not_found(
        context,
        target_type=target_type,
        target_id=target_id,
    )
    return render_template(
        "invitation_outcome.html",
        outcome="not_found",
        organization_name=None,
        current_role=context.role,
        account_email=None,
    ), 404


def _json_not_found(context, *, target_type, target_id=None):
    _record_not_found(
        context,
        target_type=target_type,
        target_id=target_id,
    )
    return jsonify(error="not_found"), 404


def _page_number(parameter="page"):
    value = request.args.get(parameter, "1")
    if not value.isascii() or not value.isdigit() or len(value) > 5:
        raise ReportLibraryFailure("not_found")
    page = int(value)
    if page < 1:
        raise ReportLibraryFailure("not_found")
    return page


def _catalog_logo_urls(reports):
    """Return official catalog logos for visible reports without blocking the library."""
    wanted_by_division = {}
    for report in reports:
        division = str(report.division or "").lower()
        source_team_id = str(report.source_team_id or "")
        if division in _DIVISIONS and source_team_id.isascii() and source_team_id.isdigit():
            wanted_by_division.setdefault(division, set()).add(source_team_id)

    logo_urls = {}
    for division, wanted_team_ids in wanted_by_division.items():
        try:
            catalog = list_ncaa_teams(division)
        except (NcaaError, RuntimeError, ValueError, TypeError):
            continue
        for team in catalog:
            source_team_id = str(team.get("team_id") or team.get("season_team_id") or "")
            logo_url = str(team.get("logo_url") or "").strip()
            if (
                source_team_id in wanted_team_ids
                and (
                    logo_url.startswith("https://www.ncaa.com/")
                    or logo_url.startswith("/static/logos/")
                    or logo_url.startswith("/api/team-logo/")
                )
            ):
                logo_urls[source_team_id] = logo_url
    return logo_urls


def _render_report_detail(*, report_detail, **context):
    team_logo_url = None
    if report_detail is not None:
        team_logo_url = url_for(
            "team_logo", team_id=report_detail.source_team_id,
            division=report_detail.division.lower(), season=report_detail.season_year,
        )
    return render_template(
        "report_detail.html", report_detail=report_detail, team_logo_url=team_logo_url,
        **context,
    )


def _shell_context(session, authorization_context):
    organization = session.scalar(
        select(Organization).where(
            Organization.id == authorization_context.organization_id
        )
    )
    account = session.scalar(
        select(Account).where(Account.id == authorization_context.account_id)
    )
    if organization is None:
        raise ReportLibraryFailure("not_found")
    account_email = account.normalized_email if account else None
    institution = identity_for_verified_email(account_email)
    return {
        "organization_name": (
            institution.school_name if institution is not None else organization.name
        ),
        "current_role": authorization_context.role,
        "account_email": account_email,
        "account_school_name": (
            institution.school_name if institution is not None else None
        ),
        "account_logo_url": (
            institution.logo_url if institution is not None else None
        ),
    }


def _canonical_action_id(value):
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError("invalid action")
    parsed = uuid.UUID(value)
    if str(parsed) != value:
        raise ValueError("invalid action")
    return value


def resolve_catalog_report_request(
    division,
    season_team_id,
    submitted_name=None,
    submitted_team_id=None,
):
    if (
        division not in _DIVISIONS
        or not season_team_id.isascii()
        or not season_team_id.isdigit()
        or len(season_team_id) > 100
        or (submitted_name is not None and (
            not submitted_name or len(submitted_name) > 200
        ))
    ):
        raise ValueError("invalid selector")

    matches = [
        team for team in list_ncaa_teams(division)
        if team.get("division") == division
        and str(team.get("season_team_id") or "") == season_team_id
    ]
    if len(matches) != 1:
        raise ValueError("invalid selector")
    team = matches[0]
    canonical_name = str(team.get("display_name") or team.get("name") or "").strip()
    accepted_names = {canonical_name, team.get("legacy_display_name")}
    if not canonical_name or (submitted_name is not None and submitted_name not in accepted_names):
        raise ValueError("invalid selector")

    year = team.get("year")
    if (
        not isinstance(year, int)
        or isinstance(year, bool)
        or not 1900 <= year <= 2200
    ):
        raise ValueError("invalid selector")
    source_team_id = str(team.get("team_id") or season_team_id)
    if submitted_team_id is not None and submitted_team_id != source_team_id:
        raise ValueError("invalid selector")
    return CanonicalReportRequest(
        source_team_id=source_team_id,
        team_name=canonical_name,
        source_season_id=str(year),
        season_year=year,
        source_season_team_id=season_team_id,
        division=division,
    )


def _selected_catalog_team():
    fallback = (request.form.get("fallback_team") or "").strip()
    if fallback:
        parts = fallback.split(":", 1)
        if len(parts) != 2:
            raise ValueError("invalid selector")
        return resolve_catalog_report_request(parts[0].lower(), parts[1])
    return resolve_catalog_report_request(
        (request.form.get("division") or "").strip().lower(),
        (request.form.get("season_team_id") or "").strip(),
        (request.form.get("team_name") or "").strip(),
    )


def _create_report_json_error(error, status):
    """Return the bounded async-create error contract when JSON is requested."""
    if request.accept_mimetypes.best == "application/json":
        return jsonify(error=error), status
    return None


def _fallback_catalog():
    teams = []
    for division in ("d1", "d2", "d3"):
        for team in list_ncaa_teams(division):
            season_team_id = str(team.get("season_team_id") or "")
            name = str(team.get("display_name") or team.get("name") or "").strip()
            if (
                team.get("division") == division
                and season_team_id.isascii()
                and season_team_id.isdigit()
                and name
            ):
                teams.append({
                    "value": f"{division}:{season_team_id}",
                    "division": division.upper(),
                    "name": name,
                })
    return tuple(sorted(teams, key=lambda item: (item["division"], item["name"])))


def _render_create_report(
    *,
    shell,
    status=200,
    error=None,
    selected_division="d1",
    team_name="",
    season_team_id="",
    idempotency_key=None,
    fallback_mode=False,
):
    fallback_teams = ()
    fallback_error = False
    if fallback_mode:
        try:
            fallback_teams = _fallback_catalog()
        except (NcaaError, RuntimeError, ValueError, TypeError):
            fallback_error = True
    return render_template(
        "report_new.html",
        **shell,
        error=error,
        selected_division=(
            selected_division if selected_division in _DIVISIONS else "d1"
        ),
        team_name=team_name[:200],
        season_team_id=season_team_id[:100],
        idempotency_key=idempotency_key or str(uuid.uuid4()),
        fallback_mode=fallback_mode,
        fallback_teams=fallback_teams,
        fallback_error=fallback_error,
    ), status


@report_blueprint.get("/reports")
def library():
    """Render the active organization's shared, persistent report library."""
    context = g.authorization_context
    try:
        page_number = _page_number()
        with _session_factory().begin() as session:
            shell = _shell_context(session, context)
            library_page = load_report_library(
                session,
                context.organization_id,
                page=page_number,
            )
    except ReportLibraryFailure:
        return render_template(
            "invitation_outcome.html",
            outcome="not_found",
            organization_name=None,
            current_role=context.role,
            account_email=None,
        ), 404
    except (SQLAlchemyError, RuntimeError):
        return render_template(
            "report_library.html",
            organization_name=None,
            current_role=context.role,
            account_email=None,
            library_page=None,
            logo_urls={},
            load_error=True,
        ), 503
    logo_urls = _catalog_logo_urls(library_page.items)
    return render_template(
        "report_library.html",
        **shell,
        library_page=library_page,
        logo_urls=logo_urls,
        load_error=False,
    )


@report_blueprint.get("/reports/<uuid:report_id>")
def detail(report_id):
    """Render one tenant-scoped report with the saved snapshot kept primary."""
    context = g.authorization_context
    try:
        history_page = _page_number("history_page")
        with _session_factory().begin() as session:
            shell = _shell_context(session, context)
            report_detail = load_report_detail(
                session,
                context.organization_id,
                report_id,
                history_page=history_page,
            )
            if report_detail.latest_snapshot is not None:
                try:
                    dashboard_data = load_native_dashboard(
                        session,
                        organization_id=context.organization_id,
                        report_id=report_id,
                        snapshot_id=report_detail.latest_snapshot.id,
                    )
                except NativeDashboardNotFound:
                    dashboard_data = None
                append_security_audit_event(
                    session,
                    actor_account_id=context.account_id,
                    organization_id=context.organization_id,
                    target_type="snapshot",
                    target_id=report_detail.latest_snapshot.id,
                    action="snapshot.access",
                    outcome="allowed",
                    reason="snapshot_opened",
                )
            else:
                dashboard_data = None
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="report",
            target_id=report_id,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        return _render_report_detail(
            organization_name=None,
            current_role=context.role,
            account_email=None,
            report_detail=None,
            dashboard_data=None,
            load_error=True,
        ), 503
    return _render_report_detail(
        **shell,
        report_detail=report_detail,
        dashboard_data=dashboard_data,
        load_error=False,
        retry_action_id=str(uuid.uuid4()),
        google_sheets_oauth_configured=_google_sheets_client().configured,
    )


@report_blueprint.get(
    "/reports/<uuid:report_id>/snapshots/<uuid:snapshot_id>/embed"
)
def snapshot_embed_configuration(report_id, snapshot_id):
    """Issue one exact, short-lived embed token after tenant reauthorization."""
    context = g.authorization_context
    try:
        with _session_factory().begin() as session:
            snapshot = session.scalar(
                select(ReportSnapshot).where(
                    ReportSnapshot.id == snapshot_id,
                    ReportSnapshot.report_id == report_id,
                    ReportSnapshot.organization_id == context.organization_id,
                    ReportSnapshot.status.in_(("ready", "partial")),
                    ReportSnapshot.published_at.is_not(None),
                )
            )
            if snapshot is None:
                raise ReportLibraryFailure("not_found")
            state = _dashboard_state(
                session, context, report_id, snapshot_id
            )
            if state not in {"ready"}:
                status = 409 if state in {"pending", "failed"} else 503
                return jsonify(error=f"dashboard_{state}"), status
            configuration = _power_bi_client().generate_embed_configuration(
                account_id=context.account_id,
                organization_id=context.organization_id,
                snapshot_id=snapshot_id,
            )
            append_security_audit_event(
                session,
                actor_account_id=context.account_id,
                organization_id=context.organization_id,
                target_type="dashboard",
                target_id=snapshot_id,
                action="dashboard.embed_token",
                outcome="allowed",
                reason="authorized",
            )
    except ReportLibraryFailure:
        return _json_not_found(
            context,
            target_type="dashboard",
            target_id=snapshot_id,
        )
    except PowerBIFailure as failure:
        current_app.logger.warning("power_bi_embed_failed category=%s", failure.category)
        return jsonify(error="dashboard_unavailable"), 503
    except (SQLAlchemyError, RuntimeError, ValueError):
        current_app.logger.warning("power_bi_embed_failed category=report_service")
        return jsonify(error="dashboard_unavailable"), 503
    response = jsonify(configuration.as_dict())
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@report_blueprint.get(
    "/reports/<uuid:report_id>/snapshots/<uuid:snapshot_id>/dashboard-status"
)
def snapshot_dashboard_status(report_id, snapshot_id):
    """Return one tenant-scoped semantic refresh state without workbook coupling."""
    context = g.authorization_context
    provider = _power_bi_client()
    try:
        with _session_factory().begin() as session:
            snapshot = session.scalar(select(ReportSnapshot.id).where(
                ReportSnapshot.id == snapshot_id,
                ReportSnapshot.report_id == report_id,
                ReportSnapshot.organization_id == context.organization_id,
                ReportSnapshot.status.in_(("ready", "partial")),
                ReportSnapshot.published_at.is_not(None),
            ))
            if snapshot is None:
                raise ReportLibraryFailure("not_found")
        if provider.settings.mode == "fake":
            state = "ready"
        elif not provider.configured:
            state = "disabled"
        else:
            refresh = reconcile_dashboard_refresh(
                _session_factory(),
                provider,
                organization_id=context.organization_id,
                report_id=report_id,
                snapshot_id=snapshot_id,
            )
            state = "ready" if refresh.status == "completed" else refresh.status
    except ReportLibraryFailure:
        return _json_not_found(
            context, target_type="dashboard", target_id=snapshot_id
        )
    except (PowerBIFailure, SQLAlchemyError, RuntimeError, ValueError) as failure:
        category = failure.category if isinstance(failure, PowerBIFailure) else "report_service"
        current_app.logger.warning("power_bi_status_failed category=%s", category)
        return jsonify(error="dashboard_unavailable"), 503
    response = jsonify(status=state)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@report_blueprint.route(
    "/reports/<uuid:report_id>/refresh", methods=("GET", "POST")
)
def refresh_report(report_id):
    """Confirm and atomically accept one explicit tenant-scoped refresh."""
    context = g.authorization_context
    submitted_action_id = (request.form.get("idempotency_key") or "").strip()
    try:
        with _session_factory().begin() as session:
            shell = _shell_context(session, context)
            report_detail = load_report_detail(
                session,
                context.organization_id,
                report_id,
            )
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="report",
            target_id=report_id,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        return _render_report_detail(
            organization_name=None,
            current_role=context.role,
            account_email=None,
            report_detail=None,
            load_error=True,
        ), 503

    if report_detail.active_build is not None:
        return redirect(f"/reports/{report_id}?notice=active", code=303)
    if request.method == "GET":
        return _render_report_detail(
            **shell,
            report_detail=report_detail,
            load_error=False,
            refresh_confirmation=True,
            refresh_action_id=str(uuid.uuid4()),
        )

    try:
        action_id = _canonical_action_id(submitted_action_id)
    except (ValueError, TypeError, AttributeError):
        return _render_report_detail(
            **shell,
            report_detail=report_detail,
            load_error=False,
            refresh_confirmation=True,
            refresh_action_id=str(uuid.uuid4()),
            refresh_error=_SERVICE_ERROR,
        ), 400

    try:
        with _session_factory().begin() as session:
            accepted = accept_authorized_report_refresh(
                session,
                actor_account_id=context.account_id,
                organization_id=context.organization_id,
                report_id=report_id,
                idempotency_key=action_id,
            )
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="report",
            target_id=report_id,
        )
    except ReportAcceptanceFailure:
        return _html_not_found(
            context,
            target_type="report",
            target_id=report_id,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        return _render_report_detail(
            **shell,
            report_detail=report_detail,
            load_error=False,
            refresh_confirmation=True,
            refresh_action_id=action_id,
            refresh_error=_SERVICE_ERROR,
        ), 503

    try:
        drain_report_dispatch_outbox(
            _session_factory(),
            dispatch=current_app.extensions["roster_scout_report_dispatch"],
            limit=1,
            failure_backoff=timedelta(0),
            job_id=accepted.job_id,
        )
    except (SQLAlchemyError, RuntimeError):
        current_app.logger.warning(
            "Report dispatch remains queued after refresh acceptance."
        )
    notice = "refresh_started" if accepted.created_job else "active"
    return redirect(f"/reports/{accepted.report_id}?notice={notice}", code=303)


@report_blueprint.post(
    "/reports/<uuid:report_id>/builds/<uuid:failed_job_id>/retry"
)
def retry_report(report_id, failed_job_id):
    """Accept one new attempt while preserving the selected failed attempt."""
    context = g.authorization_context
    submitted_action_id = (request.form.get("idempotency_key") or "").strip()
    try:
        with _session_factory().begin() as session:
            shell = _shell_context(session, context)
            report_detail = load_report_detail(
                session,
                context.organization_id,
                report_id,
            )
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="report",
            target_id=report_id,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        return _render_report_detail(
            organization_name=None,
            current_role=context.role,
            account_email=None,
            report_detail=None,
            load_error=True,
        ), 503

    try:
        action_id = _canonical_action_id(submitted_action_id)
    except (ValueError, TypeError, AttributeError):
        return _render_report_detail(
            **shell,
            report_detail=report_detail,
            load_error=False,
            retry_error=_SERVICE_ERROR,
            retry_action_id=str(uuid.uuid4()),
        ), 400

    try:
        with _session_factory().begin() as session:
            accepted = accept_authorized_report_retry(
                session,
                actor_account_id=context.account_id,
                organization_id=context.organization_id,
                report_id=report_id,
                failed_job_id=failed_job_id,
                idempotency_key=action_id,
            )
    except (ReportLibraryFailure, ReportAcceptanceFailure):
        return _html_not_found(
            context,
            target_type="job",
            target_id=failed_job_id,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        return _render_report_detail(
            **shell,
            report_detail=report_detail,
            load_error=False,
            retry_error=_SERVICE_ERROR,
            retry_action_id=action_id,
        ), 503

    try:
        drain_report_dispatch_outbox(
            _session_factory(),
            dispatch=current_app.extensions["roster_scout_report_dispatch"],
            limit=1,
            failure_backoff=timedelta(0),
            job_id=accepted.job_id,
        )
    except (SQLAlchemyError, RuntimeError):
        current_app.logger.warning(
            "Report dispatch remains queued after retry acceptance."
        )
    notice = "retry_started" if accepted.created_job else "active"
    return redirect(f"/reports/{accepted.report_id}?notice={notice}", code=303)


@report_blueprint.post(
    "/reports/<uuid:report_id>/snapshots/<uuid:snapshot_id>"
    "/artifacts/<uuid:artifact_id>/download"
)
def download_snapshot_artifact(report_id, snapshot_id, artifact_id):
    """Prepare and stream only one exact, already-stored historical workbook."""
    context = g.authorization_context
    try:
        with _session_factory().begin() as session:
            artifact = resolve_authorized_artifact(
                session,
                organization_id=context.organization_id,
                report_id=report_id,
                snapshot_id=snapshot_id,
                artifact_id=artifact_id,
            )

        # Object storage and hashing are deliberately outside a database
        # transaction so a slow reader cannot occupy a pooled connection.
        payload = _load_artifact_payload(artifact)
        download_event_id = str(uuid.uuid4())
        proof = current_app.extensions[
            "roster_scout_download_ack_proof_issuer"
        ](
            download_event_id,
            account_id=context.account_id,
            organization_id=context.organization_id,
            report_id=report_id,
            snapshot_id=snapshot_id,
            artifact_id=artifact.id,
        )
        if (
            not isinstance(proof, str)
            or not proof
            or len(proof) > 512
            or any(ord(character) < 32 for character in proof)
        ):
            raise RuntimeError("download acknowledgement proof is invalid")

        with _session_factory().begin() as session:
            current = resolve_authorized_artifact(
                session,
                organization_id=context.organization_id,
                report_id=report_id,
                snapshot_id=snapshot_id,
                artifact_id=artifact_id,
            )
            if current != artifact:
                raise ReportLibraryFailure("not_found")
            append_security_audit_event(
                session,
                actor_account_id=context.account_id,
                organization_id=context.organization_id,
                target_type="artifact",
                target_id=artifact.id,
                action="artifact.download",
                outcome="pending",
                reason="download_prepared",
            )
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="artifact",
            target_id=artifact_id,
        )
    except Exception:
        current_app.logger.warning(
            "artifact_download_unavailable reason=storage_or_report_service"
        )
        return jsonify(error="artifact_unavailable", message=_ARTIFACT_ERROR), 503

    response = send_file(
        BytesIO(payload),
        mimetype=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        as_attachment=True,
        download_name=workbook_download_name(artifact.report_name, generated_on=artifact.report_date),
        max_age=0,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Roster-Scout-Download-Event-ID"] = download_event_id
    response.headers["X-Roster-Scout-Download-Ack-Proof"] = proof
    return response


@report_blueprint.post(
    "/reports/<uuid:report_id>/snapshots/<uuid:snapshot_id>"
    "/artifacts/<uuid:artifact_id>/google-sheets"
)
def start_google_sheets_export(report_id, snapshot_id, artifact_id):
    """Authorize a least-privilege, one-time native Google Sheets copy."""
    context = g.authorization_context
    client = _google_sheets_client()
    if not client.configured:
        if request.accept_mimetypes.best == "application/json":
            return jsonify(error="google_setup_required"), 503
        return redirect(
            f"/reports/{report_id}?notice=google_setup_required",
            code=303,
        )
    try:
        with _session_factory().begin() as session:
            resolve_authorized_artifact(
                session,
                organization_id=context.organization_id,
                report_id=report_id,
                snapshot_id=snapshot_id,
                artifact_id=artifact_id,
            )
        state = _google_state_serializer().dumps(
            {
                "account_id": str(context.account_id),
                "organization_id": str(context.organization_id),
                "report_id": str(report_id),
                "snapshot_id": str(snapshot_id),
                "artifact_id": str(artifact_id),
                "nonce": str(uuid.uuid4()),
            }
        )
        authorization_url = client.authorization_url(state=state)
        if request.accept_mimetypes.best == "application/json":
            return jsonify(authorization_url=authorization_url)
        return redirect(authorization_url, code=303)
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="artifact",
            target_id=artifact_id,
        )
    except (GoogleSheetsFailure, RuntimeError, ValueError):
        current_app.logger.warning("google_sheets_authorization_unavailable")
        if request.accept_mimetypes.best == "application/json":
            return jsonify(error="google_failed"), 503
        return redirect(f"/reports/{report_id}?notice=google_failed", code=303)


@report_blueprint.get("/integrations/google/callback")
def google_sheets_callback():
    """Exchange one OAuth code, upload one exact artifact, then leave the callback."""
    context = g.authorization_context
    raw_state = request.args.get("state", "")
    try:
        state = _google_state_serializer().loads(
            raw_state,
            max_age=_GOOGLE_STATE_MAX_AGE_SECONDS,
        )
        if not isinstance(state, dict) or set(state) != {
            "account_id",
            "organization_id",
            "report_id",
            "snapshot_id",
            "artifact_id",
            "nonce",
        }:
            raise ValueError("invalid state")
        report_id = uuid.UUID(state["report_id"])
        snapshot_id = uuid.UUID(state["snapshot_id"])
        artifact_id = uuid.UUID(state["artifact_id"])
        if (
            state["account_id"] != str(context.account_id)
            or state["organization_id"] != str(context.organization_id)
            or str(uuid.UUID(state["nonce"])) != state["nonce"]
        ):
            raise ValueError("state context mismatch")
    except (BadData, TypeError, ValueError, KeyError, AttributeError):
        current_app.logger.warning("google_sheets_callback_invalid_state")
        return redirect("/reports?notice=google_failed", code=303)

    if request.args.get("error"):
        return redirect(f"/reports/{report_id}?notice=google_cancelled", code=303)
    code = request.args.get("code", "")
    try:
        with _session_factory().begin() as session:
            artifact = resolve_authorized_artifact(
                session,
                organization_id=context.organization_id,
                report_id=report_id,
                snapshot_id=snapshot_id,
                artifact_id=artifact_id,
            )
        payload = _load_artifact_payload(artifact)
        workbook_name = workbook_download_name(artifact.report_name, generated_on=artifact.report_date)
        access_token = _google_sheets_client().exchange_code(code)
        destination = _google_sheets_client().import_workbook(
            access_token=access_token,
            workbook_name=workbook_name,
            payload=payload,
        )
        with _session_factory().begin() as session:
            current = resolve_authorized_artifact(
                session,
                organization_id=context.organization_id,
                report_id=report_id,
                snapshot_id=snapshot_id,
                artifact_id=artifact_id,
            )
            if current != artifact:
                raise ReportLibraryFailure("not_found")
            append_security_audit_event(
                session,
                actor_account_id=context.account_id,
                organization_id=context.organization_id,
                target_type="artifact",
                target_id=artifact.id,
                action="artifact.download",
                outcome="succeeded",
                reason="google_sheets_exported",
            )
        return redirect(destination, code=303)
    except ReportLibraryFailure:
        return _html_not_found(
            context,
            target_type="artifact",
            target_id=artifact_id,
        )
    except (GoogleSheetsFailure, RuntimeError, ValueError, SQLAlchemyError) as exc:
        current_app.logger.warning(
            "google_sheets_export_failed category=%s",
            type(exc).__name__,
        )
        return redirect(f"/reports/{report_id}?notice=google_failed", code=303)


@report_blueprint.get("/reports/<uuid:report_id>/status")
def detail_status(report_id):
    """Return only a fixed, safe status view model for the active tenant."""
    context = g.authorization_context
    try:
        with _session_factory().begin() as session:
            status = load_report_status(
                session,
                context.organization_id,
                report_id,
                job_id=request.args.get("job_id"),
                prefer_current=request.args.get("prefer_current") == "1",
            )
    except (ReportLibraryFailure, ValueError):
        return _json_not_found(
            context,
            target_type="report",
            target_id=report_id,
        )
    except (SQLAlchemyError, RuntimeError):
        return jsonify(error="report_service_unavailable"), 503
    return jsonify(status.as_dict())


@report_blueprint.get(
    "/reports/<uuid:report_id>/snapshots/<uuid:snapshot_id>"
    "/players/<uuid:player_id>"
)
def snapshot_player_detail(report_id, snapshot_id, player_id):
    """Return one exact immutable snapshot/player projection for the active tenant."""
    context = g.authorization_context
    view = request.args.get("view", "all")
    if view not in PLAYER_DETAIL_VIEWS:
        return jsonify(error="invalid_view"), 400
    try:
        with _session_factory().begin() as session:
            detail = load_snapshot_player_detail(
                session,
                context.organization_id,
                report_id,
                snapshot_id,
                player_id,
                view,
            )
    except PlayerDetailFailure:
        return _json_not_found(
            context,
            target_type="snapshot",
            target_id=snapshot_id,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        current_app.logger.warning("player_detail_service_unavailable")
        return jsonify(error="player_detail_service_unavailable"), 503
    return jsonify(detail)


@report_blueprint.route("/reports/new", methods=("GET", "POST"))
def create_report():
    """Accept one exact, organization-scoped NCAA report request."""
    context = g.authorization_context
    selected_division = (request.form.get("division") or "d1").strip().lower()
    team_name = (request.form.get("team_name") or "").strip()
    season_team_id = (request.form.get("season_team_id") or "").strip()
    submitted_action_id = (request.form.get("idempotency_key") or "").strip()

    try:
        with _session_factory().begin() as session:
            shell = _shell_context(session, context)
    except (ReportLibraryFailure, SQLAlchemyError, RuntimeError):
        return render_template(
            "report_new.html",
            organization_name=None,
            current_role=context.role,
            account_email=None,
            error=_SERVICE_ERROR,
            selected_division="d1",
            team_name="",
            season_team_id="",
            idempotency_key=str(uuid.uuid4()),
        ), 503

    fallback_mode = request.args.get("nojs") == "1" or bool(
        request.form.get("fallback_team")
    )
    if request.method == "GET":
        return _render_create_report(shell=shell, fallback_mode=fallback_mode)

    try:
        action_id = _canonical_action_id(submitted_action_id)
        canonical_request = _selected_catalog_team()
    except (NcaaError, ValueError, TypeError):
        try:
            safe_action_id = _canonical_action_id(submitted_action_id)
        except (ValueError, TypeError, AttributeError):
            safe_action_id = str(uuid.uuid4())
        json_error = _create_report_json_error(_SELECTOR_ERROR, 400)
        if json_error is not None:
            return json_error
        return _render_create_report(
            shell=shell,
            status=400,
            error=_SELECTOR_ERROR,
            selected_division=selected_division,
            team_name=team_name,
            season_team_id="",
            idempotency_key=safe_action_id,
            fallback_mode=fallback_mode,
        )

    try:
        with _session_factory().begin() as session:
            accepted = accept_authorized_report_request(
                session,
                actor_account_id=context.account_id,
                organization_id=context.organization_id,
                request=canonical_request,
                idempotency_key=action_id,
            )
    except ReportAcceptanceFailure:
        json_error = _create_report_json_error(_SERVICE_ERROR, 403)
        if json_error is not None:
            return json_error
        return _render_create_report(
            shell=shell,
            status=403,
            error=_SERVICE_ERROR,
            selected_division=selected_division,
            team_name=team_name,
            season_team_id="",
            idempotency_key=action_id,
            fallback_mode=fallback_mode,
        )
    except (SQLAlchemyError, RuntimeError, ValueError):
        json_error = _create_report_json_error(_SERVICE_ERROR, 503)
        if json_error is not None:
            return json_error
        return _render_create_report(
            shell=shell,
            status=503,
            error=_SERVICE_ERROR,
            selected_division=selected_division,
            team_name=team_name,
            season_team_id="",
            idempotency_key=action_id,
            fallback_mode=fallback_mode,
        )

    try:
        drain_report_dispatch_outbox(
            _session_factory(),
            dispatch=current_app.extensions["roster_scout_report_dispatch"],
            limit=1,
            failure_backoff=timedelta(0),
            job_id=accepted.job_id,
        )
    except (SQLAlchemyError, RuntimeError):
        current_app.logger.warning(
            "Report dispatch remains queued after request acceptance."
        )
    destination = f"/reports/{accepted.report_id}"
    if not accepted.created_report:
        destination += "?notice=active"
    if request.accept_mimetypes.best == "application/json":
        return jsonify(
            report_url=destination,
            status_url=(
                f"/reports/{accepted.report_id}/status"
                f"?job_id={accepted.job_id}&prefer_current=1"
            ),
        ), 202
    return redirect(destination, code=303)


def register_report_routes(
    app,
    *,
    session_factory=None,
    issue_download_ack_proof=None,
    artifact_reader=None,
    google_sheets_client=None,
    power_bi_client=None,
):
    app.extensions["roster_scout_report_session_factory"] = (
        session_factory
        or app.extensions.get("roster_scout_auth_session_factory")
    )
    app.extensions.setdefault("roster_scout_report_dispatch", dispatch_report_job)
    if issue_download_ack_proof is not None:
        app.extensions["roster_scout_download_ack_proof_issuer"] = (
            issue_download_ack_proof
        )
    app.extensions.setdefault(
        "roster_scout_artifact_reader",
        artifact_reader or _unconfigured_artifact_reader,
    )
    app.extensions.setdefault(
        "roster_scout_google_sheets_oauth",
        google_sheets_client or GoogleSheetsOAuthClient.from_environ(),
    )
    app.extensions.setdefault(
        "roster_scout_power_bi",
        power_bi_client or PowerBIClient.from_environ(),
    )
    @app.context_processor
    def _google_sheets_template_context():
        return {
            "google_sheets_oauth_configured": app.extensions[
                "roster_scout_google_sheets_oauth"
            ].configured
        }

    app.register_blueprint(report_blueprint)
