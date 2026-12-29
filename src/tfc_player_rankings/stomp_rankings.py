"""Rank players by their average winning score ratio over a recent date window."""

from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tfc_player_rankings.paths import DEFAULT_DATABASE


def _game_date(value: str | None) -> date | None:
    """Parse the date portion of the scraper's ISO date/time values."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None


def stomp_rankings(
    database_path: str | Path, days: int = 180, min_wins: int = 10
) -> list[dict[str, Any]]:
    """Return players ordered by mean per-game ratio across their wins."""
    if days < 1:
        raise ValueError("days must be a positive integer")
    if min_wins < 1:
        raise ValueError("min_wins must be a positive integer")
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=days)
    stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "name": "", "player_id": "", "wins": 0,
            "team_score": 0, "enemy_score": 0, "game_ratios": [],
        }
    )
    with sqlite3.connect(database_path) as connection:
        game_rows = connection.execute(
            """SELECT g.parsedlog, g.match_date, g.team1_score, g.team2_score,
                      p.team_number, p.player_name, p.player_id
               FROM games AS g JOIN players AS p ON p.parsedlog = g.parsedlog
               WHERE g.server = 'Inhouse'
               ORDER BY g.parsedlog"""
        ).fetchall()

    by_game: dict[str, dict[str, Any]] = {}
    for parsedlog, match_date, score1, score2, team, name, player_id in game_rows:
        parsed_date = _game_date(match_date)
        if parsed_date is None or parsed_date < cutoff or team not in (1, 2) or not name:
            continue
        game = by_game.setdefault(parsedlog, {"scores": (score1, score2), 1: [], 2: []})
        normalized_id = player_id.removesuffix(".html") if player_id else ""
        identity = f"id:{normalized_id}" if normalized_id else f"name:{name.casefold()}"
        game[team].append((identity, name, normalized_id))

    for game in by_game.values():
        if any(len({identity for identity, _, _ in game[team]}) != 4 for team in (1, 2)):
            continue
        score1, score2 = game["scores"]
        if score1 == 0 or score2 == 0 or score1 == score2:
            continue
        winning_team = 1 if score1 > score2 else 2
        team_score, enemy_score = (score1, score2) if winning_team == 1 else (score2, score1)
        game_ratio = float("inf") if enemy_score == 0 else team_score / enemy_score
        for identity, name, player_id in game[winning_team]:
            player = stats[identity]
            player["name"] = name
            player["player_id"] = player_id
            player["wins"] += 1
            player["team_score"] += team_score
            player["enemy_score"] += enemy_score
            player["game_ratios"].append(game_ratio)

    result = [player for player in stats.values() if player["wins"] >= min_wins]
    for player in result:
        ratios = player["game_ratios"]
        player["ratio"] = (
            float("inf") if any(ratio == float("inf") for ratio in ratios)
            else sum(ratios) / len(ratios)
        )
    return sorted(
        result,
        key=lambda player: (-player["ratio"], -player["wins"], player["name"].casefold()),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=720, help="include games in the last X days (default: 90)")
    parser.add_argument("--min-wins", type=int, default=10, help="minimum wins required to be ranked (default: 10)")
    parser.add_argument("--db", default=DEFAULT_DATABASE, help=f"SQLite database path (default: {DEFAULT_DATABASE})")
    args = parser.parse_args(argv)
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")
    try:
        ranking = stomp_rankings(database_path, args.days, args.min_wins)
    except (sqlite3.Error, ValueError) as error:
        parser.error(f"Could not calculate stomp rankings: {error}")

    print(f"STOMP RANKINGS | Last {args.days} days | Wins only | Minimum {args.min_wins} wins")
    # Every won game contributes once to the period-wide baseline and stomp list.
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """SELECT g.parsedlog, g.match_date, g.team1_score, g.team2_score, g.url,
                      COUNT(DISTINCT CASE WHEN p.team_number = 1
                           THEN COALESCE(NULLIF(p.player_id, ''), lower(p.player_name)) END),
                      COUNT(DISTINCT CASE WHEN p.team_number = 2
                           THEN COALESCE(NULLIF(p.player_id, ''), lower(p.player_name)) END)
               FROM games AS g LEFT JOIN players AS p ON p.parsedlog = g.parsedlog
               WHERE g.server = 'Inhouse'
               GROUP BY g.parsedlog"""
        ).fetchall()
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=args.days)
    period_ratios = []
    stomps = []
    for parsedlog, match_date, score1, score2, url, team1_count, team2_count in rows:
        parsed_date = _game_date(match_date)
        if (
            parsed_date is None
            or parsed_date < cutoff
            or team1_count != 4
            or team2_count != 4
            or score1 == 0
            or score2 == 0
            or score1 == score2
        ):
            continue
        winner_score, loser_score = (score1, score2) if score1 > score2 else (score2, score1)
        ratio = winner_score / loser_score
        period_ratios.append(ratio)
        stomps.append((ratio, match_date, winner_score, loser_score, url))
    average = sum(period_ratios) / len(period_ratios) if period_ratios else None
    average_label = "N/A" if average is None else ("INF" if average == float("inf") else f"{average:.2f}x")
    print(f"Period average win ratio: {average_label} ({len(period_ratios)} won games)")
    if not ranking:
        print("No players meet the minimum wins requirement in this date range.")
    else:
        rows = [
            (
                str(index), player["name"], str(player["wins"]),
                "INF" if player["ratio"] == float("inf") else f"{player['ratio']:.2f}x",
            )
            for index, player in enumerate(ranking, 1)
        ]
        headers = ("#", "Player", "Wins", "Avg win score ratio")
        widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) for i in range(len(headers))]
        print(
            f"{headers[0]:>{widths[0]}}  {headers[1]:<{widths[1]}}  "
            f"{headers[2]:>{widths[2]}}  {headers[3]:>{widths[3]}}"
        )
        print("  ".join("-" * width for width in widths))
        for row in rows:
            print(
                f"{row[0]:>{widths[0]}}  {row[1]:<{widths[1]}}  "
                f"{row[2]:>{widths[2]}}  {row[3]:>{widths[3]}}"
            )

    print("\nTOP 10 STOMPS | Highest game score ratios")
    top_stomps = sorted(stomps, key=lambda game: (-game[0], game[1]))[:10]
    if not top_stomps:
        print("No eligible nonzero-score games in this date range.")
        return 0
    stomp_rows = [
        (str(index), str(game_date), f"{winner}:{loser}", f"{ratio:.2f}x", url)
        for index, (ratio, game_date, winner, loser, url) in enumerate(top_stomps, 1)
    ]
    stomp_headers = ("#", "Date", "Score", "Ratio", "Parsed log")
    stomp_widths = [
        max(len(stomp_headers[i]), *(len(row[i]) for row in stomp_rows))
        for i in range(len(stomp_headers) - 1)
    ]
    print(
        f"{stomp_headers[0]:>{stomp_widths[0]}}  {stomp_headers[1]:<{stomp_widths[1]}}  "
        f"{stomp_headers[2]:>{stomp_widths[2]}}  {stomp_headers[3]:>{stomp_widths[3]}}  "
        f"{stomp_headers[4]}"
    )
    print("  ".join("-" * width for width in stomp_widths) + "  " + "-" * len(stomp_headers[4]))
    for row in stomp_rows:
        print(
            f"{row[0]:>{stomp_widths[0]}}  {row[1]:<{stomp_widths[1]}}  "
            f"{row[2]:>{stomp_widths[2]}}  {row[3]:>{stomp_widths[3]}}  {row[4]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
