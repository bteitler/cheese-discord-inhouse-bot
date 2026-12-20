"""Suggest Hampalyzer player IDs for Discord members based on their names."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote

from tfc_player_rankings.player_ranker import HAMPALYZER_ROOT
from tfc_player_rankings.team_builder import match_quality
from tfc_player_rankings.paths import DEFAULT_DATABASE


SUGGESTION_LIMIT = 5


class PlayerSuggestion(TypedDict):
    player_id: str
    player_name: str
    match_quality: float
    elo: float | None
    matched_discord_name: str
    example_match_url: str


def try_assign_player_id(
    discordDisplayName: str,
    discordUsername: str,
    discordUniqueID: int | str,
    redoAssignment: bool = False,
    *,
    database_path: str | Path = DEFAULT_DATABASE,
) -> list[PlayerSuggestion]:
    """Print and return up to SUGGESTION_LIMIT likely Hampalyzer player ID matches.

    Both the member's server display name and Discord username are compared
    with each name recorded in Hampalyzer. The user can select a suggestion to
    insert or update the Discord ID mapping, or enter ``s`` to skip. Existing
    assignments are printed and left unchanged unless ``redoAssignment`` is
    true.
    """
    discord_names = [
        ("display name", discordDisplayName.strip()),
        ("username", discordUsername.strip()),
    ]
    discord_names = [(label, name) for label, name in discord_names if name]

    with sqlite3.connect(database_path) as connection:
        try:
            existing_assignment = connection.execute(
                "SELECT playerID FROM DISCORD_USERS WHERE discordUniqueID = ?",
                (str(discordUniqueID),),
            ).fetchone()
        except sqlite3.OperationalError as error:
            if "no such table: discord_users" not in str(error).casefold():
                raise
            existing_assignment = None

        if existing_assignment is not None:
            assigned_player_id = str(existing_assignment[0])
            assigned_player = connection.execute(
                """SELECT p.player_name
                   FROM players AS p
                   JOIN games AS g ON g.parsedlog = p.parsedlog
                   WHERE p.player_id IN (?, ?)
                   ORDER BY CASE WHEN g.match_date IS NULL THEN 1 ELSE 0 END,
                            g.match_date DESC, g.parsedlog DESC
                   LIMIT 1""",
                (assigned_player_id, f"{assigned_player_id}.html"),
            ).fetchone()
            assigned_player_name = (
                str(assigned_player[0]) if assigned_player is not None else "unknown"
            )

        if existing_assignment is not None and not redoAssignment:
            print(
                f"Discord user {discordUniqueID} ({discordDisplayName}) is already "
                f"assigned to Hampalyzer player {assigned_player_name} "
                f"[{assigned_player_id}]. "
                "Pass redoAssignment=True to choose a new assignment."
            )
            return []
        if existing_assignment is not None:
            print(
                f"Current assignment for Discord user {discordUniqueID} "
                f"({discordDisplayName}): Hampalyzer player "
                f"{assigned_player_name} [{assigned_player_id}]; "
                "choose a suggestion to replace it."
            )

        rows = connection.execute(
            """SELECT p.player_id, p.player_name, g.parsedlog, g.match_date
               FROM players AS p
               JOIN games AS g ON g.parsedlog = p.parsedlog
               WHERE p.player_id IS NOT NULL AND trim(p.player_id) != ''
                 AND p.player_name IS NOT NULL AND trim(p.player_name) != ''
                 AND g.parsedlog IS NOT NULL AND trim(g.parsedlog) != ''
               ORDER BY CASE WHEN g.match_date IS NULL THEN 1 ELSE 0 END,
                        g.match_date DESC, g.parsedlog DESC"""
        ).fetchall()
        try:
            elo_rows = connection.execute(
                "SELECT player_id, elo FROM player_elo"
            ).fetchall()
        except sqlite3.OperationalError as error:
            if "no such table: player_elo" not in str(error).casefold():
                raise
            elo_rows = []

    elo_by_player_id = {
        str(player_id).removesuffix(".html"): float(elo)
        for player_id, elo in elo_rows
    }

    best_by_player_id: dict[str, tuple[float, int, str, str, str]] = {}
    for recency, (stored_id, player_name, parsedlog, _match_date) in enumerate(rows):
        player_id = str(stored_id).removesuffix(".html")
        if not player_id:
            continue

        matching_name = max(
            ((match_quality(name, str(player_name)), name) for _, name in discord_names),
            default=(0.0, ""),
        )
        quality, matched_discord_name = matching_name
        current = best_by_player_id.get(player_id)
        if current is None or quality > current[0]:
            best_by_player_id[player_id] = (
                quality,
                recency,
                str(player_name),
                matched_discord_name,
                str(parsedlog),
            )

    ordered_matches = sorted(
        best_by_player_id.items(),
        key=lambda item: (-item[1][0], item[1][1], item[0]),
    )[:SUGGESTION_LIMIT]
    suggestions: list[PlayerSuggestion] = [
        {
            "player_id": player_id,
            "player_name": details[2],
            "match_quality": details[0],
            "elo": elo_by_player_id.get(player_id),
            "matched_discord_name": details[3],
            "example_match_url": (
                f"{HAMPALYZER_ROOT}parsedlogs/{quote(details[4], safe='-')}/"
            ),
        }
        for player_id, details in ordered_matches
    ]

    print(
        f"\nHampalyzer player ID suggestions for {discordDisplayName!r} "
        f"(Discord username: {discordUsername!r}, ID: {discordUniqueID}):"
    )
    if not suggestions:
        print("  No players with Hampalyzer IDs were found in the database.")
        return suggestions

    for index, suggestion in enumerate(suggestions, start=1):
        elo = suggestion["elo"]
        elo_text = f"ELO {elo:.0f}" if elo is not None else "ELO unavailable"
        print(
            f"  {index}. {suggestion['player_name']} "
            f"[{suggestion['player_id']}] "
            f"({elo_text}; matched {suggestion['matched_discord_name']}; "
            f"score {suggestion['match_quality']:.2f})\n"
            f"     Example match: {suggestion['example_match_url']}"
        )

    while True:
        choice = input(
            f"Choose a suggestion (1-{len(suggestions)}) or 's' to skip: "
        ).strip().casefold()
        if choice == "s":
            print("Skipped; no Discord player ID mapping was changed.")
            return suggestions
        if choice.isdigit() and 1 <= int(choice) <= len(suggestions):
            selected = suggestions[int(choice) - 1]
            break
        print(f"Enter a number from 1 to {len(suggestions)}, or 's' to skip.")

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS DISCORD_USERS (
                   discordUniqueID TEXT PRIMARY KEY,
                   playerID TEXT NOT NULL
               )"""
        )
        connection.execute(
            """INSERT INTO DISCORD_USERS (discordUniqueID, playerID)
               VALUES (?, ?)
               ON CONFLICT(discordUniqueID) DO UPDATE SET
                   playerID = excluded.playerID""",
            (str(discordUniqueID), selected["player_id"]),
        )
    print(
        f"Assigned Discord user {discordUniqueID} to Hampalyzer player "
        f"{selected['player_id']} ({selected['player_name']})."
    )
    return suggestions


def main() -> int:
    """Run a sample lookup for Wheaties' Discord account."""
    try_assign_player_id(
        discordDisplayName="wheaties",
        discordUsername="elderlyamir",
        discordUniqueID=700890663385956393,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
