import os
import pwd

import discord
from discord.ext import commands

from utils.config import DATA_DIR, GUILD_ID
from utils.helpers import log, setup_logging
from utils.secrets import DISCORD_TOKEN
from web import start_web

EXTENSIONS = (
    "cogs.welcomer",
    "cogs.kicklive",
    "cogs.giveaway",
    "cogs.tickets",
    "cogs.purge",
    "cogs.crypto_sender",
    "cogs.logging",
)

COMMAND_PREFIX = "!"


class BadLuckBearBot(commands.Bot):
    def __init__(self) -> None:
        intents                 = discord.Intents.default()
        intents.members         = True
        intents.message_content = True
        super().__init__(command_prefix=COMMAND_PREFIX, intents=intents, help_command=None)

    async def setup_hook(self) -> None:
        await self.load_extensions()
        await self.sync_commands()

    async def load_extensions(self) -> None:
        for extension in EXTENSIONS:
            try:
                await self.load_extension(extension)
                log.info(f"[Bot] ✔ loaded {extension}")
            except Exception as error:
                log.error(f"[Bot] ✗ failed to load {extension}: {error}")

    async def sync_commands(self) -> None:
        try:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
            log.info(f"[Bot] ✔ {len(synced)} slash commands synced to guild {GUILD_ID}")
        except Exception as error:
            log.error(f"[Bot] ✗ slash command sync failed: {error}")

    async def on_ready(self) -> None:
        log.info(f"[Bot] ✔ ready as {self.user}  (id={self.user.id})")  # type: ignore[union-attr]


def log_runtime_environment() -> None:
    uid = os.geteuid()
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = "unknown"
    writable = os.access(DATA_DIR, os.W_OK)
    log.info(f"[Bot] ✔ running as {user} (uid={uid}) · {DATA_DIR} writable={writable}")
    if uid == 0:
        log.warning("[Bot] ⚠ running as root — privilege drop did not take effect")
    if not writable:
        log.error(f"[Bot] ✗ {DATA_DIR} is not writable — databases and media will fail")


def run() -> None:
    setup_logging()
    log_runtime_environment()
    start_web()
    BadLuckBearBot().run(DISCORD_TOKEN)


if __name__ == "__main__":
    run()
