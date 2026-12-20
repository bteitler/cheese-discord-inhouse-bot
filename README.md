# Simple Discord bot

A minimal Python bot that replies `World!` when someone sends `!hello`.

## Setup

1. Create a Discord application and bot in the [Discord Developer Portal](https://discord.com/developers/applications).
2. In the bot settings, enable **Message Content Intent** and **Server Members Intent**. These privileged intents let the bot read message text and list server members at startup.
3. Invite the bot to your server with permission to view channels, read message history, and send messages.
4. Install Python 3.10 or newer. Create and activate a virtual environment, then install the project and its required packages. The editable install makes `tfc_player_rankings` importable from the bot and the standalone utilities while picking up source changes immediately:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

5. Set the bot token in your current PowerShell session and start the bot:

   ```powershell
   $env:DISCORD_TOKEN = "your-bot-token"
   python bot.py
   ```

The bot loads `DISCORD_TOKEN` from the environment or the local `.env` file. The token is a secret credential for your bot. Keep it private and never commit it to Git.

The bot replies to `!hello` only in the `hampalyzer-dev` and `cheesebot-dev` channels. At startup, it prints each member's Discord username and ID from the inhouse server (`394930149306662914`) to the console, then runs the Elo player ranking report using the repository's `hampalyzer.sqlite3` database. These startup reports are printed to the console and are not sent to Discord.

### VS Code

Select the repository's `.venv` interpreter in VS Code. The checked-in `.vscode/launch.json` provides configurations for the bot, the sample player ID lookup, and the player ranking report. Choose one from **Run and Debug** and press F5.

Standalone package tools can also be run from a VS Code terminal opened at the repository root:

```powershell
python -m tfc_player_rankings.discord_to_player_id_assigner
python -m tfc_player_rankings.player_ranker
```

The player ID lookup prints the best Hampalyzer matches with their stored ELO and example match links. Enter a suggestion number to insert or update that Discord ID's mapping in the `DISCORD_USERS` table, or enter `s` to leave the database unchanged.

To go through every inhouse server member interactively, run `python assignInhousePlayerIDs.py`. Existing assignments are left alone by default. Add `--redo-assignment` to prompt for a replacement for already assigned users:

```powershell
python assignInhousePlayerIDs.py --redo-assignment
```

Run `python createTeamsTest.py` to inspect the hardcoded eight-player group. It dumps up to the latest 50 messages from the last six hours in `#tfc-pickup-na`, then uses their human authors to match recent Discord display names. It prints each matched user's Discord ID, Hampalyzer player ID, stored ELO, and latest parsedlog link. Names without a confident recent Discord match show `unknown`.

For the bot, create a `.env` file in the repository root with this line. The bot loads it automatically:

```dotenv
DISCORD_TOKEN=paste-your-bot-token-here
```

The existing `.gitignore` excludes `.env`, so the token stays local. Do not paste a real token into `launch.json` or commit the `.env` file.

Package tools use the shared path in `src/tfc_player_rankings/paths.py`, so their default database remains the repository's `hampalyzer.sqlite3` regardless of VS Code's current working directory. You can still override it with `--db` where supported.
