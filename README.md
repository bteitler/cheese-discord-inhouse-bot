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

In channels listed by `ADMIN_CHANNEL_NAMES`, `!setplayerid` maps an inhouse Discord member to a Hampalyzer player ID. Either argument order is accepted, for example `!setplayerid wheaties p35234`, `!setplayerid p35234 wheaties`, or `!setplayerid 384846124306923531 110417705`. Names must exactly match a member's display name or username; mentions and numeric Discord user IDs are resolved directly. A bare 3–16 digit player number is stored with a `p` prefix, and Steam IDs are stored as `p` plus their final numeric component. Existing mappings are replaced, and the bot prints the action summary to its console.

In the same admin channels, `!balanceteams` takes eight names separated by commas or spaces, for example `!balanceteams nick, Hampster, Cheese, DougTCK, catchon, r0flz, klumy, wheaties`. It sends the two final team rosters on one line without ELO values. Use `!balanceteamsdetailed` for the player mappings, ELO ratings, and parsedlog links. Quote any names that contain spaces. Both commands require unique exact Discord name matches and mapped player IDs. Once all eight are mapped, each command runs the incremental Hampalyzer scraper, recalculates recent-form ratings with `--last-games 750`, then builds the teams using the refreshed ELOs. Errors are logged to the bot console.

Use `!review` to review the most recent eligible inhouse game, `!review 3` for the third most recent, or pass a full Hampalyzer parsedlog URL to review that exact game. It refreshes Hampalyzer data and calculates recent-form ratings with `--last-games 750`, but does not save those calculated ratings to `player_elo`.

The `player_ranker` command no longer prints configured versus reports or recent inhouse game reviews by default. Pass `--show-versus-reports` or `--show-recent-inhouse-games` to print them explicitly. Use `--no-save-elo` to calculate ratings without updating `player_elo`.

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

Run `python createTeamsTest.py` to inspect the hardcoded eight-player group. It dumps recent messages from `#tfc-pickup-na`, then matches player names exactly (case-insensitive, with surrounding and repeated whitespace normalized) against Discord display names and usernames. For names not found in recent messages, it checks all inhouse members. It prints each matched user's Discord ID, Hampalyzer player ID, stored ELO, and latest parsedlog link. When all eight players have unique Discord and player ID mappings, it also prints the most balanced 4v4 split by ELO, ordered from highest to lowest ELO. Names without an exact match show `unknown`.

For the bot, create a `.env` file in the repository root with this line. The bot loads it automatically:

```dotenv
DISCORD_TOKEN=paste-your-bot-token-here
```

The existing `.gitignore` excludes `.env`, so the token stays local. Do not paste a real token into `launch.json` or commit the `.env` file.

Package tools use the shared path in `src/tfc_player_rankings/paths.py`, so their default database remains the repository's `hampalyzer.sqlite3` regardless of VS Code's current working directory. You can still override it with `--db` where supported.
