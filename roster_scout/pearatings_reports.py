"""Collect PEARatings evidence for immutable NCAA report snapshots."""

import re
import time
import uuid
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime

from roster_scraper import _find_ncaa_team_by_season_id

from .canonical import innings_to_outs
from .enums import PEAR_DETAILED_CONTRACT
from .jobs import (
    SCHEMA_VERSION,
    CollectedGameFact,
    CollectedSection,
    CollectionBudgetEntry,
    DeterministicJobError,
    RetryableJobError,
    _record_request_ledger,
    _reserve_job_live_pages,
    load_phase3_collection_limits,
    to_collected_schedule_sections,
)
from .models import Report, ReportJob, ReportSnapshot, Season, Team, TeamSeason
from .ncaa_detail import ScheduleEvidence, ScheduleGameEvidence, _HISTORY_COUNT_HEADERS
from .pearatings_source import (
    PEAR_API_ROOT,
    PEAR_PARSER_VERSION,
    PLAYER_ID_PREFIX,
    PearSourceError,
    _ACTIVITY,
    _digest,
    _key,
    _number,
    _records,
    _stat_line,
    _value,
    load_roster,
    pear_client,
    pear_request,
)
from .pearatings_teams import load_pear_schedule, load_pear_season_rank, pear_schedule_records, pear_team_name


_CAREER_SAMPLE = {"batting": "AB", "pitching": "IP", "fielding": "TC"}
_RATES = {
    "batting": {"AVG": "batting_average", "OBP": "on_base_percentage", "SLG": "slugging_percentage"},
    "pitching": {"ERA": "earned_run_average"},
    "fielding": {"FPCT": "fielding_percentage"},
}
_COUNT_HEADERS = {
    "batting": {**_HISTORY_COUNT_HEADERS["batting"], "pa": "plate_appearances", "so": "strikeouts"},
    "pitching": {
        **_HISTORY_COUNT_HEADERS["pitching"], "ab": "opponent_at_bats", "hr": "home_runs_allowed",
        "hbp": "hit_batters", "sf": "opponent_sacrifice_flies",
    },
    "fielding": {**_HISTORY_COUNT_HEADERS["fielding"], "dp": "double_plays", "gs": "games_started"},
}


def _stat_values(line, role):
    counts = {
        _COUNT_HEADERS[role][key.lower()]: value
        for key, value in line.items()
        if key.lower() in _COUNT_HEADERS[role]
    }
    if role == "pitching" and "IP" in line:
        counts["innings_outs"] = innings_to_outs(line["IP"])
    rates = {target: line[key] for key, target in _RATES[role].items() if key in line}
    return counts, rates


def _player_lines(raw):
    values = {key.casefold(): value for key, value in raw.items()}
    stats = values.get("stats")
    fields = {key.casefold(): value for key, value in stats.items()} if isinstance(stats, dict) else values
    named_role = _key(_value(values, "role", "stat_type", "side"))
    named_role = {"bat": "batting", "hit": "batting", "hitting": "batting", "pitch": "pitching"}.get(
        named_role, named_role,
    )
    for role in _CAREER_SAMPLE:
        nested = fields.get(role)
        if nested is None and role == "batting":
            nested = fields.get("hitting")
        if isinstance(nested, dict):
            line = _stat_line({key.casefold(): value for key, value in nested.items()}, role, prefixed=False)
        elif role == "fielding" and isinstance(fields.get("batting"), dict):
            box = {key.casefold(): value for key, value in fields["batting"].items()}
            line = _stat_line(box, role, prefixed=False)
            fielding_counts = {key: line[key] for key in ("PO", "A", "E") if key in line}
            if len(fielding_counts) == 3:
                fielding_counts["TC"] = sum(fielding_counts.values())
            line = fielding_counts
        elif named_role and named_role in _CAREER_SAMPLE:
            if named_role != role:
                continue
            line = _stat_line(fields, role, prefixed=False) or _stat_line(fields, role)
        else:
            line = _stat_line(fields, role)
        activity = (line.get(key) for key in _ACTIVITY[role])
        if any(value is not None and float(value) > 0 for value in activity):
            yield role, line


