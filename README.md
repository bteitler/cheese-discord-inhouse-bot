# Simple Discord bot

A minimal Python bot that replies `World!` when someone sends `!hello`.

## Setup

1. Create a Discord application and bot in the [Discord Developer Portal](https://discord.com/developers/applications).
2. In the bot settings, enable **Message Content Intent** and **Server Members Intent**. These privileged intents let the bot read message text and list server members at startup.
3. Invite the bot to your server with permission to view channels and send messages.
4. Install Python 3.10 or newer. Create and activate a virtual environment, then install the required package (`discord.py`, listed in `requirements.txt`):

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

   To install the package directly instead, run `python -m pip install "discord.py>=2.3,<3.0"` in the activated environment.

5. Set the bot token in your current PowerShell session and start the bot:

   ```powershell
   $env:DISCORD_TOKEN = "your-bot-token"
   python bot.py
   ```

The bot loads `DISCORD_TOKEN` from the environment or the local `.env` file. The token is a secret credential for your bot. Keep it private and never commit it to Git.

The bot replies to `!hello` only in the `hampalyzer-dev` channel. At startup, it prints each member's Discord username and ID from the inhouse server (`394930149306662914`) to the console. It does not send the member list to Discord.

### VS Code

For a quick run, open a VS Code PowerShell terminal, set the variable, then start the bot in that same terminal:

```powershell
$env:DISCORD_TOKEN = "paste-your-bot-token-here"
python bot.py
```

For direct runs, create a `.env` file in the repository root with this line. The bot loads it automatically:

```dotenv
DISCORD_TOKEN=paste-your-bot-token-here
```

Then add `.vscode/launch.json` with this configuration so the Python debugger loads the file:

```json
{
  "version": "0.2.0",
  "configurations": [
    {
      "name": "Python: Discord bot",
      "type": "debugpy",
      "request": "launch",
      "program": "${workspaceFolder}/bot.py",
      "envFile": "${workspaceFolder}/.env"
    }
  ]
}
```

The existing `.gitignore` excludes `.env`, so the token stays local. Do not paste a real token into `launch.json` or commit the `.env` file.
