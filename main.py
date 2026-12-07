"""Entrypoint for the multi-source Discord music bot."""

from __future__ import annotations

import logging
import sys

import discord
from discord.ext import commands

from bot.cogs.music import MusicCog
from bot.config import Config
from bot.sources import SourceResolver


def setup_logging() -> None:
    """Configure console and file logging (including voice diagnostics)."""
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler("bot.log", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(console_handler)
    root.addHandler(file_handler)

    for noisy in ("discord.http", "urllib3", "aiohttp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class MusicBot(commands.Bot):
    """Discord Bot subclass that loads the MusicCog and syncs slash commands."""

    def __init__(self, config: Config) -> None:
        intents = discord.Intents.default()
        intents.voice_states = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)
        self.config = config
        self.resolver = SourceResolver(
            spotify_client_id=config.spotify_client_id,
            spotify_client_secret=config.spotify_client_secret,
            max_playlist_items=config.max_playlist_items,
        )

    async def setup_hook(self) -> None:
        await self.add_cog(MusicCog(self, self.config, self.resolver))
        synced = await self.tree.sync()
        logging.getLogger(__name__).info("Synced %d slash commands.", len(synced))

    async def on_ready(self) -> None:
        logging.getLogger(__name__).info("Logged in as %s (ID: %s)", self.user, self.user.id if self.user else "?")


def main() -> None:
    setup_logging()
    config = Config.from_env()
    bot = MusicBot(config)
    bot.run(config.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
