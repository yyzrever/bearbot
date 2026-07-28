import asyncio
from datetime import datetime, timezone

import discord
from discord.ext import commands

from utils.components import send_components_v2, v2_divider, v2_footer, v2_payload, v2_text
from utils.config import (
    DEPARTURE_LOGS,
    MEMBER_COUNT_VC,
    UNVERIFIED_ROLE,
    VERIFIED_ROLE,
    WELCOME_CHANNEL,
    WELCOME_LOGS,
)
from utils.helpers import home_guild, in_home_guild, log

COUNT_REFRESH_INTERVAL = 600

SECONDS_PER_DAY  = 86400
SECONDS_PER_HOUR = 3600
DAYS_PER_YEAR    = 365
DAYS_PER_MONTH   = 30


def calculate_duration(joined_at: datetime) -> str:
    total_seconds = int((datetime.now(timezone.utc) - joined_at).total_seconds())
    total_days    = total_seconds // SECONDS_PER_DAY
    years         = total_days // DAYS_PER_YEAR
    remaining     = total_days % DAYS_PER_YEAR
    months        = remaining // DAYS_PER_MONTH
    days          = remaining % DAYS_PER_MONTH
    hours         = (total_seconds % SECONDS_PER_DAY) // SECONDS_PER_HOUR

    parts = []
    for amount, suffix in ((years, "y"), (months, "m"), (days, "d"), (hours, "h")):
        if amount:
            parts.append(f"{amount}{suffix}")
    return " ".join(parts) if parts else "Less than an hour"


class WelcomerCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self._task = asyncio.create_task(self._count_loop())

    async def cog_unload(self) -> None:
        task = getattr(self, "_task", None)
        if task:
            task.cancel()

    def human_count(self, guild: discord.Guild) -> int:
        return sum(1 for member in guild.members if not member.bot)

    async def update_member_count(self, guild: discord.Guild) -> None:
        try:
            channel = guild.get_channel(MEMBER_COUNT_VC)
            if not channel:
                return
            name = f"💎｜Members: {self.human_count(guild):,}"
            if channel.name != name:
                await channel.edit(name=name)  # type: ignore[union-attr]
        except Exception as error:
            log.error(f"Member count VC update failed: {error}")

    async def _count_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            guild = home_guild(self.bot)
            if guild:
                await self.update_member_count(guild)
            await asyncio.sleep(COUNT_REFRESH_INTERVAL)

    async def send_log(self, channel_id: int, heading: str, body: str, action: str) -> None:
        try:
            payload = v2_payload(
                v2_text(heading),
                v2_divider(),
                v2_text(body),
                v2_footer(),
            )
            await send_components_v2(self.bot.http.token, channel_id, payload)
        except Exception as error:
            log.error(f"{action} failed: {error}")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if not in_home_guild(member.guild):
            return
        count = self.human_count(member.guild)

        try:
            role = member.guild.get_role(UNVERIFIED_ROLE)
            if role:
                await member.add_roles(role)
        except Exception as error:
            log.error(f"Unverified role assign failed: {error}")

        try:
            channel = self.bot.get_channel(WELCOME_CHANNEL)
            if channel:
                await channel.send(  # type: ignore[union-attr]
                    f"Welcome to **{member.guild.name}** {member.mention}!\n"
                    f"We now have **{count:,}** members!"
                )
        except Exception as error:
            log.error(f"Welcome message failed: {error}")

        await self.send_log(
            WELCOME_LOGS,
            "## 👋 New Member Joined",
            f"{member.mention} **({member.name})** joined the server.\n"
            f"We now have **{count:,}** members.\n"
            f"📅 **Account Created:** <t:{int(member.created_at.timestamp())}:f>",
            "Welcome log",
        )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if not in_home_guild(after.guild):
            return
        before_ids = {role.id for role in before.roles}
        after_ids  = {role.id for role in after.roles}
        became_verified = VERIFIED_ROLE in after_ids and VERIFIED_ROLE not in before_ids
        if not (became_verified and UNVERIFIED_ROLE in after_ids):
            return
        try:
            role = after.guild.get_role(UNVERIFIED_ROLE)
            if role:
                await after.remove_roles(role)
        except Exception as error:
            log.error(f"Unverified role removal failed: {error}")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if not in_home_guild(member.guild):
            return
        count      = self.human_count(member.guild)
        joined_at  = member.joined_at
        joined_str = f"<t:{int(joined_at.timestamp())}:f>" if joined_at else "Unknown"
        duration   = calculate_duration(joined_at) if joined_at else "Unknown"

        await self.send_log(
            DEPARTURE_LOGS,
            "## 👋 Member Left",
            f"**{member.display_name}** ({member.name}) left the server.\n"
            f"We now have **{count:,}** members.\n"
            f"📅 **Joined:** {joined_str}\n"
            f"⏱️ **Time in server:** {duration}",
            "Departure log",
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WelcomerCog(bot))
