"""Interactively assign Hampalyzer player IDs to members of the inhouse guild."""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import discord
from dotenv import load_dotenv
from tfc_player_rankings.discord_to_player_id_assigner import try_assign_player_id


PROJECT_ROOT = Path(__file__).resolve().parent
INHOUSE_SERVER_ID = 394930149306662914


async def assign_server_members(token: str, redo_assignment: bool) -> None:
    intents = discord.Intents.default()
    intents.members = True
    client = discord.Client(intents=intents)
    assignment_started = False

    @client.event
    async def on_ready() -> None:
        nonlocal assignment_started
        if assignment_started:
            return
        assignment_started = True

        print(f"Connected as {client.user}; loading inhouse members.")
        try:
            guild = await client.fetch_guild(INHOUSE_SERVER_ID)
            async for member in guild.fetch_members(limit=None):
                if member.bot:
                    print(
                        f"Skipping bot {member.display_name} "
                        f"(Discord ID: {member.id})."
                    )
                    continue

                print(
                    f"\nProcessing {member.display_name} "
                    f"(username: {member.name}, Discord ID: {member.id})"
                )
                try:
                    await asyncio.to_thread(
                        try_assign_player_id,
                        member.display_name,
                        member.name,
                        member.id,
                        redoAssignment=redo_assignment,
                    )
                except Exception as error:
                    print(f"Could not process Discord user {member.id}: {error}")
        except Exception as error:
            print(f"Could not list members of inhouse ({INHOUSE_SERVER_ID}): {error}")
        finally:
            await client.close()

    await client.start(token)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--redo-assignment",
        action="store_true",
        help="prompt for a new player ID even when a Discord user is already assigned",
    )
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        parser.error(
            "DISCORD_TOKEN is not set; add it to the repository .env file or environment"
        )

    asyncio.run(assign_server_members(token, args.redo_assignment))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
