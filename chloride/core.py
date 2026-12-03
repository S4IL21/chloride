import discord
import os

import typer, logging

from .config import load_config
from .bot import ChlorideBot
from .history import init_db
from .agent import agent
from .model import build_model
from . import log

logger = logging.getLogger(__name__)


def required_intents() -> discord.Intents:
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    intents.presences = True
    return intents


def run_client(client: ChlorideBot, token: str):
    try:
        client.run(token)
    except discord.LoginFailure as exc:
        logger.critical("Discord rejected the bot token. Check DISCORD_TOKEN and restart.")
        raise typer.Exit(1) from exc
    except discord.PrivilegedIntentsRequired as exc:
        logger.critical(
            "Discord privileged intents are disabled. Enable Members, Presence, and Message Content in the developer portal."
        )
        raise typer.Exit(1) from exc

def main():
    log.setup()

    logger.info("Chloride is initializing!")

    config = load_config()

    model = build_model(config)

    engine = init_db(config.DB_PATH)

    intents = required_intents()

    client = ChlorideBot(
        config  = config,
        agent   = agent,
        model   = model,
        intents = intents,
        engine  = engine,
    )

    token = config.DISCORD_TOKEN or os.getenv('DISCORD_TOKEN')
    if token: os.environ['DISCORD_TOKEN'] = token

    if not token:
        logger.critical("DISCORD_TOKEN not found in config or environment variables. Please set it and rerun the command.")
        raise typer.Exit(1)

    run_client(client, token)

if __name__ == "__main__":
    main()