def _schedule(client, request, *, team, year, division, lineage):
    path = f"baseball/{division}/team-schedule"
    payload, source_games = load_pear_schedule(client, team, division, year, request=request)
    now = datetime.now(UTC)
    url = f"{PEAR_API_ROOT}/v1/{path}"
    game_rows = []
    by_game_date = defaultdict(int)
    raw_by_id = {}
    for row in source_games:
        game_id = row.get("game_id")
        has_result = row.get("home_score") is not None and row.get("away_score") is not None
        if not isinstance(game_id, str) or not re.fullmatch(rf"B{division[1]}-{year}-[0-9]+", game_id):
            if has_result:
                raise PearSourceError("schema_validation", "PEARatings omitted a completed game's identity.")
            continue
        if game_id in raw_by_id or not isinstance(row.get("date"), str):
            raise PearSourceError("schema_validation", "PEARatings returned invalid schedule identities.")
        try:
            day = date.fromisoformat(row["date"][:10])
        except ValueError:
            raise PearSourceError("schema_validation", "PEARatings returned an invalid game date.") from None
        sides = (_key(row.get("home_team")), _key(row.get("away_team")))
        venue = _key(row.get("location"))
        if sides.count(_key(team)) != 1 or not row.get("opponent") or venue not in {"home", "away", "neutral"}:
            raise PearSourceError("schema_validation", "PEARatings returned a game for a different team.")
        by_game_date[day] += 1
        game_rows.append(ScheduleGameEvidence(
            source_game_id=game_id,
            game_date=day,
            status="completed" if has_result else "scheduled",
            opponent_team_id=None,
            opponent_season_team_id=None,
            opponent_conference_id=None,
            conference_evidence_status="source_absent",
            opponent_identity_status="missing",
            doubleheader_ordinal=by_game_date[day],
            result_sha256=_digest(row),
            venue=venue,
        ))
        raw_by_id[game_id] = row
    if not game_rows:
        raise PearSourceError("pear_data_unavailable", "PEARatings has no identified games for this team.")
    return ScheduleEvidence(
        source_path=f"/v1/{path}", source_url=url, source_payload_sha256=_digest(payload),
        source_season_id=lineage["source_season_id"], source_team_id=lineage["source_team_id"],
        source_season_team_id=lineage["source_season_team_id"], team_conference_id=None,
        division=division.upper(), schedule_complete=True, collected_at=now, games=tuple(game_rows),
    ), raw_by_id


def _collect_history(client, request, roster, schedule, raw_games, *, team, lineage):
    active = defaultdict(dict)
    unidentified = set()
    for role, rows in roster.items():
        for row in rows:
            if row["_player_id"]:
                active[row["_player_id"]][role] = _stat_values(row, role)[0]
            else:
                unidentified.add(role)

    history = {role: [] for role in _CAREER_SAMPLE}
    complete_history = set(_CAREER_SAMPLE) - unidentified
    complete_games = complete_history.copy()
    games = {game.source_game_id: game for game in schedule.games if game.status == "completed"}
    facts = {}
    stat_key = {"batting": "at_bats", "pitching": "innings_outs", "fielding": "total_chances"}
    for player_id, roles in active.items():
        provider_player_id = player_id.removeprefix(PLAYER_ID_PREFIX)
        path = f"baseball/player/{provider_player_id}"
        url = f"{PEAR_API_ROOT}/v1/{path}"
        try:
            payload = request(client.get, path)
            career = _records(payload, "seasons")
            game_logs = _records(payload, "games")
            if payload.get("player_id", provider_player_id) != provider_player_id:
                raise PearSourceError("schema_validation", "PEARatings returned a different player.")
            now = datetime.now(UTC)
            career_rows = _career_rows(career, player_id, url, now)
            player_facts, game_rows = _game_rows(game_logs, player_id, url, now, games, raw_games, team)
        except PearSourceError as exc:
            complete_history.difference_update(roles)
            complete_games.difference_update(roles)
            if exc.category in {"pear_rate_limit", "collection_timeout", "pear_request_budget"}:
                # All later players are uncollected after a quota or deadline stop.
                complete_history.clear()
                complete_games.clear()
                break
            continue
        facts.update(player_facts)
        for role, counts in roles.items():
            if not career_rows[role]:
                complete_history.discard(role)
            observed = [fact.counts.get(stat_key[role]) for fact in player_facts.values() if fact.stat_type == role]
            expected = counts.get(stat_key[role])
            if expected is None or (expected and not observed) or any(value is None for value in observed):
                complete_games.discard(role)
            elif sum(observed) != expected:
                complete_games.discard(role)
        for role in history:
            history[role].extend(career_rows[role] + game_rows[role])

    for role in complete_games.copy():
        covered_game_ids = {fact.source_game_id for fact in facts.values() if fact.stat_type == role}
        if games.keys() - covered_game_ids:
            complete_games.discard(role)
    sections = to_collected_schedule_sections(
        schedule, game_facts=facts.values(), complete_stat_types=complete_games,
    )
    schedule_section, *log_sections = sections
    schedule_section = replace(schedule_section, rows=tuple(
        _schedule_source_row(row, raw_games[row["source_game_id"]], team)
        for row in schedule_section.rows
    ))
    career_sections = tuple(
        CollectedSection(
            name=f"history:{role}", critical=False, rows=tuple(rows),
            verified_empty=role in complete_history and not rows,
            status="complete" if role in complete_history else "partial" if rows else "unavailable",
            failure_category=None if role in complete_history else "player_history_incomplete",
            collected_at=schedule.collected_at, **lineage,
        )
        for role, rows in history.items()
    )
    return tuple(replace(section, parser_version=PEAR_PARSER_VERSION) for section in (
        schedule_section, *log_sections, *career_sections,
    ))


