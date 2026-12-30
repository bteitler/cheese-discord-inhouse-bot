"""A minimal Discord bot that replies to !hello in selected channels."""

import asyncio
import os
import re
import shlex
import sqlite3
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from urllib.parse import unquote, urlsplit

import discord
import createTeamsTest as teams_test
from dotenv import load_dotenv
from tfc_player_rankings.paths import DEFAULT_DATABASE
from tfc_player_rankings.player_ranker import (
    format_recent_inhouse_game,
    main as run_player_ranker,
)
from tfc_player_rankings.refresh import (
    refresh_latest_rankings,
    review_inhouse_game_by_parsedlog,
    review_recent_inhouse_game,
    scrape_latest_games,
)

PROJECT_ROOT = Path(__file__).resolve().parent

INHOUSE_SERVER_ID = 394930149306662914
ALLOWED_CHANNEL_NAMES = {"hampalyzer-dev", "cheesebot-dev", "tfc-pickup-na"}
ADMIN_CHANNEL_NAMES = {"hampalyzer-dev"}
PICKUP_CHANNEL_NAME = "tfc-pickup-na"
PICKUP_BOT_USER_ID = 837191260275736576
PICKING_ORDER_DM_USER_ID = 270636499190546432
PICKUP_HISTORY_HOURS = 24
AUTOTEAMS_COOLDOWN_SECONDS = 5
last_autoteams_response_at: float | None = None


def parse_pickup_names_line(line: str) -> list[str] | None:
    """Parse a pickup bot's single line of eight player names."""
    # Pickup bot messages may wrap the roster in a code block and place the
    # closing fence directly after the final name.
    line = line.strip().strip("`").strip()
    if "," in line:
        names = [name.strip() for name in line.split(",")]
    else:
        try:
            names = shlex.split(line)
        except ValueError:
            return None
    if len(names) != 8 or any(not name for name in names):
        return None
    return names


def pickup_message_texts(message: discord.Message) -> list[str]:
    """Return plain and embedded text that may contain a pickup roster."""
    texts = [message.content] if message.content else []
    for embed in message.embeds:
        parts = [embed.title or "", embed.description or ""]
        for field in embed.fields:
            parts.extend((field.name, field.value))
        if embed.footer and embed.footer.text:
            parts.append(embed.footer.text)
        texts.append("\n".join(part for part in parts if part))
    return texts


async def find_latest_full_pickup_names(guild: discord.Guild) -> list[str]:
    """Get the newest full pickup roster posted by the configured pickup bot."""
    channel = discord.utils.get(guild.text_channels, name=PICKUP_CHANNEL_NAME)
    if channel is None:
        raise ValueError(f"Could not find #{PICKUP_CHANNEL_NAME} in inhouse.")

    cutoff = discord.utils.utcnow() - timedelta(hours=PICKUP_HISTORY_HOURS)
    async for pickup_message in channel.history(
        limit=None,
        after=cutoff,
        oldest_first=False,
    ):
        if pickup_message.author.id != PICKUP_BOT_USER_ID:
            continue
        found_full_roster_marker = False
        for text in pickup_message_texts(pickup_message):
            lines = text.splitlines()
            for index, line in enumerate(lines[:-1]):
                if line.strip() != "Players (8/8)":
                    continue
                found_full_roster_marker = True
                names_line_index = index + 1
                while (
                    names_line_index < len(lines)
                    and lines[names_line_index].strip() in {"", "```", "~~~"}
                ):
                    names_line_index += 1
                if names_line_index < len(lines):
                    names = parse_pickup_names_line(lines[names_line_index])
                    if names is not None:
                        return names
        if found_full_roster_marker:
            raise ValueError(
                "The newest full pickup message from the configured bot has "
                "a roster line that does not parse as exactly 8 names."
            )

    raise ValueError(
        f"No complete pickup roster from the configured bot was found in "
        f"#{PICKUP_CHANNEL_NAME} during the last {PICKUP_HISTORY_HOURS} hours."
    )


