import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from PIL import Image
from sqlalchemy import select

import app as app_module
from roster_scout.evidence import EvidencePurgeReadiness
from roster_scout.models import ProductUsageEvent
from roster_scraper import NcaaAccessError
from tests.db_support import clean_database, require_test_database_url, upgrade_database


SAMPLE_PLAYER = {
    "Name": "Test Player", "#": "1", "Position": "SS", "Class": "Jr",
    "AVG": ".300", "OBP": ".400", "SLG": ".500", "AB": "100", "H": "30",
    "2B": "5", "HR": "3", "RBI": "20", "R": "25", "BB": "10",
    "H_SO": "12", "SB": "4", "ERA": "", "WHIP": "", "W": "", "L": "",
    "SV": "", "IP": "", "P_H": "", "ER": "", "P_BB": "", "P_SO": "",
    "_has_hitting": True, "_has_pitching": False, "_pos": "SS",
}


class HomepageReportFlowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = (
            os.path.join(os.path.dirname(__file__), "..", "templates", "index.html")
        )
        with open(cls.template, encoding="utf-8") as handle:
            cls.source = handle.read()

    def test_homepage_uses_the_saved_report_flow_and_shared_status_poller(self):
        status_module = self.source.index("static', filename='report_status.js")
        report_request = self.source.index("fetch('/reports/new'")
        poller = self.source.index("createReportStatusPoller", report_request)
        handoff = self.source.index("window.location.assign(payload.report_url)", poller)

        self.assertLess(status_module, report_request)
        self.assertLess(report_request, poller)
        self.assertLess(poller, handoff)
        self.assertIn("const requestBody = new FormData();", self.source)
        self.assertIn("requestBody.set('idempotency_key', crypto.randomUUID());", self.source)
        self.assertIn("headers: { Accept: 'application/json', ...authenticatedHeaders }", self.source)
        self.assertIn("Keep this page open. We’ll take you to the finished report automatically.", self.source)
        self.assertNotIn("static', filename='download_tracking.js", self.source)
        self.assertNotIn("fetch('/scrape'", self.source)
        self.assertNotIn("downloadFile(", self.source)

    def test_verification_code_hides_only_the_invisible_group_outline(self):
        self.assertIn(
            ".auth-form .auth-code-input:focus, .auth-form .auth-code-input:focus-visible { outline:none !important; box-shadow:none !important; }",
            self.source,
        )
        self.assertIn(
            ".auth-code-control:focus-within .auth-code-box.is-active",
            self.source,
        )
        self.assertIn("box-shadow:none", self.source)
        self.assertNotIn("box-shadow:0 0 0 3px rgba(0,0,0,.1)", self.source)
        self.assertIn(".auth-code-box.is-active::after", self.source)

    def test_loading_headline_tracks_progress_without_explainer_copy(self):
        self.assertIn('id="loading-headline"', self.source)
        self.assertIn("const loadingHeadlines = [", self.source)
        self.assertIn("Calling the bullpen for data.", self.source)
        self.assertIn("Giving the workbook its final polish.", self.source)
        self.assertIn("const LOADING_STAGE_MOTION_MS = 820;", self.source)
        self.assertIn("transitionLoadingHeadline(loadingHeadlines[index], firstStage);", self.source)
        self.assertIn('id="loading-meter"', self.source)
        self.assertIn("createProgressController", self.source)
        self.assertIn("loadingProgressController?.sync(view.state)", self.source)
        self.assertIn("if (immediate || reducedMotion", self.source)
        self.assertNotIn("The steps below illustrate the process.", self.source)
        self.assertNotIn("Getting your roster.", self.source)

        report_new = os.path.join(
            os.path.dirname(__file__), "..", "templates", "report_new.html"
        )
        with open(report_new, encoding="utf-8") as handle:
            report_new_source = handle.read()
        expected = "We’re putting your stat sheet together. This may take a minute."
        self.assertIn(expected, self.source)
        self.assertIn(expected, report_new_source)

    def test_signed_in_avatar_keeps_initial_and_moves_school_logo_into_menu(self):
        account_menu = os.path.join(
            os.path.dirname(__file__), "..", "templates", "_account_menu.html"
        )
        with open(account_menu, encoding="utf-8") as handle:
            account_menu_source = handle.read()
        self.assertIn('{% include "_account_menu.html" %}', self.source)
        self.assertIn(
            'id="account-avatar" data-signed-in="true" aria-hidden="true">{{ (account_initial',
            account_menu_source,
        )
        self.assertIn('id="account-school-logo"', account_menu_source)
        self.assertIn('id="account-school-logo-image"', account_menu_source)
        self.assertIn(
            "accountAvatar.replaceChildren(document.createTextNode(data.account_initial",
            self.source,
        )
        self.assertNotIn("accountAvatar.classList.toggle('has-logo'", self.source)

    def test_home_flow_prompts_and_resumes_with_csrf(self):
        self.assertIn("static', filename='home_flow.js", self.source)
        self.assertIn("/auth/magic/start", self.source)
        self.assertIn("/auth/magic/verify", self.source)
        self.assertIn("autocomplete=\"one-time-code\"", self.source)
        self.assertIn("inputmode=\"numeric\"", self.source)
        self.assertIn("authCodeInput.addEventListener('paste'", self.source)
        self.assertIn("normalizeVerificationCode", self.source)
        self.assertEqual(self.source.count("data-auth-code-digit"), 7)
        self.assertIn('class="auth-code-control"', self.source)
        self.assertIn("@keyframes auth-code-caret", self.source)
        self.assertIn(".auth-code-box.is-active::after", self.source)
        self.assertIn("renderAuthCode", self.source)
        self.assertIn("beginInlineAuth", self.source)
        self.assertIn("createPendingReportStore", self.source)
        self.assertIn("pendingReportStore.consume()", self.source)
        self.assertIn("'X-CSRFToken': csrfToken", self.source)
        self.assertIn("response.status === 401", self.source)
        self.assertNotIn("window.location.assign('/login", self.source)
        self.assertNotRegex(
            self.source,
            r"(?i)(?:download|stat sheet).{0,30}(?:saved|save complete)",
        )

    def test_download_event_id_is_request_only_and_nonidentifying(self):
        self.assertNotRegex(
            self.source,
            r"localStorage\.(?:getItem|setItem)\([^)]*downloadEventId",
        )
        self.assertNotRegex(
            self.source,
            r"document\.cookie[^;\n]*downloadEventId",
        )
        self.assertNotRegex(
            self.source.lower(),
            r"(?:fingerprint|useragent|user_agent)[^;\n]*downloadeventid",
        )
        self.assertNotIn('name="download_event_id"', self.source)
        self.assertNotIn("navigator.sendBeacon", self.source)


class WorkbookPreparationReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database_url = require_test_database_url()
        upgrade_database(cls.database_url)
        from roster_scout.database import create_session_factory, get_engine

        cls.engine = get_engine(cls.database_url)
        cls.Session = create_session_factory(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        clean_database(self.database_url)
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()
        factory = getattr(app_module, "_usage_session_factory", None)
        if factory is not None and hasattr(factory, "cache_clear"):
            factory.cache_clear()
            self.addCleanup(factory.cache_clear)

    def _download(self, event_key=None):
        payload = {
            "team": "Tampa",
            "division": "d2",
            "season_team_id": "615087",
        }
        if event_key is not None:
            payload["download_event_id"] = event_key
        with patch.object(
            app_module,
            "check_request_limit",
            return_value=None,
        ), patch.object(
            app_module,
            "scrape_ncaa_by_id",
            return_value=([SAMPLE_PLAYER], "Tampa"),
        ):
            return self.client.post("/scrape", json=payload)

    def _events(self):
        with self.Session() as session:
            return list(
                session.scalars(
                    select(ProductUsageEvent).order_by(ProductUsageEvent.occurred_at)
                )
            )

    def assert_excel_download(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.mimetype,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertIn(
            f"Team Stats {datetime.now(UTC).strftime('%m-%d-%y')}.xlsx",
            response.headers["Content-Disposition"],
        )
        self.assertNotIn("Tampa", response.headers["Content-Disposition"])
        self.assertTrue(response.data.startswith(b"PK"))
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
            self.assertIn('name="Hitters"', workbook_xml)
            self.assertIn('name="Pitchers"', workbook_xml)

    def test_successful_workbook_returns_receipt_without_recording_event(self):
        first_key = str(uuid.uuid4())
        second_key = str(uuid.uuid4())
        for response, expected_key in (
            (self._download(first_key), first_key),
            (self._download(first_key), first_key),
            (self._download(second_key), second_key),
        ):
            self.assert_excel_download(response)
            self.assertEqual(
                response.headers["X-Roster-Scout-Download-Event-ID"],
                expected_key,
            )
            self.assertTrue(response.headers["X-Roster-Scout-Download-Ack-Proof"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")

        self.assertEqual(self._events(), [])

    def test_omitted_key_gets_one_request_local_receipt(self):
        response = self._download()
        self.assert_excel_download(response)
        event_key = response.headers["X-Roster-Scout-Download-Event-ID"]
        self.assertEqual(str(uuid.UUID(event_key)), event_key)
        self.assertTrue(response.headers["X-Roster-Scout-Download-Ack-Proof"])
        self.assertEqual(self._events(), [])

    def test_malformed_supplied_key_is_rejected_before_collection(self):
        with patch.object(app_module, "scrape_ncaa_by_id") as scrape:
            response = self.client.post("/scrape", json={
                "team": "Tampa",
                "division": "d2",
                "season_team_id": "615087",
                "download_event_id": "not-a-uuid",
            })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._events(), [])
        self.assertNotIn("X-Roster-Scout-Download-Event-ID", response.headers)
        self.assertNotIn("X-Roster-Scout-Download-Ack-Proof", response.headers)
        scrape.assert_not_called()

    def test_failed_workbook_has_no_receipt_and_no_event(self):
        with patch.object(
            app_module,
            "check_request_limit",
            return_value=None,
        ), patch.object(
            app_module,
            "scrape_ncaa_by_id",
            side_effect=ValueError("upstream failed"),
        ):
            response = self.client.post("/scrape", json={
                "team": "Tampa",
                "division": "d2",
                "season_team_id": "615087",
                "download_event_id": str(uuid.uuid4()),
            })

        self.assertEqual(response.status_code, 502)
        self.assertNotIn("X-Roster-Scout-Download-Event-ID", response.headers)
        self.assertNotIn("X-Roster-Scout-Download-Ack-Proof", response.headers)
        self.assertEqual(self._events(), [])


class DownloadAcknowledgementSecretConfigurationTests(unittest.TestCase):
    @staticmethod
    def _secret(byte_count, byte=b"s"):
        return base64.urlsafe_b64encode(byte * byte_count).decode().rstrip("=")

    def _run_app_process(self, code, *, updates=None):
        environment = dict(os.environ)
        for name in (
            "FLY_APP_NAME",
            "WEB_CONCURRENCY",
            "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET",
            "ROSTER_SCOUT_PUBLIC_ORIGIN",
            "ACK_EVENT_ID",
            "ACK_PROOF",
        ):
            environment.pop(name, None)
        environment.update(updates or {})
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def test_shared_runtime_rejects_missing_short_and_malformed_secrets(self):
        cases = (
            ({
                "FLY_APP_NAME": "roster-scout",
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://roster-scout.fly.dev",
            }, "missing"),
            ({
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(31),
            }, "short local configured secret"),
            ({
                "WEB_CONCURRENCY": "2",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(31),
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://reports.example.test",
            }, "short"),
            ({
                "FLY_APP_NAME": "roster-scout",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": "not+urlsafe!",
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://roster-scout.fly.dev",
            }, "malformed"),
            ({
                "FLY_APP_NAME": "roster-scout",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": "+" * 44,
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://roster-scout.fly.dev",
            }, "standard alphabet"),
            ({"WEB_CONCURRENCY": "0"}, "non-positive"),
            ({"WEB_CONCURRENCY": "many"}, "non-integer"),
        )
        for environment, label in cases:
            with self.subTest(label=label):
                completed = self._run_app_process("import app", updates=environment)
                self.assertNotEqual(completed.returncode, 0)

    def test_valid_32_byte_shared_secret_starts(self):
        completed = self._run_app_process(
            "import app; print('ready')",
            updates={
                "FLY_APP_NAME": "roster-scout",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(32),
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://roster-scout.fly.dev",
            },
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "ready")

    def test_clean_processes_with_same_secret_interoperate(self):
        event_id = str(uuid.uuid4())
        shared_secret = self._secret(32, b"a")
        issued = self._run_app_process(
            "import os, app; print(app._issue_download_ack_proof(os.environ['ACK_EVENT_ID']))",
            updates={
                "WEB_CONCURRENCY": "2",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": shared_secret,
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://reports.example.test",
                "ACK_EVENT_ID": event_id,
            },
        )
        self.assertEqual(issued.returncode, 0, issued.stderr)
        proof = issued.stdout.strip()
        verified = self._run_app_process(
            "import os, app; print(app._verify_download_ack_proof(os.environ['ACK_PROOF'], os.environ['ACK_EVENT_ID']))",
            updates={
                "WEB_CONCURRENCY": "2",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": shared_secret,
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://reports.example.test",
                "ACK_EVENT_ID": event_id,
                "ACK_PROOF": proof,
            },
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(verified.stdout.strip(), "True")
        rejected = self._run_app_process(
            "import os, app; print(app._verify_download_ack_proof(os.environ['ACK_PROOF'], os.environ['ACK_EVENT_ID']))",
            updates={
                "WEB_CONCURRENCY": "2",
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(32, b"b"),
                "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://reports.example.test",
                "ACK_EVENT_ID": event_id,
                "ACK_PROOF": proof,
            },
        )
        self.assertEqual(rejected.returncode, 0, rejected.stderr)
        self.assertEqual(rejected.stdout.strip(), "False")


class DownloadAcknowledgementPublicOriginTests(unittest.TestCase):
    @staticmethod
    def _secret():
        return base64.urlsafe_b64encode(b"o" * 32).decode().rstrip("=")

    def _run_app_process(self, code="import app; print('ready')", *, updates=None):
        environment = dict(os.environ)
        for name in (
            "FLY_APP_NAME",
            "WEB_CONCURRENCY",
            "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET",
            "ROSTER_SCOUT_PUBLIC_ORIGIN",
            "BROWSER_ORIGIN",
            "REJECTED_ORIGIN",
        ):
            environment.pop(name, None)
        environment.update(updates or {})
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    def test_shared_runtime_requires_an_absolute_bare_public_origin(self):
        invalid_origins = (
            None,
            "reports.example.test",
            "https://user:secret@reports.example.test",
            "https://reports.example.test/path",
            "https://reports.example.test?preview=1",
            "https://reports.example.test#fragment",
            "https://reports.example.test:not-a-port",
            "https://127.1",
            "https://0x7f.1",
            "https://a\u200db.example",
            "https://xn--.example",
            "https://xn--abc-.example",
            "https://xn--1ug.example",
            "https://xn--a-ecp.example",
            "https://xn--a-ccb",
        )
        runtimes = (
            {"FLY_APP_NAME": "roster-scout"},
            {"WEB_CONCURRENCY": "2"},
        )
        for runtime in runtimes:
            for origin in invalid_origins:
                environment = {
                    **runtime,
                    "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(),
                }
                if origin is not None:
                    environment["ROSTER_SCOUT_PUBLIC_ORIGIN"] = origin
                with self.subTest(runtime=runtime, origin=origin):
                    completed = self._run_app_process(updates=environment)
                    self.assertNotEqual(completed.returncode, 0)
                    if origin in {
                        "https://127.1",
                        "https://0x7f.1",
                        "https://a\u200db.example",
                        "https://xn--.example",
                        "https://xn--abc-.example",
                        "https://xn--1ug.example",
                        "https://xn--a-ecp.example",
                        "https://xn--a-ccb",
                    }:
                        self.assertIn(
                            "Roster Scout public origin is invalid.",
                            completed.stderr,
                        )
                        self.assertNotIn(origin, completed.stderr)
                        for unsafe_detail in (
                            "Codepoint",
                            "Normalization Form",
                            "Joiner",
                        ):
                            self.assertNotIn(
                                unsafe_detail,
                                completed.stderr,
                            )

    def test_fly_requires_https_but_multiworker_accepts_valid_http_or_port(self):
        fly_http = self._run_app_process(updates={
            "FLY_APP_NAME": "roster-scout",
            "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(),
            "ROSTER_SCOUT_PUBLIC_ORIGIN": "http://roster-scout.fly.dev",
        })
        self.assertNotEqual(fly_http.returncode, 0)

        for origin in (
            "http://reports.internal.test",
            "https://reports.example.test:8443/",
        ):
            with self.subTest(origin=origin):
                completed = self._run_app_process(updates={
                    "WEB_CONCURRENCY": "2",
                    "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(),
                    "ROSTER_SCOUT_PUBLIC_ORIGIN": origin,
                })
                self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_shared_runtime_matches_browser_origin_default_port_rules(self):
        route_code = """
import os
import uuid
import app
app._record_workbook_download = lambda event_id: 'recorded'
client = app.app.test_client()
def status(origin):
    event_id = str(uuid.uuid4())
    proof = app._issue_download_ack_proof(event_id)
    response = client.post(
        '/api/downloads/ack',
        json={
            'download_event_id': event_id,
            'acknowledgement_proof': proof,
        },
        headers={'Origin': origin, 'Sec-Fetch-Site': 'same-origin'},
    )
    return response.status_code
print(status(os.environ['BROWSER_ORIGIN']))
print(status(os.environ['REJECTED_ORIGIN']))
"""
        cases = (
            (
                {"FLY_APP_NAME": "roster-scout"},
                "https://reports.example.test:443/",
                "https://reports.example.test",
                "https://reports.example.test:443",
            ),
            (
                {"WEB_CONCURRENCY": "2"},
                "http://reports.internal.test:80/",
                "http://reports.internal.test",
                "http://reports.internal.test:80",
            ),
            (
                {"WEB_CONCURRENCY": "2"},
                "https://reports.example.test:8443/",
                "https://reports.example.test:8443",
                "https://reports.example.test",
            ),
        )
        for runtime, configured, browser, rejected in cases:
            environment = {
                **runtime,
                "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(),
                "ROSTER_SCOUT_PUBLIC_ORIGIN": configured,
            }
            with self.subTest(configured=configured, check="startup"):
                completed = self._run_app_process(
                    "import app; print(app._DOWNLOAD_ACK_PUBLIC_ORIGIN)",
                    updates=environment,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(completed.stdout.strip(), browser)
            with self.subTest(configured=configured, check="route"):
                completed = self._run_app_process(
                    route_code,
                    updates={
                        **environment,
                        "BROWSER_ORIGIN": browser,
                        "REJECTED_ORIGIN": rejected,
                    },
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(completed.stdout.splitlines(), ["200", "403"])

    def test_shared_runtime_matches_browser_host_canonicalization(self):
        route_code = """
import os
import uuid
import app
app._record_workbook_download = lambda event_id: 'recorded'
client = app.app.test_client()
event_id = str(uuid.uuid4())
proof = app._issue_download_ack_proof(event_id)
response = client.post(
    '/api/downloads/ack',
    json={
        'download_event_id': event_id,
        'acknowledgement_proof': proof,
    },
    headers={
        'Origin': os.environ['BROWSER_ORIGIN'],
        'Sec-Fetch-Site': 'same-origin',
    },
)
print(app._DOWNLOAD_ACK_PUBLIC_ORIGIN)
print(response.status_code)
"""
        cases = (
            (
                "https://bücher.example",
                "https://xn--bcher-kva.example",
            ),
            (
                "https://xn--bcher-kva.example",
                "https://xn--bcher-kva.example",
            ),
            (
                "https://faß.de",
                "https://xn--fa-hia.de",
            ),
            (
                "https://xn--fa-hia.de",
                "https://xn--fa-hia.de",
            ),
            (
                "https://ς.gr",
                "https://xn--3xa.gr",
            ),
            (
                "https://xn--3xa.gr",
                "https://xn--3xa.gr",
            ),
            (
                "https://[0:0:0:0:0:0:0:1]",
                "https://[::1]",
            ),
            (
                "https://127.0.0.1",
                "https://127.0.0.1",
            ),
        )
        for configured, browser in cases:
            with self.subTest(configured=configured):
                completed = self._run_app_process(
                    route_code,
                    updates={
                        "WEB_CONCURRENCY": "2",
                        "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(),
                        "ROSTER_SCOUT_PUBLIC_ORIGIN": configured,
                        "BROWSER_ORIGIN": browser,
                    },
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(
                    completed.stdout.splitlines(),
                    [browser, "200"],
                )

    def test_non_fly_single_process_preserves_request_origin_fallback(self):
        code = """
import uuid
import app
app._record_workbook_download = lambda event_id: 'recorded'
event_id = str(uuid.uuid4())
proof = app._issue_download_ack_proof(event_id)
response = app.app.test_client().post(
    '/api/downloads/ack',
    json={'download_event_id': event_id, 'acknowledgement_proof': proof},
    headers={'Origin': 'http://localhost', 'Sec-Fetch-Site': 'same-origin'},
)
print(response.status_code)
"""
        completed = self._run_app_process(code)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "200")

    def test_fly_uses_public_https_origin_for_internal_http_requests(self):
        code = """
import uuid
import app
app._record_workbook_download = lambda event_id: 'recorded'
client = app.app.test_client()
def status(origin, headers=None):
    event_id = str(uuid.uuid4())
    proof = app._issue_download_ack_proof(event_id)
    response = client.post(
        '/api/downloads/ack',
        base_url='http://internal-roster-scout:5000',
        json={'download_event_id': event_id, 'acknowledgement_proof': proof},
        headers={
            'Origin': origin,
            'Sec-Fetch-Site': 'same-origin',
            **(headers or {}),
        },
    )
    return response.status_code
print(status('https://roster-scout.fly.dev', {
    'Host': 'attacker.example',
    'X-Forwarded-Host': 'attacker.example',
    'X-Forwarded-Proto': 'http',
}))
print(status('http://internal-roster-scout:5000'))
print(status('https://attacker.example', {
    'Host': 'roster-scout.fly.dev',
    'X-Forwarded-Host': 'roster-scout.fly.dev',
    'X-Forwarded-Proto': 'https',
}))
"""
        completed = self._run_app_process(code, updates={
            "FLY_APP_NAME": "roster-scout",
            "ROSTER_SCOUT_DOWNLOAD_ACK_SECRET": self._secret(),
            "ROSTER_SCOUT_PUBLIC_ORIGIN": "https://roster-scout.fly.dev",
        })
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.splitlines(), ["200", "403", "403"])


class WorkbookDownloadAcknowledgementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database_url = require_test_database_url()
        upgrade_database(cls.database_url)
        from roster_scout.database import create_session_factory, get_engine

        cls.engine = get_engine(cls.database_url)
        cls.Session = create_session_factory(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        clean_database(self.database_url)
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()
        app_module._usage_session_factory.cache_clear()
        self.addCleanup(app_module._usage_session_factory.cache_clear)

    def _events(self):
        with self.Session() as session:
            return list(session.scalars(select(ProductUsageEvent)))

    def _proof(self, event_id, *, issued_at=None):
        if issued_at is None:
            return app_module._issue_download_ack_proof(event_id)
        with patch("itsdangerous.timed.time.time", return_value=issued_at):
            return app_module._issue_download_ack_proof(event_id)

    def _ack(self, event_id, proof, *, origin="http://localhost", **kwargs):
        headers = {
            "Origin": origin,
            "Sec-Fetch-Site": "same-origin",
            **kwargs.pop("headers", {}),
        }
        return self.client.post(
            "/api/downloads/ack",
            json={
                "download_event_id": event_id,
                "acknowledgement_proof": proof,
            },
            headers=headers,
            **kwargs,
        )

    def test_valid_ack_and_lost_response_retry_record_one_event(self):
        event_id = str(uuid.uuid4())
        proof = self._proof(event_id)

        first_response = self._ack(event_id, proof)
        retry_response = self._ack(event_id, proof)

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(
            first_response.get_json(),
            {"acknowledged": True, "persisted": True},
        )
        self.assertEqual(retry_response.status_code, 200)
        self.assertEqual(retry_response.get_json(), first_response.get_json())
        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_key, event_id)
        self.assertIsNone(events[0].actor_account_id)
        self.assertIsNone(events[0].organization_id)

    def test_cross_origin_malformed_and_forged_acknowledgements_are_rejected(self):
        event_id = str(uuid.uuid4())
        proof = self._proof(event_id)
        other_id = str(uuid.uuid4())
        cases = (
            ("missing origin", {}, {
                "download_event_id": event_id,
                "acknowledgement_proof": proof,
            }),
            ("cross origin", {"Origin": "https://evil.test"}, {
                "download_event_id": event_id,
                "acknowledgement_proof": proof,
            }),
            ("cross site", {
                "Origin": "http://localhost",
                "Sec-Fetch-Site": "cross-site",
            }, {
                "download_event_id": event_id,
                "acknowledgement_proof": proof,
            }),
            ("malformed uuid", {"Origin": "http://localhost"}, {
                "download_event_id": "not-a-uuid",
                "acknowledgement_proof": proof,
            }),
            ("mismatched uuid", {"Origin": "http://localhost"}, {
                "download_event_id": other_id,
                "acknowledgement_proof": proof,
            }),
            ("tampered proof", {"Origin": "http://localhost"}, {
                "download_event_id": event_id,
                "acknowledgement_proof": proof + "x",
            }),
            ("extra field", {"Origin": "http://localhost"}, {
                "download_event_id": event_id,
                "acknowledgement_proof": proof,
                "actor": "attacker@example.test",
            }),
        )
        for label, headers, payload in cases:
            with self.subTest(label=label):
                response = self.client.post(
                    "/api/downloads/ack",
                    json=payload,
                    headers=headers,
                )
                self.assertIn(response.status_code, (400, 403))
        self.assertEqual(self._events(), [])

    def test_acknowledgement_body_and_proof_are_bounded(self):
        event_id = str(uuid.uuid4())
        oversized_body = json.dumps({
            "download_event_id": event_id,
            "acknowledgement_proof": "x" * 1100,
        })
        response = self.client.post(
            "/api/downloads/ack",
            data=oversized_body,
            content_type="application/json",
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(response.status_code, 413)

        response = self._ack(event_id, "x" * 513)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._events(), [])

    def test_proof_expiry_boundary_is_exactly_15_minutes(self):
        issued_at = 2_000_000_000
        for age, expected_status in ((899, 200), (900, 200), (901, 400)):
            event_id = str(uuid.uuid4())
            proof = self._proof(event_id, issued_at=issued_at)
            with self.subTest(age=age), patch(
                "itsdangerous.timed.time.time",
                return_value=issued_at + age,
            ):
                response = self._ack(event_id, proof)
            self.assertEqual(response.status_code, expected_status)
        self.assertEqual(len(self._events()), 2)

    def test_native_no_database_ack_is_accepted_with_sanitized_drop(self):
        environment = dict(os.environ)
        for name in ("DATABASE_URL", "FLY_APP_NAME", "WEB_CONCURRENCY"):
            environment.pop(name, None)
        environment["ROSTER_SCOUT_DOWNLOAD_ACK_SECRET"] = (
            base64.urlsafe_b64encode(b"n" * 32).decode().rstrip("=")
        )
        code = """
import json, uuid
import app
event_id = str(uuid.uuid4())
proof = app._issue_download_ack_proof(event_id)
response = app.app.test_client().post(
    '/api/downloads/ack',
    json={'download_event_id': event_id, 'acknowledgement_proof': proof},
    headers={'Origin': 'http://localhost', 'Sec-Fetch-Site': 'same-origin'},
)
print(response.status_code)
print(json.dumps(response.get_json(), sort_keys=True))
"""
        completed = subprocess.run(
            [sys.executable, "-c", code],
            cwd=os.path.dirname(os.path.dirname(__file__)),
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            completed.stdout.splitlines(),
            ["202", '{"acknowledged": true, "persisted": false}'],
        )
        self.assertIn(
            "usage_event_dropped route=download_ack reason=database_unavailable",
            completed.stderr,
        )
        for sensitive_value in ("postgresql", "Traceback", "ACK_PROOF"):
            self.assertNotIn(sensitive_value, completed.stderr)


class AuthenticatedSnapshotDownloadAcknowledgementTests(unittest.TestCase):
    """Authenticated snapshot receipts count once for their current tenant."""

    @classmethod
    def setUpClass(cls):
        cls.database_url = require_test_database_url()
        upgrade_database(cls.database_url)
        from roster_scout.database import create_session_factory, get_engine

        cls.engine = get_engine(cls.database_url)
        cls.Session = create_session_factory(cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        clean_database(self.database_url)
        self.original_config = dict(app_module.app.config)
        self.original_auth_factory = app_module.app.extensions.get(
            "roster_scout_auth_session_factory"
        )
        app_module.app.config.update(
            TESTING=True,
            ROSTER_SCOUT_TEST_AUTH_ENFORCEMENT=True,
            WTF_CSRF_ENABLED=True,
            WTF_CSRF_SSL_STRICT=False,
        )
        app_module.app.extensions["roster_scout_auth_session_factory"] = self.Session

    def tearDown(self):
        app_module.app.config.clear()
        app_module.app.config.update(self.original_config)
        app_module.app.extensions["roster_scout_auth_session_factory"] = (
            self.original_auth_factory
        )

    def _identity(self, label):
        from roster_scout.models import Account, Organization, OrganizationMembership
        from roster_scout.sessions import create_account_session

        with self.Session.begin() as session:
            organization = Organization(name=f"{label} Organization")
            account = Account(
                normalized_email=f"{label.lower()}@example.edu",
                email_verified_at=datetime.now(UTC),
                status="active",
            )
            session.add_all((organization, account))
            session.flush()
            session.add(OrganizationMembership(
                organization_id=organization.id,
                account_id=account.id,
                role="member",
                status="active",
            ))
            session.flush()
            credential = create_account_session(
                session,
                account_id=account.id,
                active_organization_id=organization.id,
                sealed_provider_state="sealed-test-session",
            )
            return account.id, organization.id, credential

    def _csrf_token(self, credential):
        from itsdangerous import URLSafeTimedSerializer

        return URLSafeTimedSerializer(
            app_module.app.secret_key,
            salt="wtf-csrf-token",
        ).dumps(credential.csrf_secret)

    def _client(self, credential):
        from roster_scout.sessions import SESSION_COOKIE_NAME

        client = app_module.app.test_client()
        client.set_cookie(SESSION_COOKIE_NAME, credential.cookie_value)
        return client

    @staticmethod
    def _scope(account_id, organization_id):
        return {
            "account_id": account_id,
            "organization_id": organization_id,
            "report_id": uuid.uuid4(),
            "snapshot_id": uuid.uuid4(),
            "artifact_id": uuid.uuid4(),
        }

    def _proof(self, event_id, scope, *, issued_at=None):
        if issued_at is None:
            return app_module._issue_authenticated_download_ack_proof(
                event_id, **scope
            )
        with patch("itsdangerous.timed.time.time", return_value=issued_at):
            return app_module._issue_authenticated_download_ack_proof(
                event_id, **scope
            )

    def _ack(self, client, credential, event_id, proof, **kwargs):
        headers = {
            "Origin": "http://localhost",
            "Sec-Fetch-Site": "same-origin",
            "X-CSRFToken": self._csrf_token(credential),
            **kwargs.pop("headers", {}),
        }
        return client.post(
            "/api/downloads/ack",
            json={
                "download_event_id": event_id,
                "acknowledgement_proof": proof,
            },
            headers=headers,
            **kwargs,
        )

    def _events(self):
        from roster_scout.models import ProductUsageEvent

        with self.Session() as session:
            return list(session.scalars(select(ProductUsageEvent)))

    def test_signed_in_homepage_stays_primary_and_scrape_requires_csrf(self):
        _account_id, _organization_id, credential = self._identity("Homepage")
        client = self._client(credential)

        homepage = client.get("/")
        self.assertEqual(homepage.status_code, 200)
        self.assertIn(b"Create report", homepage.data)
        self.assertIn(b">Dashboard<", homepage.data)
        self.assertIn(b'name="csrf-token"', homepage.data)

        payload = {
            "team": "Tampa",
            "division": "d2",
            "season_team_id": "615087",
            "team_id": "689",
            "display_name": "Tampa",
        }
        rejected = client.post("/scrape", json=payload)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(rejected.get_json(), {"error": "request_rejected"})

        with (
            patch.object(app_module, "check_request_limit", return_value=0),
            patch.object(
                app_module,
                "scrape_ncaa_by_id",
                return_value=([SAMPLE_PLAYER], "Tampa"),
            ),
        ):
            accepted = client.post(
                "/scrape",
                json=payload,
                headers={"X-CSRFToken": self._csrf_token(credential)},
            )
        self.assertEqual(accepted.status_code, 200)

    def test_homepage_download_accepts_one_saved_report_before_collection(self):
        from roster_scout.models import ProductUsageEvent, Report, ReportJob

        account_id, organization_id, credential = self._identity("Saved")
        client = self._client(credential)
        event_id = str(uuid.uuid4())
        payload = {
            "team": "Tampa",
            "division": "d2",
            "season_team_id": "615087",
            "team_id": "689",
            "display_name": "Tampa",
            "download_event_id": event_id,
        }
        catalog = [{
            "name": "Tampa",
            "display_name": "Tampa",
            "team_id": "689",
            "season_team_id": "615087",
            "division": "d2",
            "year": 2026,
        }]

        with (
            patch(
                "roster_scout.report_routes.list_ncaa_teams",
                return_value=catalog,
            ),
            patch.object(app_module, "check_request_limit", return_value=0),
            patch.object(
                app_module,
                "scrape_ncaa_by_id",
                return_value=([SAMPLE_PLAYER], "Tampa"),
            ) as collect,
            patch.object(app_module, "_ncaa_workbook_branding", return_value=None),
            patch.object(app_module, "drain_report_dispatch_outbox") as dispatch,
        ):
            first = client.post(
                "/scrape",
                json=payload,
                headers={"X-CSRFToken": self._csrf_token(credential)},
            )
            second = client.post(
                "/scrape",
                json=payload,
                headers={"X-CSRFToken": self._csrf_token(credential)},
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(
            first.headers["X-Roster-Scout-Report-URL"],
            second.headers["X-Roster-Scout-Report-URL"],
        )
        self.assertRegex(
            first.headers["X-Roster-Scout-Report-URL"],
            r"^/reports/[0-9a-f-]{36}$",
        )
        self.assertEqual(collect.call_count, 2)
        self.assertEqual(dispatch.call_count, 2)
        with self.Session() as session:
            reports = list(session.scalars(select(Report)))
            jobs = list(session.scalars(select(ReportJob)))
            usage = list(session.scalars(select(ProductUsageEvent)))
        self.assertEqual(len(reports), 1)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(usage), 1)
        self.assertEqual(reports[0].organization_id, organization_id)
        self.assertEqual(jobs[0].requested_by_account_id, account_id)
        self.assertEqual(usage[0].event_type, "authenticated_use")

    def test_homepage_acceptance_failure_collects_nothing(self):
        from roster_scout.models import Report, ReportJob

        _account_id, _organization_id, credential = self._identity("Unavailable")
        client = self._client(credential)
        payload = {
            "team": "Tampa",
            "division": "d2",
            "season_team_id": "615087",
            "team_id": "689",
            "display_name": "Tampa",
            "download_event_id": str(uuid.uuid4()),
        }
        catalog = [{
            "name": "Tampa",
            "display_name": "Tampa",
            "team_id": "689",
            "season_team_id": "615087",
            "division": "d2",
            "year": 2026,
        }]
        with (
            patch(
                "roster_scout.report_routes.list_ncaa_teams",
                return_value=catalog,
            ),
            patch.object(
                app_module,
                "accept_authorized_report_request",
                side_effect=RuntimeError("database unavailable"),
            ),
            patch.object(app_module, "scrape_ncaa_by_id") as collect,
        ):
            response = client.post(
                "/scrape",
                json=payload,
                headers={"X-CSRFToken": self._csrf_token(credential)},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json(), {"error": "report_service_unavailable"})
        collect.assert_not_called()
        with self.Session() as session:
            self.assertEqual(session.query(Report).count(), 0)
            self.assertEqual(session.query(ReportJob).count(), 0)

    def test_valid_recent_proof_and_ambiguous_retry_record_one_canonical_event(self):
        from roster_scout.models import SecurityAuditEvent

        account_id, organization_id, credential = self._identity("Valid")
        client = self._client(credential)
        event_id = str(uuid.uuid4())
        scope = self._scope(account_id, organization_id)
        proof = self._proof(event_id, scope)

        first = self._ack(client, credential, event_id, proof)
        retry = self._ack(client, credential, event_id, proof)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json(), {"acknowledged": True, "persisted": True})
        self.assertEqual(retry.get_json(), first.get_json())
        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "workbook_download_served")
        self.assertEqual(events[0].event_key, event_id)
        self.assertEqual(events[0].actor_account_id, account_id)
        self.assertEqual(events[0].organization_id, organization_id)
        with self.Session() as session:
            audits = list(session.scalars(select(SecurityAuditEvent)))
        acknowledged = [
            audit for audit in audits if audit.reason == "download_acknowledged"
        ]
        self.assertEqual(len(acknowledged), 1)
        self.assertEqual(acknowledged[0].actor_account_id, account_id)
        self.assertEqual(acknowledged[0].organization_id, organization_id)
        self.assertEqual(acknowledged[0].target_id, scope["artifact_id"])

    def test_protected_legacy_workbook_acknowledgement_is_tenant_attributed(self):
        import inspect

        account_id, organization_id, credential = self._identity("Legacy")
        event_id = str(uuid.uuid4())
        proof = app_module._issue_authenticated_legacy_download_ack_proof(
            event_id,
            account_id=account_id,
            organization_id=organization_id,
        )
        response = self._ack(
            self._client(credential), credential, event_id, proof
        )
        self.assertEqual(response.status_code, 200)
        events = self._events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].actor_account_id, account_id)
        self.assertEqual(events[0].organization_id, organization_id)
        self.assertIn(
            "_issue_authenticated_legacy_download_ack_proof",
            inspect.getsource(app_module.scrape),
        )

    def test_missing_csrf_origin_proof_and_unprepared_receipts_record_zero(self):
        account_id, organization_id, credential = self._identity("Rejected")
        client = self._client(credential)
        event_id = str(uuid.uuid4())
        scope = self._scope(account_id, organization_id)
        proof = self._proof(event_id, scope)
        valid_headers = {
            "Origin": "http://localhost",
            "Sec-Fetch-Site": "same-origin",
            "X-CSRFToken": self._csrf_token(credential),
        }
        cases = (
            ("missing csrf", {"Origin": "http://localhost"}, proof),
            ("cross origin", {**valid_headers, "Origin": "https://evil.test"}, proof),
            ("missing proof", valid_headers, ""),
            (
                "unprepared authenticated proof",
                valid_headers,
                app_module._DOWNLOAD_ACK_SERIALIZER.dumps({
                    "purpose": app_module._AUTHENTICATED_DOWNLOAD_ACK_PURPOSE,
                    "download_event_id": event_id,
                }),
            ),
            ("tampered proof", valid_headers, proof + "x"),
        )
        for label, headers, candidate in cases:
            with self.subTest(label=label):
                response = client.post(
                    "/api/downloads/ack",
                    json={
                        "download_event_id": event_id,
                        "acknowledgement_proof": candidate,
                    },
                    headers=headers,
                )
                self.assertIn(response.status_code, (400, 403))
        self.assertEqual(self._events(), [])

    def test_expired_foreign_and_removed_membership_proofs_record_zero(self):
        first_account, first_org, first_credential = self._identity("First")
        _, _, foreign_credential = self._identity("Foreign")
        event_id = str(uuid.uuid4())
        issued_at = 2_000_000_000
        proof = self._proof(
            event_id,
            self._scope(first_account, first_org),
            issued_at=issued_at,
        )

        with patch(
            "itsdangerous.timed.time.time", return_value=issued_at + 901
        ):
            expired = self._ack(
                self._client(first_credential),
                first_credential,
                event_id,
                proof,
            )
        foreign = self._ack(
            self._client(foreign_credential),
            foreign_credential,
            event_id,
            self._proof(event_id, self._scope(first_account, first_org)),
        )

        from roster_scout.models import OrganizationMembership

        with self.Session.begin() as session:
            membership = session.scalar(select(OrganizationMembership).where(
                OrganizationMembership.account_id == first_account,
                OrganizationMembership.organization_id == first_org,
            ))
            membership.status = "inactive"
            membership.deactivated_at = datetime.now(UTC)
        removed = self._ack(
            self._client(first_credential),
            first_credential,
            event_id,
            self._proof(event_id, self._scope(first_account, first_org)),
        )

        self.assertEqual(expired.status_code, 400)
        self.assertEqual(foreign.status_code, 404)
        self.assertEqual(removed.status_code, 404)
        self.assertEqual(foreign.get_json(), removed.get_json())
        self.assertEqual(self._events(), [])

    def test_rejections_and_logs_do_not_echo_receipt_proof_or_identity_tuple(self):
        account_id, organization_id, credential = self._identity("Secret")
        client = self._client(credential)
        event_id = str(uuid.uuid4())
        proof = self._proof(event_id, self._scope(account_id, organization_id))
        with patch.object(app_module.app.logger, "warning") as warning:
            response = self._ack(
                client,
                credential,
                event_id,
                proof + "tampered",
            )
        serialized = response.get_data(as_text=True) + str(warning.call_args_list)
        for secret in (event_id, proof, str(account_id), str(organization_id)):
            self.assertNotIn(secret, serialized)
        self.assertEqual(self._events(), [])

    def test_report_detail_wires_progressive_authenticated_download_tracking(self):
        template = os.path.join(
            os.path.dirname(__file__), "..", "templates", "report_detail.html"
        )
        with open(template, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("download_tracking.js", source)
        self.assertEqual(source.count("data-authenticated-snapshot-download"), 2)
        self.assertEqual(source.count("{{ workbook_download_button"), 2)
        self.assertIn("data-download-label", source)
        self.assertIn("brand/microsoft-excel.png", source)
        self.assertIn("button--download", source)
        self.assertEqual(source.count("{{ google_sheets_button"), 2)
        self.assertIn("data-google-sheets-trigger", source)
        self.assertIn("data-google-sheets-confirm", source)
        self.assertIn("start_google_sheets_export", source)
        self.assertIn("Continue with Google", source)
        self.assertIn("brand/google-sheets.png", source)
        self.assertIn("Export to Google Sheets", source)
        self.assertIn("Download in Excel", source)
        self.assertNotIn("Use in Google Sheets", source)
        self.assertEqual(source.count('class="artifact-actions"'), 2)
        self.assertIn(".button.export-choice", source)
        self.assertNotIn("background:#20211f", source)
        self.assertIn("Access is limited to files Roster Scout creates", source)
        self.assertIn("Roster Scout never requests access to your Google account.", source)
        self.assertIn('aria-label="Estimated report progress"', source)
        self.assertIn("data-status-progress-percent", source)
        self.assertIn("transform:scaleX(var(--report-progress-scale,.08))", source)
        self.assertNotIn("animation:report-progress 4.2s", source)
        self.assertNotIn("Download saved", source)
        self.assertNotIn("Snapshot saved to your device", source)

        product_base = os.path.join(
            os.path.dirname(__file__), "..", "templates", "product_base.html"
        )
        with open(product_base, encoding="utf-8") as handle:
            shell = handle.read()
        self.assertIn('rel="icon"', shell)
        self.assertIn("brand/roster-scout-dog-outlined.png", shell)

        product_shell = os.path.join(
            os.path.dirname(__file__), "..", "static", "product_shell.js"
        )
        with open(product_shell, encoding="utf-8") as handle:
            shell_script = handle.read()
        self.assertIn('window.open("https://sheets.new"', shell_script)
        self.assertIn('form.dataset.exportTarget = "google-sheets"', shell_script)
        self.assertIn('headers: { Accept: "application/json" }', shell_script)
        self.assertIn('window.open("about:blank", "_blank")', shell_script)
        self.assertIn("googleWindow.location.assign(payload.authorization_url)", shell_script)
        self.assertIn('querySelectorAll("time[data-local-time]")', shell_script)
        self.assertIn("Intl.DateTimeFormat", shell_script)
        self.assertIn("Couldn’t connect to Google. Try again.", shell_script)
        self.assertIn("googleSheetsOauthUrl", shell_script)
        self.assertNotIn("oauthForm.submit()", shell_script)
        self.assertNotIn("accounts.google.com", shell_script)


class NativeWorkbookDatabaseOptionalTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()
        app_module._usage_session_factory.cache_clear()
        self.addCleanup(app_module._usage_session_factory.cache_clear)

    def test_native_workbook_succeeds_without_persisting_before_ack(self):
        event_key = str(uuid.uuid4())
        sensitive_team = "Sensitive Opponent"
        sensitive_ip = "203.0.113.44"
        environment = dict(os.environ)
        environment.pop("DATABASE_URL", None)
        with tempfile.TemporaryDirectory() as cache_dir:
            environment["ROSTER_SCOUT_CACHE_DIR"] = cache_dir
            with patch.dict(
                os.environ,
                environment,
                clear=True,
            ), patch.object(
                app_module,
                "scrape_ncaa_by_id",
                return_value=([SAMPLE_PLAYER], sensitive_team),
            ), patch.object(app_module.app.logger, "warning") as warning:
                response = self.client.post(
                    "/scrape",
                    json={
                        "team": sensitive_team,
                        "division": "d2",
                        "season_team_id": "615087",
                        "download_event_id": event_key,
                    },
                    environ_base={"REMOTE_ADDR": sensitive_ip},
                )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.mimetype,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
        self.assertIn('name="Hitters"', workbook_xml)
        self.assertIn('name="Pitchers"', workbook_xml)
        self.assertEqual(
            response.headers["X-Roster-Scout-Download-Event-ID"],
            event_key,
        )
        self.assertTrue(response.headers["X-Roster-Scout-Download-Ack-Proof"])
        warning.assert_not_called()


class AppReadinessTests(unittest.TestCase):
    def setUp(self):
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()
        factory = getattr(app_module, "_evidence_purge_session_factory", None)
        if factory is not None and hasattr(factory, "cache_clear"):
            factory.cache_clear()
            self.addCleanup(factory.cache_clear)

    @staticmethod
    def _readiness(*, ready, status, expired_bytes_count=0):
        return EvidencePurgeReadiness(
            ready=ready,
            status=status,
            last_success_at=None,
            last_purged_count=0,
            expired_bytes_count=expired_bytes_count,
        )

    def _request_with_readiness(self, readiness):
        session_factory = object()
        with patch.object(
            app_module,
            "get_engine",
            return_value=object(),
            create=True,
        ) as get_engine, patch.object(
            app_module,
            "create_session_factory",
            return_value=session_factory,
            create=True,
        ) as create_factory, patch.object(
            app_module,
            "get_evidence_purge_readiness",
            return_value=readiness,
            create=True,
        ) as get_readiness:
            response = self.client.get("/readyz")
        get_engine.assert_called_once_with()
        create_factory.assert_called_once()
        get_readiness.assert_called_once_with(session_factory)
        return response

    def test_readyz_returns_200_only_for_fresh_persisted_purge_health(self):
        response = self._request_with_readiness(
            self._readiness(ready=True, status="fresh")
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {"status": "ready", "evidence_purge": "fresh"},
        )

    def test_readyz_fails_closed_before_first_success(self):
        response = self._request_with_readiness(
            self._readiness(ready=False, status="never_succeeded")
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json(),
            {"status": "not_ready", "evidence_purge": "never_succeeded"},
        )

    def test_readyz_fails_closed_after_freshness_expires(self):
        response = self._request_with_readiness(
            self._readiness(ready=False, status="stale")
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json(),
            {"status": "not_ready", "evidence_purge": "stale"},
        )

    def test_readyz_fails_closed_while_expired_bytes_remain(self):
        response = self._request_with_readiness(
            self._readiness(
                ready=False,
                status="expired_bytes_present",
                expired_bytes_count=1,
            )
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json(),
            {"status": "not_ready", "evidence_purge": "expired_bytes_present"},
        )

    def test_readyz_sanitizes_database_and_configuration_failures(self):
        secret = (
            "postgresql://operator:secret@example.test/customer "
            "<html>blocked</html> https://ncaa.test/player?token=secret "
            "checksum-deadbeef"
        )
        with patch.object(
            app_module,
            "get_engine",
            side_effect=RuntimeError(secret),
            create=True,
        ), patch.object(app_module.app, "logger") as logger:
            response = self.client.get("/readyz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json(),
            {"status": "not_ready", "evidence_purge": "unavailable"},
        )
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertNotIn("customer", response.get_data(as_text=True))
        logger.warning.assert_not_called()
        logger.error.assert_not_called()
        logger.exception.assert_not_called()

    def test_readyz_normalizes_database_unavailable_projection(self):
        response = self._request_with_readiness(
            self._readiness(ready=False, status="database_unavailable")
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.get_json(),
            {"status": "not_ready", "evidence_purge": "unavailable"},
        )

    def test_readyz_rejects_invalid_retention_before_purge_dependencies(self):
        invalid_values = ("29", "", "not-an-integer", "0", "-1")
        for value in invalid_values:
            with self.subTest(value=value), patch.dict(
                os.environ,
                {"FAILURE_EVIDENCE_RETENTION_DAYS": value},
            ), patch.object(
                app_module,
                "_evidence_purge_session_factory",
            ) as session_factory:
                response = self.client.get("/readyz")

            self.assertEqual(response.status_code, 503)
            self.assertEqual(
                response.get_json(),
                {"status": "not_ready", "evidence_purge": "unavailable"},
            )
            session_factory.assert_not_called()
            payload = response.get_data(as_text=True)
            self.assertNotIn(value or "blank", payload)
            self.assertNotIn("configuration", payload)

    def test_readyz_accepts_retention_boundaries(self):
        readiness = self._readiness(ready=True, status="fresh")
        for value in ("1", "28"):
            app_module._evidence_purge_session_factory.cache_clear()
            with self.subTest(value=value), patch.dict(
                os.environ,
                {"FAILURE_EVIDENCE_RETENTION_DAYS": value},
            ):
                response = self._request_with_readiness(readiness)
            self.assertEqual(response.status_code, 200)

    def test_healthz_remains_connection_free_with_invalid_retention(self):
        with patch.dict(
            os.environ,
            {"FAILURE_EVIDENCE_RETENTION_DAYS": "29"},
        ), patch.object(
            app_module,
            "_evidence_purge_session_factory",
        ) as session_factory:
            response = self.client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})
        session_factory.assert_not_called()


class AppRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        env = patch.dict(os.environ, {"ROSTER_SCOUT_CACHE_DIR": self.temp_dir.name})
        env.start()
        self.addCleanup(env.stop)
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()
        usage = patch.object(app_module, "_record_workbook_download")
        usage.start()
        self.addCleanup(usage.stop)

    def assert_excel_download(self, response, team_name):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.mimetype,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        disposition = response.headers["Content-Disposition"]
        self.assertIn("attachment", disposition)
        self.assertRegex(
            disposition,
            r'filename="Team Stats \d{2}-\d{2}-\d{2}\.xlsx"',
        )
        self.assertNotIn(team_name, disposition)
        self.assertEqual(response.headers["X-Roster-Scout-Players"], "1")
        self.assertEqual(response.headers["X-Roster-Scout-Hitters"], "1")
        self.assertEqual(response.headers["X-Roster-Scout-Pitchers"], "0")
        self.assertTrue(response.data.startswith(b"PK"))
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            workbook_xml = archive.read("xl/workbook.xml").decode("utf-8")
            self.assertIn('name="Hitters"', workbook_xml)
            self.assertIn('name="Pitchers"', workbook_xml)

    def test_home_page_describes_saved_report_export_options(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Create report", response.data)
        self.assertIn(b'id="team-combobox"', response.data)
        self.assertIn(b'role="listbox"', response.data)
        self.assertNotIn(b'<nav class="header-nav"', response.data)
        self.assertNotIn(b'href="#output"', response.data)
        self.assertNotIn(b'href="#how-it-works"', response.data)
        self.assertNotIn(b'href="#questions"', response.data)
        self.assertGreater(
            response.data.index(b'id="theme-toggle"'),
            response.data.index(b'id="signed-out-actions"'),
        )
        self.assertNotIn(b"email-input", response.data)
        self.assertIn(b"Google Sheets", response.data)
        self.assertIn(b"Excel", response.data)
        self.assertNotIn(b"JUCO", response.data)
        self.assertNotIn(b"NJCAA", response.data)
        self.assertNotIn(b'href="/demo"', response.data)
        self.assertNotIn(b"20-second product demo", response.data)

    def test_demo_page_is_unlisted_and_serves_seekable_video(self):
        response = self.client.get("/demo")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Robots-Tag"], "noindex, nofollow")
        self.assertIn(b"20-second product demo", response.data)
        self.assertIn(b"/static/demo/roster-scout-demo.mp4", response.data)

        video = self.client.get(
            "/static/demo/roster-scout-demo.mp4",
            headers={"Range": "bytes=0-99"},
        )
        self.addCleanup(video.close)
        self.assertEqual(video.status_code, 206)
        self.assertEqual(len(video.data), 100)

    def test_privacy_page_is_public_and_describes_google_limited_use(self):
        with app_module.app.test_client() as client:
            app_module.app.config["ROSTER_SCOUT_TEST_AUTH_ENFORCEMENT"] = True
            self.addCleanup(
                app_module.app.config.pop,
                "ROSTER_SCOUT_TEST_AUTH_ENFORCEMENT",
                None,
            )
            response = client.get("/privacy")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Privacy \xc2\xb7 Roster Scout", response.data)
        self.assertIn(b"Export to Google Sheets", response.data)
        self.assertIn(b"Google API Services User Data Policy", response.data)
        self.assertIn(b"access tokens", response.data)
        self.assertIn(b"not stored by Roster Scout", response.data)
        self.assertIn(b'rel="icon"', response.data)

    def test_google_site_verification_is_public_and_exact(self):
        with app_module.app.test_client() as client:
            app_module.app.config["ROSTER_SCOUT_TEST_AUTH_ENFORCEMENT"] = True
            self.addCleanup(
                app_module.app.config.pop,
                "ROSTER_SCOUT_TEST_AUTH_ENFORCEMENT",
                None,
            )
            response = client.get("/googlef5f782c107ff7f57.html")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data,
            b"google-site-verification: googlef5f782c107ff7f57.html\n",
        )

    def test_workbook_cells_are_left_aligned_including_numeric_values(self):
        workbook = app_module._create_workbook([SAMPLE_PLAYER], [SAMPLE_PLAYER])
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        with zipfile.ZipFile(workbook) as archive:
            styles = ET.fromstring(archive.read("xl/styles.xml"))
            formats = styles.find("s:cellXfs", ns)
            for sheet in ("sheet1.xml", "sheet2.xml"):
                root = ET.fromstring(archive.read(f"xl/worksheets/{sheet}"))
                cells = root.findall(".//s:sheetData/s:row/s:c", ns)
                self.assertTrue(cells)
                for cell in cells:
                    fmt = formats[int(cell.get("s", "0"))]
                    alignment = fmt.find("s:alignment", ns)
                    self.assertIsNotNone(alignment, cell.get("r"))
                    self.assertEqual(alignment.get("horizontal"), "left", cell.get("r"))

    def test_ncaa_workbook_includes_school_branding_and_logo(self):
        logo = Image.new("RGBA", (40, 40), (0, 77, 46, 255))
        for x in range(20, 40):
            for y in range(40):
                logo.putpixel((x, y), (244, 185, 33, 255))
        logo_bytes = io.BytesIO()
        logo.save(logo_bytes, format="PNG")
        branding = {
            "school_name": "Belhaven",
            "generated_on": app_module.date(2026, 10, 30),
            "logo_png": logo_bytes.getvalue(),
            "palette": app_module._logo_palette(logo_bytes.getvalue()),
        }

        workbook = app_module._create_workbook([SAMPLE_PLAYER], [SAMPLE_PLAYER], branding=branding)
        with zipfile.ZipFile(workbook) as archive:
            hitters_xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
            drawing_xml = archive.read("xl/drawings/drawing1.xml").decode("utf-8")
            shared_strings_xml = archive.read("xl/sharedStrings.xml").decode("utf-8")
            self.assertIn("Belhaven", shared_strings_xml)
            self.assertIn("OCTOBER 30, 2026", shared_strings_xml)
            self.assertNotIn("D III", shared_strings_xml)
            self.assertNotIn("Hitters, 1 players", shared_strings_xml)
            self.assertIn("tabColor", hitters_xml)
            self.assertIn('xSplit="4"', hitters_xml)
            self.assertIn('ySplit="4"', hitters_xml)
            self.assertIn('mergeCell ref="A1:A2"', hitters_xml)
            self.assertIn('mergeCell ref="B1:D1"', hitters_xml)
            self.assertIn('mergeCell ref="B2:D2"', hitters_xml)
            self.assertIn('mergeCell ref="A3:D3"', hitters_xml)
            self.assertIn('mergeCell ref="E3:O3"', hitters_xml)
            self.assertNotIn('mergeCell ref="P3:', hitters_xml)
            self.assertIn('autoFilter ref="A4:O5"', hitters_xml)
            self.assertIn("<xdr:col>0</xdr:col>", drawing_xml)
            self.assertIn("<xdr:row>0</xdr:row>", drawing_xml)
            self.assertEqual(drawing_xml.count("<xdr:twoCellAnchor"), 1)
            self.assertTrue(any(name.startswith("xl/media/") for name in archive.namelist()))

    def test_ncaa_branding_uses_the_site_display_name(self):
        branding = app_module._ncaa_workbook_branding(
            {"display_name": "Mississippi State University"},
            "Mississippi St.",
        )
        self.assertEqual(branding["school_name"], "Mississippi State University")
        self.assertNotIn("division", branding)

    def test_long_school_names_expand_the_header_lockup_without_shrinking_text(self):
        widths = [20, 7, 10, 10, 7, 7, 7, 7]
        last_col = app_module._lockup_last_column(
            widths,
            "Rose-Hulman Institute of Technology",
            "OCTOBER 30, 2026",
        )
        available_width = sum(
            app_module._column_width_pixels(width)
            for width in widths[1:last_col + 1]
        ) - 24
        required_title_width = round(
            app_module.xl_pixel_width("Rose-Hulman Institute of Technology") * 1.6
        )
        self.assertGreater(last_col, 3)
        self.assertGreaterEqual(available_width, required_title_width)

    def test_health_check_does_not_touch_external_services(self):
        with patch.object(app_module, "get_engine", create=True) as get_engine:
            response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok"})
        get_engine.assert_not_called()

    def test_responses_include_baseline_security_headers(self):
        response = self.client.get("/")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertIn("max-age=31536000", response.headers["Strict-Transport-Security"])
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])

    def test_team_catalog_endpoint_returns_exact_selector_ids(self):
        catalog = [{
            "name": "Tampa", "team_id": "689", "season_team_id": "615087",
            "division": "d2", "year": 2026,
        }]
        with patch.object(app_module, "list_ncaa_teams", return_value=catalog):
            response = self.client.get("/api/teams?division=d2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["teams"], catalog)

    def test_team_logo_removes_outer_white_but_keeps_white_inside_mark(self):
        image = Image.new("RGB", (7, 7), "white")
        for x in range(1, 6):
            for y in range(1, 6):
                image.putpixel((x, y), (0, 0, 0))
        image.putpixel((3, 3), (255, 255, 255))
        source = io.BytesIO()
        image.save(source, format="GIF")
        response = MagicMock()
        response.iter_content.return_value = [source.getvalue()]
        app_module._ncaa_logo_png.cache_clear()
        self.addCleanup(app_module._ncaa_logo_png.cache_clear)
        with (
            patch.object(app_module, "bundled_team_logo", return_value=None),
            patch.object(app_module.requests, "get", return_value=response),
        ):
            result = self.client.get("/api/team-logo/234")
        self.assertEqual(result.status_code, 200)
        processed = Image.open(io.BytesIO(result.data)).convert("RGBA")
        self.assertEqual(processed.getpixel((0, 0))[3], 0)
        self.assertEqual(processed.getpixel((3, 3)), (255, 255, 255, 255))

    def test_team_picker_can_inline_a_bounded_set_of_logos(self):
        catalog = [
            {"team_id": str(index), "season_team_id": str(index + 1000), "year": 2026}
            for index in range(1, 11)
        ]
        catalog[0]["team_id"] = "NA"
        with (
            patch.object(app_module, "list_ncaa_teams", return_value=catalog),
            patch.object(app_module, "archive_logo_preview", return_value=b"webp") as archive,
        ):
            response = self.client.get("/api/teams?division=d1&logo_previews=1")

        self.assertEqual(response.status_code, 200)
        teams = response.get_json()["teams"]
        self.assertEqual(archive.call_count, 8)
        self.assertEqual(archive.call_args_list[0].args, ("1001",))
        for team in teams[:8]:
            self.assertEqual(team["logo_preview"], "data:image/webp;base64,d2VicA==")
        for team in teams[8:]:
            self.assertNotIn("logo_preview", team)

    def test_team_logo_serves_cached_webp_to_browsers_and_png_to_legacy_clients(self):
        image = io.BytesIO()
        Image.new("RGBA", (30, 30), "navy").save(image, format="WEBP")
        webp = image.getvalue()
        url = "/api/team-logo/234"
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "logos.zip")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("logos/234.webp", webp)
            with patch.dict(os.environ, {"NCAA_LOGO_ARCHIVE": path}):
                browser = self.client.get(url, headers={"Accept": "image/avif,image/webp,*/*;q=0.8"})
                legacy = self.client.get(url, headers={"Accept": "*/*"})
                cached = self.client.get(url, headers={
                    "Accept": "image/webp",
                    "If-None-Match": browser.headers["ETag"],
                })

        self.assertEqual(browser.mimetype, "image/webp")
        self.assertEqual(browser.data, webp)
        self.assertEqual(legacy.mimetype, "image/png")
        self.assertNotEqual(browser.headers["ETag"], legacy.headers["ETag"])
        self.assertIn("Accept", browser.vary)
        self.assertIn("Accept", legacy.vary)
        self.assertEqual(browser.cache_control.max_age, 86400)
        self.assertEqual(cached.status_code, 304)
        self.assertEqual(cached.data, b"")

    def test_d3_logo_uses_bundled_tile_without_calling_upstream(self):
        with (
            patch.object(app_module, "archive_logo_webp", return_value=None),
            patch.object(app_module, "archive_logo_png", return_value=None),
            patch.object(app_module, "_ncaa_logo_png", side_effect=AssertionError("NCAA fallback")),
        ):
            url = "/api/team-logo/4?division=d3&season=2026"
            webp = self.client.get(url, headers={"Accept": "image/webp"})
            png = self.client.get(url, headers={"Accept": "image/png"})
        self.assertEqual((webp.status_code, webp.mimetype), (200, "image/webp"))
        self.assertEqual((png.status_code, png.mimetype), (200, "image/png"))

    def test_d2_selector_id_downloads_workbook_without_fuzzy_matching(self):
        with patch.object(
            app_module,
            "scrape_ncaa_by_id",
            return_value=([SAMPLE_PLAYER], "Tampa"),
        ) as scrape:
            response = self.client.post("/scrape", json={
                "team": "Tampa", "division": "d2", "season_team_id": "615087",
            }, environ_base={"REMOTE_ADDR": "198.51.100.73"})
        self.assert_excel_download(response, "Tampa")
        scrape.assert_called_once_with("615087", division="d2")

    def test_d1_ncaa_failure_is_returned_without_external_fallback(self):
        with patch.object(
            app_module,
            "scrape_ncaa_by_name",
            side_effect=NcaaAccessError("blocked"),
        ):
            response = self.client.post("/scrape", json={
                "team": "Vanderbilt", "division": "d1",
            })
        self.assertEqual(response.status_code, 502)
        self.assertIn("blocked", response.get_json()["error"])

    def test_d3_ncaa_failure_is_returned(self):
        with patch.object(
            app_module,
            "scrape_ncaa_by_name",
            side_effect=NcaaAccessError("verification required"),
        ):
            response = self.client.post("/scrape", json={
                "team": "Scranton", "division": "d3",
            })
        self.assertEqual(response.status_code, 502)
        self.assertIn("verification required", response.get_json()["error"])

    def test_all_ncaa_divisions_share_the_same_failure_contract(self):
        for division in ("d1", "d2", "d3"):
            with self.subTest(division=division), patch.object(
                app_module,
                "scrape_ncaa_by_name",
                side_effect=NcaaAccessError("source unavailable"),
            ):
                response = self.client.post("/scrape", json={
                    "team": "Test Team", "division": division,
                })
            self.assertEqual(response.status_code, 502)
            self.assertEqual(response.get_json(), {"error": "source unavailable"})

    def test_phase_one_adds_no_unauthenticated_job_routes(self):
        routes = {rule.rule for rule in app_module.app.url_map.iter_rules()}
        self.assertNotIn("/jobs", routes)
        self.assertFalse(any(route.startswith("/api/jobs") for route in routes))
        self.assertFalse(any("report-job" in route for route in routes))

    def test_missing_team_is_rejected(self):
        response = self.client.post("/scrape", json={"division": "d2"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("team name", response.get_json()["error"])

    def test_scrape_requires_a_bounded_json_object(self):
        not_json = self.client.post("/scrape", data="team=Tampa")
        self.assertEqual(not_json.status_code, 415)
        array_body = self.client.post("/scrape", json=["Tampa"])
        self.assertEqual(array_body.status_code, 400)
        oversized = self.client.post("/scrape", json={"team": "x" * 17_000})
        self.assertEqual(oversized.status_code, 413)
        long_team = self.client.post("/scrape", json={"team": "x" * 121})
        self.assertEqual(long_team.status_code, 400)
        invalid_id = self.client.post("/scrape", json={
            "team": "Tampa", "division": "d2", "season_team_id": "../../etc",
        })
        self.assertEqual(invalid_id.status_code, 400)

    def test_unexpected_errors_do_not_leak_exception_text(self):
        with self.assertLogs(app_module.app.logger, level="ERROR") as logs, patch.object(
            app_module,
            "scrape_ncaa_by_id",
            side_effect=RuntimeError("secret internal detail"),
        ):
            response = self.client.post("/scrape", json={
                "team": "Tampa", "division": "d2", "season_team_id": "615087",
            })
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret internal detail", response.get_json()["error"])
        self.assertIn("Unexpected workbook generation failure", logs.output[0])

    def test_workbook_treats_formula_and_url_like_values_as_plain_text(self):
        player = {**SAMPLE_PLAYER, "Name": "=1+1", "Position": "https://example.com"}
        workbook = app_module._create_workbook([player], [])
        with zipfile.ZipFile(workbook) as archive:
            sheet_xml = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
            shared_strings = archive.read("xl/sharedStrings.xml").decode("utf-8")
        self.assertNotIn("<f>", sheet_xml)
        self.assertNotIn("<hyperlink", sheet_xml)
        self.assertIn("=1+1", shared_strings)
        self.assertIn("https://example.com", shared_strings)

    def test_rate_limit_is_per_client_and_returns_retry_header(self):
        with patch.dict(os.environ, {"SCRAPE_RATE_LIMIT": "1", "SCRAPE_RATE_WINDOW_SECONDS": "60"}), patch.object(
            app_module, "scrape_ncaa_by_id", return_value=([SAMPLE_PLAYER], "Tampa")
        ) as scrape:
            payload = {"team": "Tampa", "division": "d2", "season_team_id": "615087"}
            self.assertEqual(self.client.post("/scrape", json=payload).status_code, 200)
            limited = self.client.post("/scrape", json=payload)
            self.assertEqual(limited.status_code, 429)
            self.assertGreater(int(limited.headers["Retry-After"]), 0)
            self.assertEqual(self.client.post("/scrape", json=payload, environ_base={"REMOTE_ADDR": "192.0.2.2"}).status_code, 200)
            self.assertEqual(scrape.call_count, 2)

    def test_browser_capacity_returns_503(self):
        from usage_limits import BrowserCapacityExceeded
        with patch.object(
            app_module,
            "scrape_ncaa_by_name",
            side_effect=BrowserCapacityExceeded("busy"),
        ):
            response = self.client.post("/scrape", json={"team": "Tampa", "division": "d1"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "30")


if __name__ == "__main__":
    unittest.main()
