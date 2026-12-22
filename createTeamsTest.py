"""Show Discord and Hampalyzer details for a hardcoded group of players."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import unicodedata
from urllib.parse import quote

import discord
from dotenv import load_dotenv
from tfc_player_rankings.paths import DEFAULT_DATABASE
from tfc_player_rankings.player_ranker import HAMPALYZER_ROOT, INITIAL_ELO
from tfc_player_rankings.team_builder import best_team_split


INHOUSE_SERVER_ID = 394930149306662914
PICKUP_CHANNEL_NAME = "tfc-pickup-na"
PLAYER_NAMES = "nick, Hampster, Cheese, DougTCK, catchon, r0flz, klumy, masz"
MESSAGE_SCAN_WINDOW_HOURS = 24


def normalize_name(value: str) -> str:
    """Normalize whitespace and case while preserving exact name matching."""
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


_VISUAL_LATIN_LOOKALIKES = str.maketrans({
    # Common Cyrillic and Greek characters that are often used in Latin-looking
    # Discord names. Keep this as a fallback so ordinary exact matches win first.
    "а": "a", "в": "b", "с": "c", "е": "e", "һ": "h", "і": "i",
    "ј": "j", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p",
    "ѕ": "s", "т": "t", "х": "x", "у": "y", "ԁ": "d", "ԛ": "q",
    "α": "a", "β": "b", "ε": "e", "ζ": "z", "η": "h", "ι": "i",
    "κ": "k", "μ": "m", "ν": "n", "ο": "o", "ρ": "p", "τ": "t",
    "υ": "y", "χ": "x",
})


def normalize_name_for_fallback(value: str) -> str:
    """Fold invisible marks and common Latin-looking Unicode confusables."""
    decomposed = unicodedata.normalize("NFKD", value).casefold().translate(
        _VISUAL_LATIN_LOOKALIKES
    )
    visible = "".join(
        character
        for character in decomposed
        if unicodedata.category(character) not in {"Mn", "Me", "Cf"}
    )
    return " ".join(visible.split())


def parse_player_names(value: str = PLAYER_NAMES) -> list[str]:
    return [name.strip() for name in value.split(",") if name.strip()]


def match_recent_members(
    player_names: list[str],
    seen_members: list[dict[str, object]],
) -> dict[str, dict[str, object] | None]:
    """Match requested player names to unique recent Discord authors."""
    result: dict[str, dict[str, object] | None] = {}
    for player_name in player_names:
        mention_match = re.fullmatch(r"<@!?(\d+)>", player_name)
        requested_id = mention_match.group(1) if mention_match else (
            player_name if player_name.isdigit() else None
        )
        if requested_id is not None:
            matched_members = [
                member
                for member in seen_members
                if str(member["discord_id"]) == requested_id
            ]
            result[player_name] = matched_members[0] if len(matched_members) == 1 else None
            continue

        normalized_player_name = normalize_name(player_name)
        matched_members = [
            member
            for member in seen_members
            if normalized_player_name in {
                normalize_name(str(member["display_name"])),
                normalize_name(str(member["username"])),
            }
        ]
        if not matched_members:
            fallback_name = normalize_name_for_fallback(player_name)
            matched_members = [
                member
                for member in seen_members
                if fallback_name in {
                    normalize_name_for_fallback(str(member["display_name"])),
                    normalize_name_for_fallback(str(member["username"])),
                }
            ]
            if matched_members:
                candidate_ids = ", ".join(
                    str(member["discord_id"]) for member in matched_members
                )
                print(
                    f"[debug] Unicode fallback matched {player_name!r} to "
                    f"Discord ID(s): {candidate_ids}.",
                    flush=True,
                )
        if len(matched_members) > 1:
            candidates = "; ".join(
                f"{member['display_name']} (@{member['username']}, "
                f"Discord ID {member['discord_id']}, "
                f"last seen {member.get('last_seen', 'not available')})"
                for member in matched_members
            )
            print(
                f"[debug] Ambiguous exact name match for {player_name!r}; "
                f"candidates: {candidates}",
                flush=True,
            )
        if len(matched_members) == 1:
            result[player_name] = matched_members[0]
            continue

        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        recent_matches: list[tuple[datetime, dict[str, object]]] = []
        for member in matched_members:
            last_seen = member.get("last_seen")
            if not isinstance(last_seen, datetime):
                continue
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            if last_seen >= cutoff:
                recent_matches.append((last_seen, member))

        if recent_matches:
            most_recent_time = max(last_seen for last_seen, _ in recent_matches)
            most_recent_matches = [
                member
                for last_seen, member in recent_matches
                if last_seen == most_recent_time
            ]
            result[player_name] = (
                most_recent_matches[0] if len(most_recent_matches) == 1 else None
            )
            if result[player_name] is not None:
                selected = result[player_name]
                print(
                    f"[debug] Resolved {player_name!r} to "
                    f"{selected['display_name']} (@{selected['username']}, "
                    f"Discord ID {selected['discord_id']}) from the most recent "
                    f"message at {most_recent_time.isoformat()}.",
                    flush=True,
                )
            else:
                tied_ids = ", ".join(
                    str(member["discord_id"]) for member in most_recent_matches
                )
                print(
                    f"[debug] Could not disambiguate {player_name!r}: multiple "
                    f"candidates share the latest timestamp {most_recent_time.isoformat()} "
                    f"(Discord IDs: {tied_ids}).",
                    flush=True,
                )
        else:
            result[player_name] = None
            if len(matched_members) > 1:
                print(
                    f"[debug] Could not disambiguate {player_name!r}: none of the "
                    "matching candidates has a message timestamp within the last 24 hours.",
                    flush=True,
                )
    return result


def load_player_details(
    player_names: list[str],
    member_by_player: dict[str, dict[str, object] | None],
    database_path: str | Path = DEFAULT_DATABASE,
) -> list[dict[str, str]]:
    """Read Discord assignments, ELO, and each player's latest parsedlog."""
    player_id_by_name = load_player_assignments(
        player_names,
        member_by_player,
        database_path,
    )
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
            player_id = player_id_by_name.get(player_name)
            if player_id is None:
                output.append(row)
                continue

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