async def add_recent_pickup_activity(
    guild: discord.Guild,
    member_records: list[dict[str, object]],
) -> None:
    """Attach each member's latest pickup-channel message time from 24 hours."""
    channel = discord.utils.get(guild.text_channels, name=PICKUP_CHANNEL_NAME)
    if channel is None:
        raise ValueError(f"Could not find #{PICKUP_CHANNEL_NAME} in inhouse.")

    members_by_id = {int(member["discord_id"]): member for member in member_records}
    cutoff = discord.utils.utcnow() - timedelta(hours=24)
    scanned_messages = 0
    matched_authors: set[int] = set()
    async for pickup_message in channel.history(
        limit=None,
        after=cutoff,
        oldest_first=False,
    ):
        scanned_messages += 1
        if pickup_message.author.bot:
            continue
        member_record = members_by_id.get(pickup_message.author.id)
        if member_record is None:
            continue
        current_last_seen = member_record.get("last_seen")
        if (
            not isinstance(current_last_seen, datetime)
            or pickup_message.created_at > current_last_seen
        ):
            member_record["last_seen"] = pickup_message.created_at
        matched_authors.add(pickup_message.author.id)

    print(
        f"[!balanceteams] Scanned {scanned_messages} messages in "
        f"#{PICKUP_CHANNEL_NAME} over the last 24 hours; found activity from "
        f"{len(matched_authors)} inhouse members.",
        flush=True,
    )


def normalize_player_id(value: str) -> str | None:
    """Convert a Hampalyzer ID, bare number, or legacy Steam ID to p<number>."""
    player_match = re.fullmatch(r"p(\d{3,})", value, flags=re.IGNORECASE)
    if player_match:
        return f"p{player_match.group(1)}"

    bare_player_match = re.fullmatch(r"\d{3,16}", value)
    if bare_player_match:
        return f"p{value}"

    steam_match = re.fullmatch(
        r"STEAM_\d+[:;]\d+[:;](\d+)", value, flags=re.IGNORECASE
    )
    if steam_match and len(steam_match.group(1)) >= 3:
        return f"p{steam_match.group(1)}"
    return None


def parse_setplayerid_arguments(arguments: str) -> tuple[str, str]:
    """Return (member query, canonical player ID), allowing either order."""
    try:
        parts = shlex.split(arguments)
    except ValueError as error:
        raise ValueError(f"Could not parse command arguments: {error}") from error

    id_matches = [
        (index, normalize_player_id(part))
        for index, part in enumerate(parts)
        if normalize_player_id(part) is not None
    ]
    if len(id_matches) != 1:
        raise ValueError(
            "Provide exactly one valid player ID (p followed by at least 3 digits, "
            "a 3-16 digit player number, or a STEAM_ID such as STEAM_0:1:514446165)."
        )

    id_index, player_id = id_matches[0]
    member_query = " ".join(part for index, part in enumerate(parts) if index != id_index)
    if not member_query:
        raise ValueError("Provide a Discord member name, mention, or user ID as well.")
    assert player_id is not None
    return member_query, player_id


def normalize_member_name(value: str) -> str:
    return " ".join(value.split()).casefold()


async def resolve_guild_member(
    guild: discord.Guild,
    member_query: str,
) -> tuple[discord.Member | None, list[discord.Member]]:
    """Resolve a user ID/mention first, then try an exact guild name match."""
    mention_match = re.fullmatch(r"<@!?(\d+)>", member_query)
    user_id = mention_match.group(1) if mention_match else (
        member_query if member_query.isdigit() else None
    )
    if user_id is not None:
        member = guild.get_member(int(user_id))
        if member is None:
            try:
                member = await guild.fetch_member(int(user_id))
            except discord.NotFound:
                return None, []
        return member, []

    normalized_query = normalize_member_name(member_query)
    exact_matches = [
        member
        async for member in guild.fetch_members(limit=None)
        if normalized_query in {
            normalize_member_name(member.display_name),
            normalize_member_name(member.name),
        }
    ]
    if len(exact_matches) == 1:
        return exact_matches[0], exact_matches
    return None, exact_matches


