"""Refresh recent Hampalyzer games and recalculate recent-form Elo ratings."""

from pathlib import Path

from tfc_player_rankings.paths import DEFAULT_DATABASE


def scrape_latest_games(database_path: str | Path = DEFAULT_DATABASE) -> None:
    """Run the Hampalyzer scraper's incremental (non-full) mode."""
    from tfc_player_rankings.hampalyzer_scraper import main as scrape_main

    database_argument = str(database_path)
    print(f"Refreshing recent Hampalyzer games into {database_argument}...")
    scrape_result = scrape_main(["--db", database_argument])
    if scrape_result != 0:
        raise RuntimeError(f"Hampalyzer scraper failed with exit code {scrape_result}.")


def refresh_latest_rankings(
    database_path: str | Path = DEFAULT_DATABASE,
    last_games: int = 750,
) -> None:
    """Incrementally scrape new games, then rerank with a recent-games pass."""
    from tfc_player_rankings.player_ranker import main as ranker_main

    database_argument = str(database_path)
    scrape_latest_games(database_path)

    print(f"Recalculating player ratings with --last-games {last_games}...")
    try:
        rank_result = ranker_main(
            ["--db", database_argument, "--last-games", str(last_games)]
        )
    except SystemExit as error:
        raise RuntimeError(
            f"Player ranker exited with code {error.code}."
        ) from error
    if rank_result != 0:
        raise RuntimeError(f"Player ranker failed with exit code {rank_result}.")


def review_recent_inhouse_game(
    database_path: str | Path = DEFAULT_DATABASE,
    nth_most_recent: int = 1,
    last_games: int = 750,
) -> dict[str, object] | None:
    """Calculate recent ratings without saving them and select one report."""
    from tfc_player_rankings.player_ranker import rank_database

    if nth_most_recent < 1:
        raise ValueError("nth_most_recent must be a positive integer")
    result = rank_database(
        database_path,
        last_games=last_games,
        persist_elo=False,
        inhouse_report_limit=nth_most_recent,
    )
    recent_reports = result[-1]
    if len(recent_reports) < nth_most_recent:
        return None
    return recent_reports[0]


def review_inhouse_game_by_parsedlog(
    parsedlog_id: str,
    database_path: str | Path = DEFAULT_DATABASE,
    last_games: int = 750,
) -> dict[str, object] | None:
    """Find a parsedlog in the recent-form reports without saving ELO."""
    from tfc_player_rankings.player_ranker import rank_database

    if not parsedlog_id:
        raise ValueError("parsedlog_id must not be empty")
    result = rank_database(
        database_path,
        last_games=last_games,
        persist_elo=False,
        inhouse_report_limit=last_games,
    )
    for report in result[-1]:
        if str(report["parsedlog"]).casefold() == parsedlog_id.casefold():
            return report
    return None