def load_player_assignments(
    player_names: list[str],
    member_by_player: dict[str, dict[str, object] | None],
    database_path: str | Path = DEFAULT_DATABASE,
) -> dict[str, str | None]:
    """Load only Discord-to-player ID mappings without querying ELO data."""
    discord_ids = {
        str(member["discord_id"])
        for member in member_by_player.values()
        if member is not None
    }
    if not discord_ids:
        return {player_name: None for player_name in player_names}

    placeholders = ", ".join("?" for _ in discord_ids)
    with sqlite3.connect(database_path) as connection:
        try:
            assignment_rows = connection.execute(
                f"SELECT discordUniqueID, playerID FROM DISCORD_USERS "
                f"WHERE discordUniqueID IN ({placeholders})",
                tuple(discord_ids),
            ).fetchall()
        except sqlite3.OperationalError as error:
            if "no such table: discord_users" not in str(error).casefold():
                raise
            assignment_rows = []

    player_id_by_discord_id = {
        str(discord_id): str(player_id)
        for discord_id, player_id in assignment_rows
    }
    assignments: dict[str, str | None] = {}
    for player_name in player_names:
        member = member_by_player.get(player_name)
        assignments[player_name] = (
            player_id_by_discord_id.get(str(member["discord_id"]))
            if member is not None
            else None
        )
    return assignments


