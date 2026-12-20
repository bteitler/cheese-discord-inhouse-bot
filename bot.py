"""A minimal Discord bot that replies to !hello in selected channels."""

import os

import discord
from dotenv import load_dotenv

INHOUSE_SERVER_ID = 394930149306662914
ALLOWED_CHANNEL_NAMES = {"hampalyzer-dev", "cheesebot-dev"}


def create_client() -> discord.Client:
    intents = discord.Intents.default()
    intents.message_content = True
    intents.members = True
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready() -> None:
        print(f"Logged in as {client.user}")
        print(f"Members of inhouse ({INHOUSE_SERVER_ID}):")
        guild = await client.fetch_guild(INHOUSE_SERVER_ID)
        async for member in guild.fetch_members(limit=None):
            print(f"Display Name: {member.display_name}, Official Username: {member.name} Unique ID: ({member.id})")
        print(f"Finished listing members.")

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
    load_dotenv()
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set the DISCORD_TOKEN environment variable before starting the bot.")

    create_client().run(token)


if __name__ == "__main__":
    main()
