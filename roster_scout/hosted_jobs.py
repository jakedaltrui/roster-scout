"""Run durable report jobs on demand through the free QStash queue."""

import hmac
import os
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests
from flask import current_app, request
from sqlalchemy import select

from .artifacts import dispatch_pending_artifacts
from .evidence import purge_expired_evidence
from .jobs import (
    DeterministicJobError,
    _validated_generation,
    drain_report_dispatch_outbox,
    reconcile_stale_report_jobs,
)
from .models import ReportJob


WORKER_PATH = "/internal/report-worker"
MAINTENANCE_PATH = "/internal/report-maintenance"


def hosted_jobs_enabled():
    return os.environ.get("ROSTER_SCOUT_JOB_BACKEND") == "qstash"


def _worker_authorized():
    token = os.environ.get("ROSTER_SCOUT_WORKER_TOKEN", "")
    authorization = request.headers.get("Authorization", "")
    return bool(
        token and authorization.isascii()
        and hmac.compare_digest(authorization, f"Bearer {token}")
    )


@dataclass(frozen=True)
class QueuedMessage:
    id: str


def _queue_post(operation, path, *, body, headers):
    origin = current_app.config["ROSTER_SCOUT_HOSTED_ORIGIN"]
    endpoint = os.environ.get("QSTASH_URL", "https://qstash.upstash.io").rstrip("/")
    host = urlsplit(endpoint)
    token = os.environ.get("QSTASH_TOKEN", "")
    worker_token = os.environ.get("ROSTER_SCOUT_WORKER_TOKEN", "")
    if (
        host.scheme != "https" or not host.hostname
        or not (host.hostname == "upstash.io" or host.hostname.endswith(".upstash.io"))
        or host.username or host.password or host.path or host.query or host.fragment
        or not origin or not token or not worker_token
    ):
        raise RuntimeError("hosted report queue configuration is unavailable")

    try:
        response = requests.post(
            f"{endpoint}/v2/{operation}/{origin}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Upstash-Forward-Authorization": f"Bearer {worker_token}",
                "Upstash-Retries": "2",
                "Upstash-Timeout": "290s",
                **headers,
            },
            json=body,
            timeout=8,
            allow_redirects=False,
        )
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("hosted report queue request failed") from None


def publish_work(kind, identifier, attempt):
    """Publish only the opaque ID and generation used by the durable outbox."""
    receipt = _queue_post(
        "publish", WORKER_PATH,
        body={"kind": kind, "id": identifier, "attempt": attempt},
        headers={
            "Upstash-Flow-Control-Key": "roster-scout-report-worker",
            "Upstash-Flow-Control-Value": "parallelism=1",
        },
    )
    message_id = receipt.get("messageId") if isinstance(receipt, dict) else None
    if not isinstance(message_id, str) or not message_id:
        raise RuntimeError("hosted report queue response has no message ID")
    return QueuedMessage(message_id)


def _ensure_maintenance_schedule():
    receipt = _queue_post(
        "schedules", MAINTENANCE_PATH,
        body={},
        headers={
            "Upstash-Method": "POST",
            "Upstash-Cron": "*/30 * * * *",
            "Upstash-Schedule-Id": "roster-scout-maintenance",
        },
    )
    if not isinstance(receipt, dict) or receipt.get("scheduleId") != "roster-scout-maintenance":
        raise RuntimeError("hosted report maintenance schedule was not verified")


def register_hosted_jobs(app, *, session_factory):
    if not hosted_jobs_enabled():
        return

    from .tasks import (
        build_report_job,
        build_snapshot_artifact,
        dispatch_report_job,
        dispatch_snapshot_artifact,
    )

    @app.post(WORKER_PATH)
    def hosted_report_worker():
        if not _worker_authorized():
            return "", 404
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return "", 400
        try:
            identifier = str(uuid.UUID(body["id"]))
            kind = body["kind"]
            attempt = _validated_generation(body["attempt"])
        except (AttributeError, KeyError, TypeError, ValueError):
            return "", 400

        if kind == "artifact" and attempt <= 10:
            build_snapshot_artifact.run(identifier, attempt)
        elif kind == "report":
            try:
                build_report_job.run(identifier, attempt)
            except DeterministicJobError:
                current_app.logger.warning("hosted_report_job_failed")
                return "", 204
            sessions = session_factory()
            with sessions() as session:
                job = session.get(ReportJob, uuid.UUID(identifier))
                successor_id = session.scalar(
                    select(ReportJob.id).where(
                        ReportJob.report_id == job.report_id,
                        ReportJob.idempotency_key == f"detailed:{identifier}",
                    )
                ) if job is not None else None
            if successor_id is not None:
                drain_report_dispatch_outbox(
                    sessions, dispatch=dispatch_report_job, limit=1, job_id=successor_id
                )
        else:
            return "", 400
        return "", 204

    @app.post(MAINTENANCE_PATH)
    def hosted_report_maintenance():
        if not _worker_authorized():
            return "", 404
        if request.headers.get("X-Configure-Schedule") == "1":
            _ensure_maintenance_schedule()
        sessions = session_factory()
        reconcile_stale_report_jobs(sessions)
        drain_report_dispatch_outbox(sessions, dispatch=dispatch_report_job, limit=10)
        dispatch_pending_artifacts(sessions, dispatch=dispatch_snapshot_artifact, limit=10)
        result = purge_expired_evidence(sessions)
        return "", 204 if result.complete else 503
