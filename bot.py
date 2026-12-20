"""A minimal Discord bot that replies to !hello in selected channels."""

import asyncio
import os
import re
import shlex
import sqlite3
from pathlib import Path

import discord
from dotenv import load_dotenv
from tfc_player_rankings.paths import DEFAULT_DATABASE
from tfc_player_rankings.player_ranker import main as run_player_ranker

PROJECT_ROOT = Path(__file__).resolve().parent

INHOUSE_SERVER_ID = 394930149306662914
ALLOWED_CHANNEL_NAMES = {"hampalyzer-dev", "cheesebot-dev"}
ADMIN_CHANNEL_NAMES = {"hampalyzer-dev"}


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
        if message.author.bot:
            return

        if message.channel.name not in ALLOWED_CHANNEL_NAMES:
            return

        command, _, arguments = message.content.partition(" ")
        if command.casefold() == "!setplayerid":
            if message.channel.name not in ADMIN_CHANNEL_NAMES:
                return
            await handle_setplayerid(message, arguments)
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
