import json
import os
import sqlite3
from contextlib import closing
from typing import Any

from utils.drand import (
    draw_steps,
    normalize_ids,
    page_snippet,
    parse_id_list,
    round_available_at,
    round_url,
)

TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "static_pages",
    "provably_fair.html",
)
PLACEHOLDER = "__PROVABLY_FAIR_DATA__"

GIVEAWAY_QUERY = "SELECT prize FROM giveaways WHERE message_id=?"
PROOF_QUERY = (
    "SELECT attempt, drand_round, entrant_ids, entrant_hash, excluded_ids, replace_ids, "
    "winners_needed, randomness, signature, winner_ids, commit_ts, entrant_names "
    "FROM proofs WHERE message_id=? ORDER BY attempt"
)


def draw_label(attempt: int, index: int, total: int) -> str:
    suffix = f" {index + 1}" if total > 1 else ""
    if attempt > 0:
        return f"reroll {attempt} winner{suffix}"
    return f"giveaway winner{suffix}"


def _template() -> str:
    with open(TEMPLATE_PATH, encoding="utf-8") as handle:
        return handle.read()


def _names(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _fetch(db_path: str, message_id: int) -> tuple[Any, list]:
    connection = sqlite3.connect(db_path, timeout=20)
    try:
        with closing(connection.cursor()) as cursor:
            cursor.execute(GIVEAWAY_QUERY, (message_id,))
            giveaway = cursor.fetchone()
            cursor.execute(PROOF_QUERY, (message_id,))
            return giveaway, list(cursor.fetchall())
    finally:
        connection.close()


def _attempt(row: Any) -> dict:
    (attempt, round_no, entrant_ids, entrant_hash, excluded_ids, replace_ids,
     winners_needed, randomness, signature, winner_ids, commit_ts, entrant_names) = row

    entrants = parse_id_list(entrant_ids)
    excluded = parse_id_list(excluded_ids)
    needed   = int(winners_needed or 0)
    resolved = bool(randomness)
    round_no = int(round_no or 0)

    return {
        "attempt":          int(attempt or 0),
        "round":            round_no,
        "roundUrl":         round_url(round_no),
        "roundAvailableAt": round_available_at(round_no),
        "commitTs":         commit_ts,
        "entrantHash":      entrant_hash,
        "entrantCount":     len(entrants),
        "entrants":         entrants if resolved else [],
        "excluded":         excluded,
        "replaced":         parse_id_list(replace_ids),
        "winnersNeeded":    needed,
        "winners":          parse_id_list(winner_ids),
        "randomness":       randomness,
        "signature":        signature,
        "names":            _names(entrant_names) if resolved else {},
        "steps":            draw_steps(randomness, entrants, needed, excluded) if resolved else [],
    }


def _snippet(attempts: list[dict]) -> str:
    resolved = [attempt for attempt in attempts if attempt["randomness"]]
    if not resolved:
        return ""
    rounds = [
        (
            attempt["randomness"],
            [draw_label(attempt["attempt"], index, len(attempt["steps"]))
             for index in range(len(attempt["steps"]))],
            attempt["excluded"],
        )
        for attempt in resolved
    ]
    return page_snippet(normalize_ids(resolved[0]["entrants"]), rounds)


def _render(data: dict) -> str:
    return _template().replace(PLACEHOLDER, json.dumps(data).replace("</", "<\\/"))


def build_proof_page(db_path: str, message_id: int) -> tuple[str, int]:
    try:
        giveaway, rows = _fetch(db_path, message_id)
    except sqlite3.Error:
        giveaway, rows = None, []

    if not giveaway:
        return _render({
            "found":     False,
            "prize":     "Giveaway",
            "messageId": message_id,
            "attempts":  [],
            "code":      "",
        }), 404

    attempts = [_attempt(row) for row in rows]
    return _render({
        "found":     True,
        "prize":     giveaway[0],
        "messageId": message_id,
        "attempts":  attempts,
        "code":      _snippet(attempts),
    }), 200
