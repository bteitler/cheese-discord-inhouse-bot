"""Show Discord and Hampalyzer details for a hardcoded group of players."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import discord
from dotenv import load_dotenv
from tfc_player_rankings.paths import DEFAULT_DATABASE
from tfc_player_rankings.player_ranker import HAMPALYZER_ROOT
from tfc_player_rankings.team_builder import match_quality


INHOUSE_SERVER_ID = 394930149306662914
PICKUP_CHANNEL_NAME = "hampalyzer-dev"
PLAYER_NAMES = "nick, Hampster, Cheese, DougTCK, catchon, r0flz, klumy, wheaties"
MINIMUM_NAME_MATCH = 0.70
MESSAGE_SCAN_LIMIT = 500
MESSAGE_SCAN_WINDOW_HOURS = 6

def parse_player_names(value: str = PLAYER_NAMES) -> list[str]:
    return [name.strip() for name in value.split(",") if name.strip()]


def match_recent_members(
    player_names: list[str],
    seen_members: list[dict[str, object]],
) -> dict[str, dict[str, object] | None]:
    """Match requested player names to unique recent Discord authors."""
    result: dict[str, dict[str, object] | None] = {}
    for player_name in player_names:
        scored_members = [
            (
                max(
                    match_quality(player_name, str(member["display_name"])),
                    match_quality(player_name, str(member["username"])),
                ),
                member,
            )
            for member in seen_members
        ]
        if not scored_members:
            result[player_name] = None
            continue

        best_score = max(score for score, _member in scored_members)
        best_members = [
            member
            for score, member in scored_members
            if abs(score - best_score) < 1e-9
        ]
        if best_score < MINIMUM_NAME_MATCH or len(best_members) != 1:
            result[player_name] = None
        else:
            result[player_name] = best_members[0]
    return result


def load_player_details(
    player_names: list[str],
    member_by_player: dict[str, dict[str, object] | None],
    database_path: str | Path = DEFAULT_DATABASE,
) -> list[dict[str, str]]:
    """Read Discord assignments, ELO, and each player's latest parsedlog."""
    output: list[dict[str, str]] = []
    with sqlite3.connect(database_path) as connection:
        for player_name in player_names:
            member = member_by_player.get(player_name)
            row = {
                "requested_name": player_name,
                "discord_display_name": "unknown",
                "discord_id": "unknown",
                "player_id": "unknown",
                "elo": "unknown",
                "latest_match": "unknown",
            }
            if member is None:
                output.append(row)
                continue

            discord_id = str(member["discord_id"])
            row["discord_display_name"] = str(member["display_name"])
            row["discord_id"] = discord_id

            try:
                assignment = connection.execute(
                    "SELECT playerID FROM DISCORD_USERS WHERE discordUniqueID = ?",
                    (discord_id,),
                ).fetchone()
            except sqlite3.OperationalError as error:
                if "no such table: discord_users" not in str(error).casefold():
                    raise
                assignment = None
            if assignment is None:
                output.append(row)
                continue

            player_id = str(assignment[0])
            row["player_id"] = player_id
            try:
                elo = connection.execute(
                    """SELECT elo FROM player_elo
                       WHERE lower(replace(player_id, '.html', '')) = lower(?)
                       LIMIT 1""",
                    (player_id,),
                ).fetchone()
            except sqlite3.OperationalError as error:
                if "no such table: player_elo" not in str(error).casefold():
                    raise
                elo = None
            if elo is not None:
                row["elo"] = f"{float(elo[0]):.0f}"

            latest_game = connection.execute(
                """SELECT g.parsedlog, g.match_date, g.url
                   FROM players AS p
                   JOIN games AS g ON g.parsedlog = p.parsedlog
                   WHERE lower(replace(p.player_id, '.html', '')) = lower(?)
                   ORDER BY CASE WHEN g.match_date IS NULL THEN 1 ELSE 0 END,
                            g.match_date DESC, g.parsedlog DESC
                   LIMIT 1""",
                (player_id,),
            ).fetchone()
            if latest_game is not None:
                parsedlog, match_date, game_url = latest_game
                if not game_url:
                    game_url = (
                        f"{HAMPALYZER_ROOT}parsedlogs/"
                        f"{quote(str(parsedlog), safe='-')}/"
                    )
                row["latest_match"] = f"{match_date or 'date unknown'} | {game_url}"

            output.append(row)
    return output


