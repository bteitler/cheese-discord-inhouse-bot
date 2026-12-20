"""Paths shared by tools in the tfc_player_rankings package."""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATABASE = PROJECT_ROOT / "hampalyzer.sqlite3"
