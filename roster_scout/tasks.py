"""Opaque job-ID-plus-generation Celery entry point."""

import os
import uuid
from functools import lru_cache
import logging

from .artifacts import (
    artifact_store_from_environ,
    build_claimed_snapshot_artifact,
    claim_artifact_build,
    ensure_snapshot_workbook_artifact,
)
from .celery_app import celery_app
from .database import create_session_factory, get_engine
from .jobs import (
    DeterministicJobError,
    RetryableJobError,
    _validated_generation,
    collect_ncaa_sections,
    run_report_job,
)
from .enums import PEAR_COLLECTION_CONTRACTS, PEAR_DETAILED_CONTRACT
from .hosted_jobs import hosted_jobs_enabled, publish_work
from .models import ReportJob, ReportSnapshot
from .pearatings_reports import collect_pearatings_sections
from .pearatings_source import pearatings_enabled
from .power_bi import PowerBIClient, PowerBIFailure
from .power_bi_refresh import ensure_dashboard_refresh


logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _session_factory():
    return create_session_factory(get_engine())


@lru_cache(maxsize=1)
def _artifact_store():
    return artifact_store_from_environ(
        required=hosted_jobs_enabled() or bool(os.environ.get("FLY_APP_NAME")),
        session_factory=_session_factory() if hosted_jobs_enabled() else None,
    )


@lru_cache(maxsize=1)
def _power_bi_client():
    return PowerBIClient.from_environ()


def _ensure_artifact_id(snapshot_id):
    snapshot_id = uuid.UUID(str(snapshot_id))
    with _session_factory().begin() as session:
        snapshot = session.get(ReportSnapshot, snapshot_id)
        if snapshot is None:
            return None
        artifact = ensure_snapshot_workbook_artifact(session, snapshot)
        return artifact.id


def collect_report_sections(job_id, *, cached_sections=frozenset()):
    """Route a durable job using its persisted source contract."""
    session_factory = _session_factory()
    job_uuid = uuid.UUID(str(job_id))
    with session_factory() as session:
        job = session.get(ReportJob, job_uuid)
        if job is None or job.result_snapshot_id is None:
            raise DeterministicJobError("schema_validation")
        contract = session.get(ReportSnapshot, job.result_snapshot_id).collection_contract_version
    if contract in PEAR_COLLECTION_CONTRACTS:
        return collect_pearatings_sections(session_factory, job_uuid)
    if hosted_jobs_enabled():
        raise DeterministicJobError("source_unavailable")
    return collect_ncaa_sections(session_factory, job_uuid, cached_sections=cached_sections)


@celery_app.task(
    name="roster_scout.build_report_job",
    ignore_result=True,
)
def build_report_job(job_id, generation):
    normalized_job_id = str(uuid.UUID(str(job_id)))
    generation = _validated_generation(generation)
    try:
        snapshot = run_report_job(
            _session_factory(),
            normalized_job_id,
            generation,
            collector=collect_report_sections,
            use_pearatings=pearatings_enabled(),
        )
    except RetryableJobError:
        return "retry_scheduled"
    except DeterministicJobError:
        raise
    if hasattr(snapshot, "id"):
        artifact_id = _ensure_artifact_id(snapshot.id)
        store = _artifact_store()
        if artifact_id is not None and store is not None:
            attempt = claim_artifact_build(_session_factory(), artifact_id)
            if attempt is not None:
                build_claimed_snapshot_artifact(
                    _session_factory(), artifact_id, attempt, store=store
                )
        provider = _power_bi_client()
        if (
            snapshot.collection_contract_version in {"phase3-detailed-v1", PEAR_DETAILED_CONTRACT}
            and provider.configured
            and provider.settings.mode == "live"
        ):
            try:
                ensure_dashboard_refresh(
                    _session_factory(),
                    provider,
                    organization_id=snapshot.organization_id,
                    report_id=snapshot.report_id,
                    snapshot_id=snapshot.id,
                )
            except (PowerBIFailure, RuntimeError, ValueError):
                logger.warning("power_bi_refresh_start_failed")
    return str(snapshot.id) if hasattr(snapshot, "id") else snapshot


@celery_app.task(
    name="roster_scout.build_snapshot_artifact",
    ignore_result=True,
)
def build_snapshot_artifact(artifact_id, attempt):
    normalized_artifact_id = str(uuid.UUID(str(artifact_id)))
    normalized_attempt = int(attempt)
    if normalized_attempt < 1 or normalized_attempt > 10:
        raise ValueError("artifact attempt must be from 1 to 10")
    store = _artifact_store()
    if store is None:
        return "unconfigured"
    return build_claimed_snapshot_artifact(
        _session_factory(),
        normalized_artifact_id,
        normalized_attempt,
        store=store,
    )


def dispatch_report_job(job_id, generation):
    """Publish one registered task carrying an opaque UUID and generation."""
    normalized_job_id = str(uuid.UUID(str(job_id)))
    normalized_generation = _validated_generation(generation)
    if hosted_jobs_enabled():
        return publish_work("report", normalized_job_id, normalized_generation)
    return build_report_job.apply_async(
        args=(normalized_job_id, normalized_generation)
    )


def dispatch_snapshot_artifact(artifact_id, attempt):
    normalized_artifact_id = str(uuid.UUID(str(artifact_id)))
    normalized_attempt = int(attempt)
    if normalized_attempt < 1 or normalized_attempt > 10:
        raise ValueError("artifact attempt must be from 1 to 10")
    if hosted_jobs_enabled():
        return publish_work("artifact", normalized_artifact_id, normalized_attempt)
    return build_snapshot_artifact.apply_async(
        args=(normalized_artifact_id, normalized_attempt)
    )
