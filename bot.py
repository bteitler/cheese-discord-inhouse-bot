"""A minimal Discord bot that replies to !hello in selected channels."""

import asyncio
import os
from pathlib import Path

import discord
from dotenv import load_dotenv
from tfc_player_rankings.player_ranker import main as run_player_ranker

PROJECT_ROOT = Path(__file__).resolve().parent

INHOUSE_SERVER_ID = 394930149306662914
ALLOWED_CHANNEL_NAMES = {"hampalyzer-dev", "cheesebot-dev"}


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
