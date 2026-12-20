"""Refresh recent Hampalyzer games and recalculate recent-form Elo ratings."""

from pathlib import Path

from tfc_player_rankings.paths import DEFAULT_DATABASE


def refresh_latest_rankings(
    database_path: str | Path = DEFAULT_DATABASE,
    last_games: int = 750,
) -> None:
    """Incrementally scrape new games, then rerank with a recent-games pass."""
    from tfc_player_rankings.hampalyzer_scraper import main as scrape_main
    from tfc_player_rankings.player_ranker import main as ranker_main

    database_argument = str(database_path)
    print(f"Refreshing recent Hampalyzer games into {database_argument}...")
    scrape_result = scrape_main(["--db", database_argument])
    if scrape_result != 0:
        raise RuntimeError(
            f"Hampalyzer scraper failed with exit code {scrape_result}; ranking was not run."
        )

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
