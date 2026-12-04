"""PEARatings NCAA roster data and its projection into Roster Scout's facts."""

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from pearatings import AuthenticationError, NotFoundError, Pear, PearError, RateLimitError, TierError

from roster_scraper import normalize_ncaa_players


PEAR_API_ROOT = "https://api.pearatings.com"
PEAR_PARSER_VERSION = "pearatings-roster-v1"
PLAYER_ID_PREFIX = "pearatings:"

_PLAYER_ID = re.compile(r"P[0-9]{8}")
_IDENTITY_FIELDS = {
    "Player": ("player", "name", "player_name"),
    "Jersey": ("jersey", "number"),
    "Pos": ("position", "pos"),
    "Yr": ("class", "year", "yr"),
    "Ht": ("height", "ht"),
}
_STAT_FIELDS = {
    "batting": {
        **{key: (key,) for key in (
            "GS", "PA", "AB", "R", "H", "2B", "3B", "HR", "RBI", "BB", "HBP",
            "SF", "SB", "CS", "TB", "OBP", "SLG", "OPS",
        )},
        "G": ("G", "GP"), "SO": ("SO", "K"), "SH": ("SH", "SAC"),
        "AVG": ("AVG", "BA"),
    },
    "pitching": {
        **{key: (key,) for key in (
            "GS", "H", "R", "ER", "BB", "HR", "BF", "W", "L", "SV", "ERA", "WHIP",
        )},
        "APP": ("APP", "G", "GP"), "SO": ("SO", "K"), "HBP": ("HBP", "HB"),
        "AB": ("OAB", "AB"), "IP": ("IP",), "SF": ("SF", "SFA"),
    },
    "fielding": {
        **{key: (key,) for key in ("GS", "PO", "A", "E", "TC", "DP", "PB", "SBA")},
        "G": ("G", "GP"), "FPCT": ("FPCT", "FLDPCT", "PCT"),
        "CSB": ("CSB", "CS"),
    },
}
_PREFIXES = {"batting": "", "pitching": "p_", "fielding": "f_"}
_ACTIVITY = {
    # PEARatings also publishes GP and GS for pitchers with no batting line.
    "batting": ("PA", "AB", "R", "H", "2B", "3B", "HR", "RBI", "BB", "HBP", "SO", "SH", "SF", "SB", "CS"),
    "pitching": ("APP", "GS", "IP", "BF", "H", "ER", "SO", "W", "L", "SV"),
    "fielding": ("G", "GS", "PO", "A", "E", "TC", "PB", "SBA"),
}
_RATE_FIELDS = {"AVG", "OBP", "SLG", "OPS", "ERA", "WHIP", "FPCT", "IP"}


class PearSourceError(ValueError):
    def __init__(self, category, message, *, retryable=False, retry_after=None):
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.retry_after = retry_after


def pearatings_enabled():
    """PEARatings is selected by a key or an explicit provider setting."""
    if os.environ.get("ROSTER_SCOUT_JOB_BACKEND") == "qstash":
        return True
    provider = os.environ.get("ROSTER_SCOUT_NCAA_PROVIDER", "").strip().lower()
    if provider:
        return provider == "pearatings"
    return bool(os.environ.get("PEAR_API_KEY", "").strip())


def pear_client(*, timeout=15):
    key = os.environ.get("PEAR_API_KEY", "").strip()
    if not key:
        raise PearSourceError("pear_authentication", "PEARatings requires PEAR_API_KEY.")
    client = Pear(api_key=key, base_url=PEAR_API_ROOT, timeout=timeout)
    client.session.max_redirects = 0
    return client


def pear_request(request, *args, **kwargs):
    """Translate provider errors to messages safe for a report or API response."""
    try:
        return request(*args, **kwargs)
    except TierError:
        raise PearSourceError(
            "pear_tier_required", "PEARatings player data requires a Plus or higher plan."
        ) from None
    except AuthenticationError:
        raise PearSourceError(
            "pear_authentication", "PEARatings did not accept the configured key."
        ) from None
    except RateLimitError as exc:
        raise PearSourceError(
            "pear_rate_limit", "PEARatings request limit reached. Please try again later.",
            retryable=True, retry_after=exc.retry_after,
        ) from None
    except NotFoundError:
        raise PearSourceError(
            "pear_data_unavailable", "PEARatings has no data for that selection."
        ) from None
    except PearError as exc:
        raise PearSourceError(
            "pear_unavailable", "PEARatings could not supply data for this request.",
            retryable=exc.status_code is None or exc.status_code >= 500,
        ) from None
    except (ValueError, AttributeError):
        raise PearSourceError(
            "schema_validation", "PEARatings returned an unexpected response."
        ) from None


def _value(values, *keys):
    for key in keys:
        value = values.get(key.casefold())
        if value is not None and value != "" and value != "-" and value != "--":
            return value
    return None