def _schedule_source_row(row, raw, team):
    result = {
        **row, "_payload_sha256": _digest(raw), "pearatings_payload": raw,
        "source_conference_game": raw.get("is_conference_game"),
    }
    if row["status"] == "completed":
        home = _number(raw["home_score"], integer=True)
        away = _number(raw["away_score"], integer=True)
        scored, allowed = (home, away) if _key(raw["home_team"]) == _key(team) else (away, home)
        result.update(
            runs_scored=scored, runs_allowed=allowed,
            result_code="W" if scored > allowed else "L" if scored < allowed else "T",
        )
    return result


def _career_rows(records, player_id, url, now):
    result = {role: [] for role in _CAREER_SAMPLE}
    seen = set()
    for raw in records:
        values = {key.casefold(): value for key, value in raw.items()}
        season = str(_value(values, "season", "year") or "")
        school = _value(values, "team", "school", "team_name")
        division = str(_value(values, "division", "div") or "").lower()
        if division in {"1", "2", "3"}:
            division = f"d{division}"
        if not re.fullmatch("[0-9]{4}", season) or not isinstance(school, str) or not school.strip():
            continue
        for role, line in _player_lines(raw):
            if (season, _key(school), role) in seen:
                raise PearSourceError("schema_validation", "PEARatings returned duplicate career stats.")
            seen.add((season, _key(school), role))
            checksum = _digest(raw)
            counts, rates = _stat_values(line, role)
            result[role].append({
                "row_kind": "career_season", "row_id": _digest([player_id, role, checksum]),
                "season_label": season, "source_season_id": season, "school_name": school,
                "source_season_team_id": f"pearatings:{_digest([division, season, _key(school)])[:24]}",
                "division": division if division in {"d1", "d2", "d3"} else None,
                "source_stat_category_id": f"pearatings:{role}", "counts": counts, "rates": rates,
                "_player_id": player_id, "_source_url": url, "_source_collected_at": now,
                "_payload_sha256": checksum, "pearatings_payload": raw,
            })
    return result


def _game_rows(records, player_id, url, now, games, raw_games, team):
    facts = {}
    result = {role: [] for role in _CAREER_SAMPLE}
    for raw in records:
        values = {key.casefold(): value for key, value in raw.items()}
        game_id = values.get("game_id")
        if not isinstance(game_id, str) or game_id not in games or _key(_value(values, "team", "team_name")) != _key(team):
            continue
        for role, line in _player_lines(raw):
            if (game_id, role) in facts:
                raise PearSourceError("schema_validation", "PEARatings returned duplicate player game stats.")
            counts, rates = _stat_values(line, role)
            checksum = _digest(raw)
            row_id = _digest([player_id, game_id, role])
            facts[(game_id, role)] = CollectedGameFact(
                fact_id=row_id, source_game_id=game_id, source_player_id=player_id, stat_type=role,
                counts=counts, source_url=url, source_payload_sha256=checksum, collected_at=now,
            )
            result[role].append({
                "row_kind": "game_log", "row_id": row_id, "source_game_id": game_id,
                "game_date": games[game_id].game_date.isoformat(),
                "opponent_label": raw_games[game_id]["opponent"],
                "source_stat_category_id": f"pearatings:{role}", "counts": counts, "rates": rates,
                "link_status": "linked", "_player_id": player_id, "_source_url": url,
                "_source_collected_at": now, "_payload_sha256": checksum, "pearatings_payload": raw,
            })
    return {(player_id, *key): fact for key, fact in facts.items()}, result