def print_player_details(rows: list[dict[str, str]]) -> None:
    columns = (
        ("Player", "requested_name"),
        ("Discord ID", "discord_id"),
        ("Player ID", "player_id"),
        ("ELO", "elo"),
        ("Most recent parsedlog", "latest_match"),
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


def build_balanced_teams(
    rows: list[dict[str, str]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Build the most balanced 4v4 split for eight fully mapped players."""
    if len(rows) != 8:
        raise ValueError(f"Expected 8 players, received {len(rows)}.")

    if any(row["discord_id"] == "unknown" or row["player_id"] == "unknown" for row in rows):
        raise ValueError("Every player needs a Discord and player ID mapping.")

    if len({row["discord_id"] for row in rows}) != 8:
        raise ValueError("The player list did not resolve to 8 unique Discord IDs.")
    if len({row["player_id"] for row in rows}) != 8:
        raise ValueError("The Discord IDs did not map to 8 unique player IDs.")

    players: list[dict[str, object]] = []
    for row in rows:
        elo_defaulted = row["elo"] == "unknown"
        players.append({
            "discord_display_name": row["discord_display_name"],
            "elo": INITIAL_ELO if elo_defaulted else float(row["elo"]),
            "elo_defaulted": elo_defaulted,
        })

    return best_team_split(players)


def print_balanced_teams(rows: list[dict[str, str]]) -> None:
    """Build and print a balanced split when all eight players are mapped."""
    try:
        team_one, team_two = build_balanced_teams(rows)
    except ValueError as error:
        print(f"\nNot creating teams: {error}")
        return

    print("\nMost balanced teams by ELO")
    for label, team in (("TEAM 1", team_one), ("TEAM 2", team_two)):
        total_elo = sum(float(player["elo"]) for player in team)
        print(f"\n{label} — total ELO: {total_elo:.0f}")
        ordered_team = sorted(
            team,
            key=lambda item: (
                -float(item["elo"]),
                str(item["discord_display_name"]).casefold(),
            ),
        )
        name_width = max(len(str(player["discord_display_name"])) for player in ordered_team)
        # print(f"  {'Player':<{name_width}}  {'ELO':<8}")
        for player in ordered_team:
            default_marker = "*" if player["elo_defaulted"] else ""
            elo_text = f"{float(player['elo']):.0f}{default_marker}"
            print(
                f"  {str(player['discord_display_name']):<{name_width}}  "
                f"{elo_text:<8}"
            )
    if any(bool(player["elo_defaulted"]) for player in team_one + team_two):
        print(f"\n* No stored ELO was available; used the {INITIAL_ELO:.0f} starting rating.")


async def collect_recent_members(
    player_names: list[str],
) -> dict[str, dict[str, object] | None]:
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    client = discord.Client(intents=intents)
    member_by_player: dict[str, dict[str, object] | None] = {}
    completed = False

    @client.event
    async def on_ready() -> None:
        nonlocal completed, member_by_player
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
            latest_by_id: dict[int, dict[str, object]] = {}
            try:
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
                print(
                    f"\nMessages checked in #{PICKUP_CHANNEL_NAME} "
                    f"(all messages from the last {MESSAGE_SCAN_WINDOW_HOURS} "
                    "hours):",
                    flush=True,
                )
                message_count = 0
                async for message in channel.history(
                    limit=None,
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
                print(
                    f"[debug] Read {message_count} messages; "
                    f"found {len(latest_by_id)} distinct human authors.",
                    flush=True,
                )
            except Exception:
                print(
                    "[warning] Recent-channel scan failed; continuing with the "
                    "full inhouse member list:",
                    flush=True,
                )
                traceback.print_exc()

            member_by_player = match_recent_members(player_names, list(latest_by_id.values()))
            remaining_names = [
                name for name in player_names if member_by_player.get(name) is None
            ]
            if remaining_names:
                print(
                    f"[debug] {len(remaining_names)} player name(s) were not "
                    "matched from recent messages; checking all inhouse members.",
                    flush=True,
                )
                recent_match_ids = {
                    int(member["discord_id"])
                    for member in member_by_player.values()
                    if member is not None
                }
                all_members: list[dict[str, object]] = []
                member_count = 0
                async for member in guild.fetch_members(limit=None):
                    member_count += 1
                    if member.bot or member.id in recent_match_ids:
                        continue
                    all_members.append({
                        "discord_id": member.id,
                        "display_name": member.display_name,
                        "username": member.name,
                    })
                print(
                    f"[debug] Checked {member_count} inhouse members; "
                    f"considering {len(all_members)} unmatched human accounts.",
                    flush=True,
                )
                fallback_matches = match_recent_members(remaining_names, all_members)
                member_by_player.update(fallback_matches)
                for player_name in remaining_names:
                    member = fallback_matches.get(player_name)
                    if member is None:
                        print(
                            f"[debug] No Discord member name match for {player_name!r}.",
                            flush=True,
                        )
                    else:
                        print(
                            f"[debug] Matched {player_name!r} to "
                            f"{member['display_name']} (Discord ID {member['discord_id']}).",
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
    return member_by_player


async def run() -> None:
    player_names = parse_player_names()
    member_by_player = await collect_recent_members(player_names)
    rows = load_player_details(player_names, member_by_player)
    print_player_details(rows)
    print_balanced_teams(rows)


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