def _number(value, *, integer=False):
    if value is None:
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0:
            raise InvalidOperation
        if integer:
            if number != number.to_integral_value() or number > 2_147_483_647:
                raise InvalidOperation
            return int(number)
        return format(number, "f")
    except (InvalidOperation, ValueError):
        raise PearSourceError(
            "schema_validation", "PEARatings returned an invalid baseball statistic."
        ) from None


def _stat_line(values, stat_type, *, prefixed=True):
    prefix = _PREFIXES[stat_type] if prefixed else ""
    line = {
        header: _number(
            _value(values, *(prefix + key for key in aliases)),
            integer=header not in _RATE_FIELDS,
        )
        for header, aliases in _STAT_FIELDS[stat_type].items()
    }
    if stat_type == "pitching":
        outs = _number(_value(values, prefix + "ip_outs", prefix + "outs"), integer=True)
        if outs is not None:
            innings, remainder = divmod(outs, 3)
            line["IP"] = f"{innings}.{remainder}"
        elif line["IP"] is not None and not re.fullmatch(r"[0-9]+(?:\.[012]0*)?", line["IP"]):
            raise PearSourceError("schema_validation", "PEARatings returned invalid innings pitched.")
        elif line["IP"] is not None and "." in line["IP"]:
            whole, remainder = line["IP"].split(".", 1)
            line["IP"] = f"{whole}.{remainder[0]}"
    return {key: value for key, value in line.items() if value is not None}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _key(value):
    return " ".join(str(value or "").casefold().split())


def _source_player_id(value):
    if isinstance(value, str) and _PLAYER_ID.fullmatch(value):
        return PLAYER_ID_PREFIX + value
    return None


def _records(payload, key):
    result = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
        raise PearSourceError("schema_validation", "PEARatings returned an unexpected response.")
    return result


def load_roster(client, team, season, division, *, request=pear_request):
    """Fetch exact-team season evidence, retaining original API rows and nulls."""
    division = division.lower()
    if division not in {"d1", "d2", "d3"}:
        raise ValueError("Choose NCAA D1, D2, or D3 for PEARatings.")
    path = f"baseball/{division}/roster"
    query = {"team": team, "season": season}
    payload = request(client.get, path, **query)
    if not isinstance(payload, dict):
        raise PearSourceError("schema_validation", "PEARatings returned an unexpected roster response.")
    if payload.get("available") is False or payload.get("platform") == "roster":
        raise PearSourceError(
            "pear_data_unavailable", "PEARatings has no season stats for the selected team and year."
        )
    if _key(payload.get("team")) != _key(team) or str(payload.get("season")) != str(season):
        raise PearSourceError("schema_validation", "PEARatings returned a different team or season.")
    url = f"{PEAR_API_ROOT}/v1/{path}?{urlencode(query)}"
    sections = {stat_type: [] for stat_type in _STAT_FIELDS}
    player_ids = set()
    for ordinal, raw in enumerate(_records(payload, "players")):
        values = {key.casefold(): value for key, value in raw.items()}
        identity = {
            name: str(value).strip()
            for name, aliases in _IDENTITY_FIELDS.items()
            if (value := _value(values, *aliases)) is not None and not isinstance(value, bool)
        }
        if not identity.get("Player"):
            raise PearSourceError("schema_validation", "PEARatings returned a roster row without a player name.")
        player_id = _source_player_id(values.get("player_id"))
        if player_id:
            if player_id in player_ids:
                raise PearSourceError("schema_validation", "PEARatings returned a duplicate roster player.")
            player_ids.add(player_id)
        row = {
            **identity,
            "_player_id": player_id,
            "_player_url": (
                f"{PEAR_API_ROOT}/v1/baseball/player/{player_id.removeprefix(PLAYER_ID_PREFIX)}"
                if player_id else None
            ),
            "_source_url": url,
            "_payload_sha256": _digest(raw),
            "pearatings_roster_ordinal": ordinal,
            "pearatings_payload": raw,
        }
        for stat_type in sections:
            line = _stat_line(values, stat_type)
            if any(Decimal(str(line.get(key, 0))) > 0 for key in _ACTIVITY[stat_type]):
                sections[stat_type].append({**row, **line})
    if not sections["batting"] and not sections["pitching"]:
        raise PearSourceError(
            "pear_data_unavailable", "PEARatings has no season stats for the selected team and year."
        )
    return url, sections


def scrape_pearatings_team(team, year):
    """Build compatibility workbook rows using the same normalization as NCAA HTML."""
    from .pearatings_teams import pear_team_name

    division = f"d{team['division']}"
    name = pear_team_name(team["team_name"], division, year)
    client = pear_client()
    try:
        _, sections = load_roster(client, name, year, division)
    finally:
        client.session.close()
    def rows_for(stat_type):
        return [
            {**row, "_roster_key": str(row["pearatings_roster_ordinal"])}
            for row in sections[stat_type]
        ]

    players = normalize_ncaa_players(
        rows_for("batting"), rows_for("pitching"), require_complete_counts=True,
    )
    return players, name
