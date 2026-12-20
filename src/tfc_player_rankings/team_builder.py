"""Build balanced 4v4 teams from eight player names and stored Elo ratings."""

from __future__ import annotations

import argparse
import itertools
import sqlite3
import sys
from difflib import SequenceMatcher
from pathlib import Path
import re

from tfc_player_rankings.paths import DEFAULT_DATABASE
from tfc_player_rankings.player_ranker import INITIAL_ELO


MIN_NAME_MATCH = 0.60
# Count activity across this many most recent games when breaking name conflicts.
RECENT_GAME_WINDOW = 30
# Normalized (database alias, exact requested name) pairs that must not match.
NAME_MATCH_BLACKLIST: set[tuple[str, str]] = {
    ("wheaties", "whealies"),
    ("bad-luck-fan-club*", "badluck"),
    ("badluck", "c"),
    ("badluck", "bad-luck-fan-club*"),
    ("nick", "literally nick"),
    ("literally nick", "nick")
}
# Exact normalized input-name overrides, checked before string matching.
NAME_MATCH_WHITELIST: dict[str, str] = {
    "nick": "p476754",
    "wheaties": "p90069"
}

def normalize_name(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def match_quality(query: str, known_name: str) -> float:
    query_normalized = normalize_name(query)
    name_normalized = normalize_name(known_name)
    query_compact = re.sub(r"[\W_]+", "", query_normalized)
    name_compact = re.sub(r"[\W_]+", "", name_normalized)
    # Single-letter aliases are too ambiguous to resolve a player reliably.
    if len(query_compact) <= 1 or len(name_compact) <= 1:
        return 0.0
    if (name_normalized, query_normalized) in NAME_MATCH_BLACKLIST:
        return 0.0
    if query_normalized == name_normalized:
        return 3.0
    if query_normalized in name_normalized:
        return 2.0 + 0.5 * len(query_normalized) / max(len(name_normalized), 1)
    if name_normalized in query_normalized:
        return 1.5 + 0.4 * len(name_normalized) / max(len(query_normalized), 1)

    # Treat punctuation and spacing as separators, so a longer phrase such as
    # "i-have-worse-than-bad-luck" can still match the compact alias "BadLuck".
    if query_compact == name_compact:
        return 2.9
    if query_compact in name_compact:
        return 2.0 + 0.5 * len(query_compact) / max(len(name_compact), 1)
    if name_compact in query_compact:
        return 1.5 + 0.4 * len(name_compact) / max(len(query_compact), 1)
    return SequenceMatcher(None, query_normalized, name_normalized).ratio()


def resolve_players(
    connection: sqlite3.Connection, requested_names: list[str]
) -> list[dict[str, object]]:
    """Resolve each input to the best matching ID, preferring recent appearances."""
    player_rows = connection.execute(
        """SELECT p.player_id, p.player_name, g.match_date, g.parsedlog
           FROM players AS p
           JOIN games AS g ON g.parsedlog = p.parsedlog
           WHERE p.player_id IS NOT NULL AND p.player_id != ''
           ORDER BY CASE WHEN g.match_date IS NULL THEN 1 ELSE 0 END,
                    g.match_date DESC, g.parsedlog DESC"""
    ).fetchall()

    ordered_recent_game_ids: list[str] = []
    seen_game_ids: set[str] = set()
    for row in player_rows:
        parsedlog = row[3]
        if parsedlog and parsedlog not in seen_game_ids:
            ordered_recent_game_ids.append(parsedlog)
            seen_game_ids.add(parsedlog)
            if len(ordered_recent_game_ids) >= RECENT_GAME_WINDOW:
                break
    recent_game_ids = set(ordered_recent_game_ids)

    # First occurrence is the latest because the query is newest-first.
    candidates: dict[str, dict[str, object]] = {}
    for recency, (player_id, player_name, _match_date, _parsedlog) in enumerate(player_rows):
        player_id = player_id.removesuffix(".html")
        candidate = candidates.setdefault(
            player_id,
            {"player_id": player_id, "names": [], "recency": recency},
        )
        if player_name and player_name not in candidate["names"]:
            candidate["names"].append(player_name)
        if _parsedlog in recent_game_ids:
            candidate["recent_games"] = int(candidate.get("recent_games", 0)) + 1

    try:
        elo_by_id = dict(connection.execute("SELECT player_id, elo FROM player_elo"))
    except sqlite3.OperationalError:
        elo_by_id = {}

    # Consider all eight names together. Assign strongest matches first so a
    # fuzzy match cannot take the ID that is an exact match for another input.
    resolved: list[dict[str, object]] = [
        {
            "input": requested,
            "player_id": None,
            "matched_name": None,
            "match_quality": 0.0,
            "elo": INITIAL_ELO,
            "elo_found": False,
        }
        for requested in requested_names
    ]
    pinned_inputs: set[int] = set()
    pinned_player_ids: set[str] = set()
    for input_index, requested in enumerate(requested_names):
        player_id = NAME_MATCH_WHITELIST.get(normalize_name(requested))
        if player_id is None:
            continue
        player_id = player_id.removesuffix(".html")
        if player_id in pinned_player_ids:
            raise ValueError(
                f"multiple input names are whitelisted to the same player ID {player_id}"
            )
        candidate = candidates.get(player_id)
        matched_name = requested
        if candidate and candidate["names"]:
            matched_name = max(
                (str(name) for name in candidate["names"]),
                key=lambda name: match_quality(requested, name),
            )
        resolved[input_index].update({
            "player_id": player_id,
            "matched_name": matched_name,
            "match_quality": float("inf"),
            "elo": float(elo_by_id.get(player_id, INITIAL_ELO)),
            "elo_found": player_id in elo_by_id,
        })
        pinned_inputs.add(input_index)
        pinned_player_ids.add(player_id)

    options_by_input: list[list[tuple[float, int, int, str, str]]] = []
    for input_index, requested in enumerate(requested_names):
        options: list[tuple[float, int, int, str, str]] = []
        for player_id, candidate in candidates.items():
            if input_index in pinned_inputs or player_id in pinned_player_ids:
                continue
            name_matches = [
                (match_quality(requested, str(name)), str(name))
                for name in candidate["names"]
            ]
            if not name_matches:
                continue
            quality, matched_name = max(name_matches, key=lambda item: item[0])
            if quality >= MIN_NAME_MATCH:
                option = (
                    quality,
                    int(candidate.get("recent_games", 0)),
                    -int(candidate["recency"]),
                    player_id,
                    matched_name,
                )
                options.append(option)
        options_by_input.append(options)

    for options in options_by_input:
        options.sort(reverse=True)

    # Maximum-cardinality matching avoids leaving a player unresolved when a
    # different valid ID could be assigned. Constrained and strongest matches
    # get first claim; an augmenting path can move them to another valid ID.
    assigned_by_id: dict[str, int] = {}
    assignment_by_input: dict[int, tuple[float, int, int, str, str]] = {}

    def assign(input_index: int, visited_ids: set[str]) -> bool:
        for option in options_by_input[input_index]:
            player_id = option[3]
            if player_id in visited_ids:
                continue
            visited_ids.add(player_id)
            previous_input = assigned_by_id.get(player_id)
            if previous_input is None or assign(previous_input, visited_ids):
                assigned_by_id[player_id] = input_index
                assignment_by_input[input_index] = option
                return True
        return False

    input_order = sorted(
        range(len(requested_names)),
        key=lambda index: (
            len(options_by_input[index]),
            -options_by_input[index][0][0] if options_by_input[index] else 0,
            index,
        ),
    )
    for input_index in input_order:
        assign(input_index, set())

    for input_index, option in assignment_by_input.items():
        quality, _recent_games, _recency, player_id, matched_name = option
        resolved[input_index].update({
            "player_id": player_id,
            "matched_name": matched_name,
            "match_quality": quality,
            "elo": float(elo_by_id.get(player_id, INITIAL_ELO)),
            "elo_found": player_id in elo_by_id,
        })
    return resolved


def best_team_split(players: list[dict[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Return the 4v4 partition with the smallest difference in team Elo totals."""
    indices = range(len(players))
    best_key: tuple[float, tuple[int, ...]] | None = None
    best_team_one: tuple[int, ...] | None = None
    for team_one_indices in itertools.combinations(indices, 4):
        team_two_indices = tuple(index for index in indices if index not in team_one_indices)
        total_one = sum(float(players[index]["elo"]) for index in team_one_indices)
        total_two = sum(float(players[index]["elo"]) for index in team_two_indices)
        key = (abs(total_one - total_two), team_one_indices)
        if best_key is None or key < best_key:
            best_key = key
            best_team_one = team_one_indices
    assert best_team_one is not None
    team_one_index_set = set(best_team_one)
    return (
        [player for index, player in enumerate(players) if index in team_one_index_set],
        [player for index, player in enumerate(players) if index not in team_one_index_set],
    )


def print_teams(team_one: list[dict[str, object]], team_two: list[dict[str, object]]) -> None:
    total_one = sum(float(player["elo"]) for player in team_one)
    total_two = sum(float(player["elo"]) for player in team_two)
    print("\n🏆  **BALANCED 4v4 TEAMS**")
    print(f"Team rating totals: **{total_one:.0f}** vs **{total_two:.0f}**")
    for label, team, total in (("🟦 TEAM 1", team_one, total_one), ("🟥 TEAM 2", team_two, total_two)):
        print(f"\n{label}  ·  {total:.0f} Elo")
        for player in sorted(team, key=lambda item: (str(item["input"]).casefold())):
            requested = str(player["input"])
            matched_name = player["matched_name"]
            player_id = player["player_id"]
            elo = float(player["elo"])
            if player_id is None:
                detail = "no match; default Elo"
            elif player["elo_found"]:
                detail = f"{matched_name} [{player_id}]"
            else:
                detail = f"{matched_name} [{player_id}]; default Elo"
            print(f"  • {requested}: **{elo:.0f}** — {detail}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "players",
        nargs="+",
        help='eight names, either comma-separated or as separate arguments (e.g. "nick, wheaties, dy, ...")',
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DATABASE,
        help=f"SQLite database path (default: {DEFAULT_DATABASE})",
    )
    args = parser.parse_args()
    requested_names = [
        name.strip()
        for value in args.players
        for name in value.split(",")
        if name.strip()
    ]
    if len(requested_names) != 8:
        parser.error(f"expected exactly 8 player names, received {len(requested_names)}")
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")

    try:
        with sqlite3.connect(database_path) as connection:
            players = resolve_players(connection, requested_names)
    except sqlite3.Error as error:
        parser.error(f"Could not read database {database_path}: {error}")

    team_one, team_two = best_team_split(players)
    print_teams(team_one, team_two)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