def save_player_assignment(discord_user_id: int, player_id: str) -> str | None:
    """Insert or replace the Discord user to Hampalyzer player ID mapping."""
    with sqlite3.connect(DEFAULT_DATABASE) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS DISCORD_USERS (
                   discordUniqueID TEXT PRIMARY KEY,
                   playerID TEXT NOT NULL
               )"""
        )
        existing = connection.execute(
            "SELECT playerID FROM DISCORD_USERS WHERE discordUniqueID = ?",
            (str(discord_user_id),),
        ).fetchone()
        connection.execute(
            """INSERT INTO DISCORD_USERS (discordUniqueID, playerID)
               VALUES (?, ?)
               ON CONFLICT(discordUniqueID) DO UPDATE SET
                   playerID = excluded.playerID""",
            (str(discord_user_id), player_id),
        )
    return str(existing[0]) if existing is not None else None


async def handle_setplayerid(message: discord.Message, arguments: str) -> None:
    if message.guild is None or message.guild.id != INHOUSE_SERVER_ID:
        await message.channel.send("This command is only available in the inhouse server.")
        return

    try:
        member_query, player_id = parse_setplayerid_arguments(arguments)
    except ValueError as error:
        await message.channel.send(
            f"{error}\nUsage: `!setplayerid <name|@user|discord ID> "
            "<pID|numeric player ID|STEAM_ID>`"
        )
        return

    try:
        member, ambiguous_matches = await resolve_guild_member(message.guild, member_query)
    except discord.HTTPException as error:
        print(f"[!setplayerid] Member lookup failed for {member_query!r}: {error}")
        await message.channel.send("Discord member lookup failed; see the bot console.")
        return

    if member is None:
        if ambiguous_matches:
            match_text = ", ".join(
                f"{candidate.display_name} (`{candidate.id}`)"
                for candidate in ambiguous_matches
            )
            await message.channel.send(
                f"The name `{member_query}` is ambiguous. Exact matches: {match_text}"
            )
        else:
            await message.channel.send(
                f"Could not find an inhouse member matching `{member_query}` exactly."
            )
        print(
            f"[!setplayerid] No unique member match for {member_query!r}; "
            f"no database change made."
        )
        return

    try:
        previous_player_id = await asyncio.to_thread(
            save_player_assignment,
            member.id,
            player_id,
        )
    except sqlite3.Error as error:
        print(
            f"[!setplayerid] Database update failed for {member.display_name} "
            f"({member.id}) -> {player_id}: {error}"
        )
        await message.channel.send("Database update failed; see the bot console.")
        return

    action = "replaced" if previous_player_id is not None else "added"
    print(
        f"[!setplayerid] {action} mapping: {member.display_name!r} "
        f"({member.id}) -> {player_id}"
        + (f" (previously {previous_player_id})" if previous_player_id else "")
        + f"; requested by {message.author} ({message.author.id}) "
        f"in #{message.channel.name}."
    )
    await message.channel.send(
        f"Mapped **{member.display_name}** (`{member.id}`) to `{player_id}`."
    )


def parse_balance_team_names(arguments: str) -> list[str]:
    """Parse eight comma-separated names or quoted whitespace-separated names."""
    if "," in arguments:
        names = []
        for part in arguments.split(","):
            part = part.strip()
            try:
                quoted_name = shlex.split(part)
            except ValueError as error:
                raise ValueError(f"Could not parse player names: {error}") from error
            names.append(quoted_name[0] if len(quoted_name) == 1 else part)
    else:
        try:
            names = shlex.split(arguments)
        except ValueError as error:
            raise ValueError(f"Could not parse player names: {error}") from error
    if any(not name for name in names):
        raise ValueError("Player names cannot be empty.")
    if len(names) != 8:
        raise ValueError(f"Expected 8 player names, received {len(names)}.")
    return names


def ordinal(value: int) -> str:
    if 10 <= value % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return f"{value}{suffix}"


def parse_review_argument(argument: str) -> tuple[str, int | str]:
    """Parse a review position or Hampalyzer parsedlog URL."""
    if argument.isdigit() and int(argument) > 0:
        return "position", int(argument)

    url_text = argument
    markdown_match = re.fullmatch(r"\[[^\]]+\]\((https://[^)]+)\)", url_text)
    if markdown_match:
        url_text = markdown_match.group(1)
    if url_text.startswith("<") and url_text.endswith(">"):
        url_text = url_text[1:-1]

    parsed_url = urlsplit(url_text)
    if parsed_url.scheme != "https" or parsed_url.hostname != "app.hampalyzer.com":
        raise ValueError("Expected a positive game number or a Hampalyzer parsedlog URL.")
    path_parts = [unquote(part) for part in parsed_url.path.split("/") if part]
    if len(path_parts) != 2 or path_parts[0] != "parsedlogs" or not path_parts[1]:
        raise ValueError("The URL must point to /parsedlogs/<parsedlog-id>/.")
    return "parsedlog", path_parts[1]


def create_balanced_teams_messages(
    rows: list[dict[str, str]],
    teams: tuple[list[dict[str, object]], list[dict[str, object]]],
) -> list[str]:
    """Format detailed team results as regular Discord messages."""
    header_blocks = ["**Balanced Inhouse Teams**"]
    for label, team in zip(("Team 1", "Team 2"), teams):
        total_elo = sum(float(player["elo"]) for player in team)
        ordered_team = sorted(
            team,
            key=lambda player: (
                -float(player["elo"]),
                str(player["discord_display_name"]).casefold(),
            ),
        )
        lines = [f"**{label} - total ELO: {total_elo:.0f}**"]
        lines.extend(
            f"- {player['discord_display_name']} - {float(player['elo']):.0f} ELO"
            f"{'*' if player['elo_defaulted'] else ''}"
            for player in ordered_team
        )
        header_blocks.append("\n".join(lines))
    if any(bool(player["elo_defaulted"]) for team in teams for player in team):
        header_blocks.append(f"* Missing stored ELO; using {teams_test.INITIAL_ELO:.0f}.")

    detail_lines = ["**Player details**"]
    for row in rows:
        elo = row["elo"]
        elo_text = (
            f"{teams_test.INITIAL_ELO:.0f} (default)"
            if elo == "unknown"
            else elo
        )
        if row["latest_match"] == "unknown":
            latest_match = "unknown"
        else:
            match_date, separator, match_url = row["latest_match"].partition(" | ")
            latest_match = (
                f"[{match_date}]({match_url})"
                if separator
                else row["latest_match"]
            )
        detail_lines.append(
            f"- **{row['requested_name']}** - Discord: "
            f"{row['discord_display_name']} (`{row['discord_id']}`); "
            f"Player ID: `{row['player_id']}`; ELO: {elo_text}; "
            f"Last game log: {latest_match}"
        )

    header = "\n\n".join(header_blocks)
    detail_chunks: list[str] = []
    current_detail = ""
    for line in detail_lines:
        candidate = f"{current_detail}\n{line}" if current_detail else line
        if len(candidate) > 1800 and current_detail:
            detail_chunks.append(current_detail)
            current_detail = f"**Player details (continued)**\n{line}"
        else:
            current_detail = candidate
    if current_detail:
        detail_chunks.append(current_detail)

    messages = [header]
    for detail_chunk in detail_chunks:
        if len(messages[-1]) + len(detail_chunk) + 2 <= 1900:
            messages[-1] += f"\n\n{detail_chunk}"
        else:
            messages.append(detail_chunk)
    return messages


def create_balanced_teams_summary(
    teams: tuple[list[dict[str, object]], list[dict[str, object]]],
) -> str:
    """Return one line of team names without showing ELO ratings."""
    team_names = [
        ", ".join(
            sorted(
                (str(player["discord_display_name"]) for player in team),
                key=str.casefold,
            )
        )
        for team in teams
    ]
    return f"**Team 1:** {team_names[0]} | **Team 2:** {team_names[1]}"


def create_picking_order_embed(rows: list[dict[str, str]]) -> discord.Embed:
    """Format the full pickup as a descending-Elo order for its recipient."""
    ordered_players = sorted(
        rows,
        key=lambda row: (
            -(
                teams_test.INITIAL_ELO
                if row["elo"] == "unknown"
                else float(row["elo"])
            ),
            row["discord_display_name"].casefold(),
        ),
    )
    lines = []
    for position, player in enumerate(ordered_players, 1):
        is_default = player["elo"] == "unknown"
        elo = teams_test.INITIAL_ELO if is_default else float(player["elo"])
        default_marker = " (default)" if is_default else ""
        lines.append(
            f"**{position}.** <@{player['discord_id']}> — **{elo:.0f} ELO**{default_marker}"
        )
    return discord.Embed(
        title="Picking Order",
        description="\n".join(lines),
        color=discord.Color.gold(),
    )


async def handle_balanceteams(
    message: discord.Message,
    arguments: str,
    *,
    detailed: bool = False,
) -> None:
    try:
        if message.guild is None or message.guild.id != INHOUSE_SERVER_ID:
            raise ValueError("Command was used outside the inhouse server.")
        if arguments.strip():
            player_names = parse_balance_team_names(arguments)
        else:
            if message.guild is None:
                raise ValueError("Command was used outside the inhouse server.")
            try:
                player_names = await find_latest_full_pickup_names(message.guild)
            except ValueError as error:
                await message.channel.send(str(error))
                print(f"[!balanceteams] Could not load the latest pickup: {error}")
                return
            print(
                f"[!balanceteams] Using the latest full pickup roster from "
                f"#{PICKUP_CHANNEL_NAME}: {', '.join(player_names)}"
            )
        members = [member async for member in message.guild.fetch_members(limit=None)]
        member_records = [
            {
                "discord_id": member.id,
                "display_name": member.display_name,
                "username": member.name,
            }
            for member in members
            if not member.bot
        ]
        try:
            await add_recent_pickup_activity(message.guild, member_records)
        except Exception as activity_error:
            print(
                f"[!balanceteams] Could not read recent pickup activity for "
                f"name disambiguation: {activity_error}",
                flush=True,
            )
        member_by_player = teams_test.match_recent_members(player_names, member_records)
        unmatched_names = [
            name for name in player_names if member_by_player.get(name) is None
        ]
        if unmatched_names:
            names_text = ", ".join(f"`{name}`" for name in unmatched_names)
            await message.channel.send(
                f"I couldn't find a unique exact inhouse Discord name match for: "
                f"{names_text}. Check the spelling or use the member's exact "
                "display name or username, or provide their full Discord ID "
                "number / user mention."
            )
            print(
                f"[!balanceteams] No unique exact Discord member match for: "
                f"{', '.join(unmatched_names)}"
            )
            return

        player_id_by_name = await asyncio.to_thread(
            teams_test.load_player_assignments,
            player_names,
            member_by_player,
        )
        unmapped_names = [
            name for name in player_names if player_id_by_name.get(name) is None
        ]
        if unmapped_names:
            names_text = ", ".join(f"`{name}`" for name in unmapped_names)
            await message.channel.send(
                f"I found the Discord member(s), but no Hampalyzer player ID is "
                f"assigned for: {names_text}. An admin can add the mapping with `!setplayerid`."
            )
            print(
                f"[!balanceteams] Missing DISCORD_USERS player ID mapping for: "
                f"{', '.join(unmapped_names)}"
            )
            return
        names_by_player_id: dict[str, list[str]] = {}
        for name in player_names:
            player_id = player_id_by_name[name]
            names_by_player_id.setdefault(player_id, []).append(name)
        duplicate_player_ids = {
            player_id: names
            for player_id, names in names_by_player_id.items()
            if len(names) > 1
        }
        if duplicate_player_ids:
            duplicate_details = "; ".join(
                f"{player_id}: {', '.join(names)}"
                for player_id, names in duplicate_player_ids.items()
            )
            explanation = (
                "The selected Discord users must map to 8 distinct Hampalyzer "
                f"player IDs. Duplicate mappings found: {duplicate_details}. "
                "Check the DISCORD_USERS assignments with `!setplayerid`."
            )
            print(f"[!balanceteams] {explanation}")
            await message.channel.send(explanation)
            return

        print(
            f"[!balanceteams] Refreshing Hampalyzer data before ranking "
            f"the requested players: {', '.join(player_names)}"
        )
        try:
            await asyncio.to_thread(
                refresh_latest_rankings,
                DEFAULT_DATABASE,
                750,
            )
        except Exception as error:
            print(
                f"[!balanceteams] Rankings refresh failed; continuing with "
                f"cached data: {error}"
            )

        rows = await asyncio.to_thread(
            teams_test.load_player_details,
            player_names,
            member_by_player,
        )
        team_split = teams_test.build_balanced_teams(rows)
        if detailed:
            messages = create_balanced_teams_messages(rows, team_split)
        else:
            messages = [create_balanced_teams_summary(team_split)]
        for output_message in messages:
            await message.channel.send(output_message)
        if any(
            int(row["discord_id"]) == PICKING_ORDER_DM_USER_ID
            for row in rows
        ):
            recipient = next(
                (member for member in members if member.id == PICKING_ORDER_DM_USER_ID),
                None,
            )
            if recipient is not None:
                try:
                    await recipient.send(embed=create_picking_order_embed(rows))
                except discord.HTTPException as error:
                    print(
                        f"[Picking Order] Could not DM Discord user "
                        f"{PICKING_ORDER_DM_USER_ID}: {error}"
                    )
        requested_command = "!balanceteamsdetailed" if detailed else "!balanceteams"
        print(
            f"[{requested_command}] Created balanced teams for {', '.join(player_names)} "
            f"at the request of {message.author} ({message.author.id}) "
            f"in #{message.channel.name}."
        )
    except Exception as error:
        requested_command = "!balanceteamsdetailed" if detailed else "!balanceteams"
        print(f"[{requested_command}] Failed: {error}")
        traceback.print_exc()


async def handle_review(message: discord.Message, arguments: str) -> None:
    argument = arguments.strip()
    try:
        review_kind, review_value = parse_review_argument(argument or "1")
    except ValueError as error:
        print(f"[!review] Invalid review argument {argument!r}: {error}")
        await message.channel.send(
            "Usage: `!review`, `!review <positive game number>`, or "
            "`!review <Hampalyzer parsedlog URL>`."
        )
        return

    try:
        if message.guild is None or message.guild.id != INHOUSE_SERVER_ID:
            raise ValueError("Command was used outside the inhouse server.")

        position_text = (
            ordinal(review_value)
            if review_kind == "position" and isinstance(review_value, int)
            else f"parsedlog {review_value}"
        )
        print(
            f"[!review] Refreshing Hampalyzer data and calculating the "
            f"review for {position_text}."
        )
        await asyncio.to_thread(scrape_latest_games, DEFAULT_DATABASE)
        if review_kind == "position":
            assert isinstance(review_value, int)
            report = await asyncio.to_thread(
                review_recent_inhouse_game,
                DEFAULT_DATABASE,
                review_value,
                750,
            )
        else:
            assert isinstance(review_value, str)
            report = await asyncio.to_thread(
                review_inhouse_game_by_parsedlog,
                review_value,
                DEFAULT_DATABASE,
                750,
            )
        if report is None:
            if review_kind == "position":
                await message.channel.send(
                    f"No {position_text} eligible inhouse game was found in the recent rating window."
                )
            else:
                await message.channel.send(
                    f"Parsedlog `{review_value}` wasn't found in the recent rating window."
                )
            print(f"[!review] No report found for {position_text}.")
            return

        await message.channel.send(format_recent_inhouse_game(report))
        print(
            f"[!review] Sent the report for {position_text} "
            f"to #{message.channel.name}."
        )
    except Exception as error:
        print(f"[!review] Failed: {error}")
        traceback.print_exc()


def format_commands_help() -> str:
    return (
        "**CheeseBot commands**\n"
        "`!setplayerid <member> <player ID>` - Add or replace a member's "
        "discord ID to SteamID mapping. Member can be an "
        "exact display name or username, a Discord mention, or a Discord user ID. "
        "Player ID can be `p35234`, a bare 3-16 digit number, or a legacy "
        "Steam ID such as `STEAM_0:1:514446165` (stored as `p514446165`).\n"
        "`!balanceteams [8 names or IDs]` / `!autoteams [8 names or IDs]` "
        "(`!autoballs` alias) - "
        "Creates the most "
        "balanced teams and posts "
        "the two rosters on one line without ELO. Separate names with spaces or "
        "commas; quote names containing spaces. With no names, uses the latest "
        "full pickup roster from #tfc-pickup-na (last 24 hours).\n"
        "`!balanceteamsdetailed <8 names>` - Same team calculation, with player "
        "IDs, ELO, and recent parsedlog links.\n"
        "`!review [N|parsedlog URL]` - Reviews the latest game, the N-th most "
        "recent eligible game, or the exact game from a Hampalyzer parsedlog URL.\n"
        "`!commands` / `!help` - Shows this help."
    )


def create_client() -> discord.Client:
    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True
    client = discord.Client(intents=intents)
    startup_tasks_complete = False

    @client.event
    async def on_ready() -> None:
        nonlocal startup_tasks_complete
        if startup_tasks_complete:
            return
        startup_tasks_complete = True

        print(f"Logged in as {client.user}")
        print(f"Members of inhouse ({INHOUSE_SERVER_ID}):")
        guild = await client.fetch_guild(INHOUSE_SERVER_ID)
        async for member in guild.fetch_members(limit=None):
            print(f"Display Name: {member.display_name}, Official Username: {member.name} Unique ID: ({member.id})")
        print(f"Finished listing members.")

        print("Running player rankings from the local Hampalyzer database...")
        database_path = PROJECT_ROOT / "hampalyzer.sqlite3"
        await asyncio.to_thread(run_player_ranker, ["--db", str(database_path)])

    @client.event
    async def on_message(message: discord.Message) -> None:
        global last_autoteams_response_at
        channel_name = getattr(message.channel, "name", None)
        if channel_name is None:
            return

        pickup_texts = pickup_message_texts(message)
        is_full_pickup_message = any("Players (8/8)" in text for text in pickup_texts)
        is_winning_map_message = (
            message.author.id == PICKUP_BOT_USER_ID
            and any("The winning map is" in text for text in pickup_texts)
        )
        if (
            channel_name == PICKUP_CHANNEL_NAME
            and (is_full_pickup_message or is_winning_map_message)
        ):
            now = monotonic()
            if (
                not is_winning_map_message
                and
                last_autoteams_response_at is not None
                and now - last_autoteams_response_at < AUTOTEAMS_COOLDOWN_SECONDS
            ):
                print(
                    "[!autoteams] Ignoring automatic trigger; another "
                    "!autoteams response was produced within the last "
                    f"{AUTOTEAMS_COOLDOWN_SECONDS} seconds."
                )
                return
            last_autoteams_response_at = now
            await handle_balanceteams(message, "")
            last_autoteams_response_at = monotonic()
            return

        if message.author.bot:
            return

        if channel_name not in ALLOWED_CHANNEL_NAMES:
            return

        command, _, arguments = message.content.partition(" ")
        if command.casefold() == "!setplayerid":
            if channel_name not in ADMIN_CHANNEL_NAMES:
                return
            await handle_setplayerid(message, arguments)
            return

        normalized_command = command.casefold()
        if normalized_command in {
            "!balanceteams",
            "!autoteams",
            "!autoballs",
            "!balanceteamsdetailed",
        }:
            is_detailed = normalized_command == "!balanceteamsdetailed"
            if is_detailed and channel_name not in ADMIN_CHANNEL_NAMES:
                return
            if not is_detailed and channel_name not in (
                ADMIN_CHANNEL_NAMES | {PICKUP_CHANNEL_NAME}
            ):
                return
            if normalized_command in {"!autoteams", "!autoballs"}:
                last_autoteams_response_at = monotonic()
            await handle_balanceteams(
                message,
                arguments,
                detailed=is_detailed,
            )
            if normalized_command in {"!autoteams", "!autoballs"}:
                last_autoteams_response_at = monotonic()
            return

        if command.casefold() == "!review":
            if channel_name not in ADMIN_CHANNEL_NAMES:
                return
            await handle_review(message, arguments)
            return

        if command.casefold() in {"!commands", "!help"}:
            if channel_name not in ADMIN_CHANNEL_NAMES:
                return
            await message.channel.send(format_commands_help())
            return

        if message.content == "!hello":
            await message.channel.send("World!")

    return client


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set the DISCORD_TOKEN environment variable before starting the bot.")

    create_client().run(token)


if __name__ == "__main__":
    main()