def collect_pearatings_sections(session_factory, job_id):
    """Build a first-pass roster or an enriched snapshot using only PEARatings player data."""
    limits = load_phase3_collection_limits()
    job_id = uuid.UUID(str(job_id))
    with session_factory.begin() as session:
        job = session.get(ReportJob, job_id, with_for_update=True)
        if job is None or job.result_snapshot_id is None:
            raise DeterministicJobError("schema_validation")
        snapshot = session.get(ReportSnapshot, job.result_snapshot_id)
        report = session.get(Report, job.report_id)
        team_season = session.get(TeamSeason, report.team_season_id)
        season = session.get(Season, team_season.season_id)
        team = session.get(Team, team_season.team_id)
        year = season.year
        division = f"d{team_season.division.lower().removeprefix('d')}"
        lineage = dict(source_team_id=team.source_team_id, source_season_id=season.source_season_id,
                       source_season_team_id=team_season.source_season_team_id)
        detail = snapshot.collection_contract_version == PEAR_DETAILED_CONTRACT
        organization_id, snapshot_id, generation = job.organization_id, snapshot.id, job.dispatch_generation
        now = datetime.now(UTC)
        if job.phase3_collection_started_at is None:
            job.phase3_collection_started_at = now
        remaining_seconds = limits.wall_time_seconds - (now - job.phase3_collection_started_at).total_seconds()
    deadline = time.monotonic() + remaining_seconds

    def request(method, path, *args, **kwargs):
        remaining_time = deadline - time.monotonic()
        if remaining_time <= 0:
            raise PearSourceError("collection_timeout", "The report build exceeded its collection time limit.")
        remaining = _reserve_job_live_pages(
            session_factory, job_id=job_id, dispatch_generation=generation,
            page_count=1, page_budget=limits.live_page_budget,
        )
        if remaining is None:
            raise PearSourceError("pear_request_budget", "PEARatings report request budget reached.")
        entry = CollectionBudgetEntry("pearatings", f"pearatings:{_digest(path)}")
        client.timeout = min(15, max(0.1, remaining_time))
        error = None
        try:
            return pear_request(method, path, *args, **kwargs)
        except PearSourceError as exc:
            error = exc
            raise
        finally:
            _record_request_ledger(
                session_factory, job_id=job_id, snapshot_id=snapshot_id, organization_id=organization_id,
                dispatch_generation=generation, entry=entry, request_kind="live",
                outcome="live_failed" if error else "live_complete", budget_remaining=remaining,
                pages_consumed=1, safe_category=error.category if error else None,
            )

    try:
        selector_team = _find_ncaa_team_by_season_id(lineage["source_season_team_id"], division, year)
        team_name = pear_team_name(selector_team["team_name"], division, year)
        client = pear_client()
        try:
            url, roster = load_roster(client, team_name, year, division, request=request)
            collected = datetime.now(UTC)
            sections = tuple(
                CollectedSection(
                    name=role, critical=role != "fielding", rows=tuple(rows),
                    verified_empty=not rows and role != "fielding", source_url=url,
                    source_stat_category_id=f"pearatings:{role}", collected_at=collected,
                    parser_version=PEAR_PARSER_VERSION, schema_version=SCHEMA_VERSION,
                    status="unavailable" if role == "fielding" and not rows else "complete",
                    failure_category="pear_data_unavailable" if role == "fielding" and not rows else None,
                    **lineage,
                )
                for role, rows in roster.items() if detail or role != "fielding"
            )
            team_summary = {}
            schedule_failure = None
            try:
                schedule, raw_games = _schedule(client, request, team=team_name, year=year, division=division, lineage=lineage)
            except PearSourceError as exc:
                schedule_failure = exc.category
            else:
                team_summary.update(pear_schedule_records(raw_games.values(), team_name, division, year))
            try:
                team_summary.update(load_pear_season_rank(client, team_name, division, year, request=request))
            except PearSourceError:
                pass
            if {"overall_record", "conference_record", "pcr_rank"} & team_summary.keys():
                sections += (CollectedSection(
                    name="team_summary", critical=False, rows=({
                        **team_summary, "season": year,
                        "schedule_source_sha256": schedule.source_payload_sha256 if schedule_failure is None else None,
                    },),
                    source_url=f"{PEAR_API_ROOT}/v1/baseball/{division}/stats?season={year}"
                    if "pcr_rank" in team_summary else schedule.source_url,
                    source_stat_category_id="pearatings:team-summary", collected_at=datetime.now(UTC),
                    parser_version=PEAR_PARSER_VERSION, schema_version=SCHEMA_VERSION, **lineage,
                ),)
            if not detail:
                return sections
            if schedule_failure is not None:
                return sections + (CollectedSection.supplemental_failure(
                    "schedule", status="unavailable", category=schedule_failure, collected_at=collected, **lineage,
                ),)
            return sections + _collect_history(client, request, roster, schedule, raw_games,
                                                team=team_name, lineage=lineage)
        finally:
            client.session.close()
    except PearSourceError as exc:
        category = "collection_timeout" if exc.category == "pear_request_budget" else exc.category
        if exc.retryable:
            raise RetryableJobError(category, retry_after=exc.retry_after) from None
        raise DeterministicJobError(category, str(exc)) from None
