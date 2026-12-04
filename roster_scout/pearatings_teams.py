"""PEARatings team names and server-side branding for existing NCAA identities."""

import io
import re
import time
from collections import Counter
from functools import lru_cache
from urllib.parse import parse_qs, urlencode, urlsplit

from PIL import Image

from .pearatings_source import PEAR_API_ROOT, PearSourceError, _key, _number, _records, pear_client, pear_request


_DIVISIONS = {"d1", "d2", "d3"}
_PEAR_ALIASES = {
    "d2": {"Middle Georgia": "Middle Georgia St.", "Texas-Dallas": "UT Dallas"},
    "d3": {"JWU Charlotte": "J&W NC", "Va. Wesleyan": "Batten"},
}
_ROSTER_PATH = re.compile(r"/v1/baseball/(d[123])/roster")
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _daily_bucket():
    return int(time.time() // 86400)


@lru_cache(maxsize=24)
def _team_names(division, season, _bucket):
    client = pear_client(timeout=5)
    try:
        payload = pear_request(client.get, f"baseball/{division}/teams", season=season)
        names = payload.get("teams") if isinstance(payload, dict) else None
        if not isinstance(names, list) or any(not isinstance(name, str) or not name.strip() for name in names):
            raise PearSourceError("schema_validation", "PEARatings returned unexpected team names.")
        return frozenset(names)
    finally:
        client.session.close()


def _matched_team_name(name, division, names):
    if name in names:
        return name
    alias = _PEAR_ALIASES.get(division, {}).get(name)
    return alias if alias in names else None


def pear_team_name(name, division, season):
    """Resolve a confirmed provider name without changing the existing team ID."""
    try:
        return _matched_team_name(name, division, _team_names(division, season, _daily_bucket())) or name
    except PearSourceError:
        return name


def apply_pear_team_catalog(teams, division, season):
    """Use provider labels and logos while retaining the selector's exact IDs."""
    try:
        names = _team_names(division, season, _daily_bucket())
    except PearSourceError:
        return teams
    for team in teams:
        name = _matched_team_name(team["name"], division, names)
        if name:
            team["legacy_display_name"] = team["display_name"]
            team["display_name"] = name
            team["pear_team_name"] = name
            identifier = str(team.get("team_id") or "")
            if not identifier.isascii() or not identifier.isdigit():
                identifier = team["season_team_id"]
            query = urlencode({"division": division, "season": season})
            team["logo_url"] = f"/api/team-logo/{identifier}?{query}"
    return teams


def pear_roster_context(source_url):
    """Recover the exact provider team, division, and year of a roster request."""
    try:
        parsed = urlsplit(source_url or "")
    except ValueError:
        return None
    if f"{parsed.scheme}://{parsed.netloc}" != PEAR_API_ROOT:
        return None
    path = _ROSTER_PATH.fullmatch(parsed.path)
    params = parse_qs(parsed.query)
    names = params.get("team", [])
    seasons = params.get("season", [])
    if path and len(names) == 1 and 0 < len(names[0]) <= 200 and len(seasons) == 1 and re.fullmatch(r"[0-9]{4}", seasons[0]):
        return names[0], path.group(1), int(seasons[0])
    return None


def pear_roster_identity(source_url):
    context = pear_roster_context(source_url)
    return context[:2] if context else None


def load_pear_schedule(client, team, division, season, *, request=pear_request):
    path = f"baseball/{division}/team-schedule"
    payload = request(client.post, path, {"team_name": team, "season": season})
    games = _records(payload, "schedule")
    if not games or _key(payload.get("team_name", payload.get("team"))) != _key(team):
        raise PearSourceError("pear_data_unavailable", "PEARatings has no matching schedule.")
    return payload, games


def pear_schedule_records(games, team, division, season):
    """Count completed games for the exact season using PEARatings' conference flags."""
    overall, conference = Counter(), Counter()
    conference_complete = True
    game_ids = set()
    for game in games:
        home, away = game.get("home_score"), game.get("away_score")
        if home is None and away is None:
            continue
        game_id = game.get("game_id")
        sides = (_key(game.get("home_team")), _key(game.get("away_team")))
        if (
            home is None or away is None or not isinstance(game_id, str)
            or not re.fullmatch(rf"B{division[1]}-{season}-[0-9]+", game_id)
            or game_id in game_ids or sides.count(_key(team)) != 1
        ):
            return {}
        game_ids.add(game_id)
        try:
            home = _number(home, integer=True)
            away = _number(away, integer=True)
        except PearSourceError:
            return {}
        scored, allowed = (home, away) if sides[0] == _key(team) else (away, home)
        result = "W" if scored > allowed else "L" if scored < allowed else "T"
        overall[result] += 1
        flag = game.get("is_conference_game")
        if flag is True:
            conference[result] += 1
        elif flag is not False:
            conference_complete = False

    def record(counts):
        parts = [counts["W"], counts["L"]]
        if counts["T"]:
            parts.append(counts["T"])
        return "–".join(map(str, parts))

    values = {"overall_record": record(overall)} if overall else {}
    if conference_complete and conference:
        values["conference_record"] = record(conference)
    return values


def load_pear_season_rank(client, team, division, season, *, request=pear_request):
    path = f"baseball/{division}/stats"
    payload = request(client.get, path, season=season)
    records = _records(payload, "stats")
    if str(payload.get("season")) != str(season):
        return {}
    matches = [row for row in records if _key(row.get("Team")) == _key(team)]
    if len(matches) != 1:
        return {}
    rank = _number(matches[0].get("PCR"), integer=True)
    conference = matches[0].get("Conference")
    result = {"pcr_rank": rank} if rank else {}
    if isinstance(conference, str) and 0 < len(conference.strip()) <= 80:
        result["conference_name"] = conference.strip()
    return result


def load_pear_workbook_summary(team, division, season):
    """Load optional team context for direct workbook requests."""
    summary = {}
    try:
        client = pear_client(timeout=5)
    except PearSourceError:
        return summary
    try:
        try:
            _, games = load_pear_schedule(client, team, division, season)
            summary.update(pear_schedule_records(games, team, division, season))
        except PearSourceError:
            pass
        try:
            summary.update(load_pear_season_rank(client, team, division, season))
        except PearSourceError:
            pass
    finally:
        client.session.close()
    return {**summary, "season": season} if summary else {}


@lru_cache(maxsize=512)
def _logo(team, division, _bucket):
    client = pear_client(timeout=5)
    try:
        content = pear_request(client.logo, team, division=division)
        if not isinstance(content, bytes) or len(content) > 1_000_000:
            raise ValueError("invalid team logo")
        try:
            with Image.open(io.BytesIO(content)) as logo:
                if logo.format != "PNG" or logo.width * logo.height > 4_000_000:
                    raise ValueError("invalid team logo")
                image = logo.convert("RGBA")
        except Image.DecompressionBombError:
            raise ValueError("invalid team logo") from None
        bounds = image.getbbox()
        if not bounds:
            raise ValueError("empty team logo")
        image = image.crop(bounds)
        image.thumbnail((256, 256), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()
    finally:
        client.session.close()


def pear_team_logo(team, division):
    if division not in _DIVISIONS:
        raise ValueError("invalid PEARatings division")
    return _logo(team, division, _daily_bucket())


@lru_cache(maxsize=9)
def _team_colors(division, _bucket):
    client = pear_client(timeout=5)
    try:
        data = pear_request(client.get, f"baseball/{division}/team-info")
        rows = data.get("teams") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise PearSourceError("schema_validation", "PEARatings returned unexpected team branding.")
        return {
            row["team"]: (row["color"], row["alt_color"])
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("team"), str)
            and all(isinstance(row.get(key), str) and _COLOR.fullmatch(row[key]) for key in ("color", "alt_color"))
        }
    finally:
        client.session.close()


def pear_team_colors(team, division):
    if division not in _DIVISIONS:
        raise ValueError("invalid PEARatings division")
    return _team_colors(division, _daily_bucket()).get(team)
