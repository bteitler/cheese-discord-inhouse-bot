"""A minimal Discord bot that replies to !hello."""

import os

import discord
from dotenv import load_dotenv


def create_client() -> discord.Client:
    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready() -> None:
        print(f"Logged in as {client.user}")

    @client.event
    async def on_message(message: discord.Message) -> None:
        if message.author.bot:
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