def print_player_details(rows: list[dict[str, str]]) -> None:
    columns = (
        ("Player", "requested_name"),
        ("Discord display name", "discord_display_name"),
        ("Discord ID", "discord_id"),
        ("Player ID", "player_id"),
        ("ELO", "elo"),
    )
    widths = {
        key: max(len(header), *(len(row[key]) for row in rows))
        for header, key in columns
    }
    print("\nInhouse team lookup")
    print("  ".join(header.ljust(widths[key]) for header, key in columns))
    print("  ".join("-" * widths[key] for _header, key in columns))
    for row in rows:
        print("  ".join(row[key].ljust(widths[key]) for _header, key in columns))
        print(f"  Most recent parsedlog: {row['latest_match']}")


async def collect_recent_members() -> list[dict[str, object]]:
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    client = discord.Client(intents=intents)
    collected: list[dict[str, object]] = []
    completed = False

    @client.event
    async def on_ready() -> None:
        nonlocal completed
        if completed:
            return
        completed = True
        print(
            f"[debug] Discord ready as {client.user}; guilds visible to bot: "
            f"{', '.join(f'{guild.name} ({guild.id})' for guild in client.guilds)}",
            flush=True,
        )
        try:
            guild = client.get_guild(INHOUSE_SERVER_ID)
            if guild is None:
                raise RuntimeError(
                    f"The bot is not connected to guild {INHOUSE_SERVER_ID}. "
                    "Check that this bot is invited to inhouse and that the ID is correct."
                )
            channel = discord.utils.get(guild.text_channels, name=PICKUP_CHANNEL_NAME)
            if channel is None:
                available = ", ".join(channel.name for channel in guild.text_channels)
                raise RuntimeError(
                    f"Could not find #{PICKUP_CHANNEL_NAME} in inhouse. "
                    f"Text channels visible to the bot: {available or '(none)'}"
                )
            if guild.me is None:
                raise RuntimeError("Could not identify this bot as a member of inhouse.")
            permissions = channel.permissions_for(guild.me)
            print(
                f"[debug] Found #{channel.name} (channel ID {channel.id}); "
                f"view_channel={permissions.view_channel}, "
                f"read_message_history={permissions.read_message_history}, "
                f"message_content_intent={intents.message_content}",
                flush=True,
            )
            if not permissions.view_channel or not permissions.read_message_history:
                raise RuntimeError(
                    f"The bot needs View Channel and Read Message History in #{channel.name}."
                )

            cutoff = datetime.now(timezone.utc) - timedelta(
                hours=MESSAGE_SCAN_WINDOW_HOURS
            )
            latest_by_id: dict[int, dict[str, object]] = {}
            print(
                f"\nMessages checked in #{PICKUP_CHANNEL_NAME} "
                f"(up to the latest {MESSAGE_SCAN_LIMIT} from the last "
                f"{MESSAGE_SCAN_WINDOW_HOURS} hours):",
                flush=True,
            )
            message_count = 0
            async for message in channel.history(
                limit=MESSAGE_SCAN_LIMIT,
                after=cutoff,
            ):
                message_count += 1
                author = message.author
                display_name = getattr(author, "display_name", author.name)
                print(
                    f"[{message.created_at.isoformat()}] {display_name} "
                    f"(@{author.name}, ID {author.id})",
                    flush=True,
                )
                print(f"  {message.content or '[no text content]'}", flush=True)
                for attachment in message.attachments:
                    print(
                        f"  [attachment] {attachment.filename}: {attachment.url}",
                        flush=True,
                    )
                if author.bot:
                    print("  [bot account; excluded from player matching]", flush=True)
                    continue

                prior = latest_by_id.get(author.id)
                if prior is None or message.created_at > prior["last_seen"]:
                    latest_by_id[author.id] = {
                        "discord_id": author.id,
                        "display_name": display_name,
                        "username": author.name,
                        "last_seen": message.created_at,
                    }
            collected.extend(latest_by_id.values())
            print(
                f"[debug] Read {message_count} messages; "
                f"found {len(latest_by_id)} distinct human authors.",
                flush=True,
            )
        except Exception:
            print("[error] Discord startup/history scan failed:", flush=True)
            traceback.print_exc()
        finally:
            await client.close()

    @client.event
    async def on_error(event_method: str, *args: object, **kwargs: object) -> None:
        print(f"[error] Unhandled Discord event error in {event_method}:", flush=True)
        traceback.print_exc()

    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN is not set.")
    print("[debug] Connecting to Discord...", flush=True)
    try:
        await client.start(token)
    except Exception:
        print("[error] Discord connection failed:", flush=True)
        traceback.print_exc()
        raise
    return collected


async def run() -> None:
    player_names = parse_player_names()
    seen_members = await collect_recent_members()
    member_by_player = match_recent_members(player_names, seen_members)
    rows = load_player_details(player_names, member_by_player)
    print_player_details(rows)


def main() -> int:
    load_dotenv(Path(__file__).resolve().parent / ".env")
    try:
        asyncio.run(run())
    except Exception:
        print("[error] Team lookup test failed:", flush=True)
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
