import asyncio
from datetime import datetime, timezone

import discord
from discord.ext import commands

from utils.config import WELCOME_CHANNEL, DEPARTURE_LOGS, WELCOME_LOGS, VERIFIED_ROLE, UNVERIFIED_ROLE, MEMBER_COUNT_VC
from utils.helpers import send_components_v2, v2_payload, v2_text, v2_divider, v2_footer


def calculate_duration(joined_at: datetime) -> str:
    delta         = datetime.now(timezone.utc) - joined_at
    total_seconds = int(delta.total_seconds())
    total_days    = total_seconds // 86400
    years         = total_days // 365
    remaining     = total_days % 365
    months        = remaining // 30
    days          = remaining % 30
    hours         = (total_seconds % 86400) // 3600
    parts = []
    if years:  parts.append(f"{years}y")
    if months: parts.append(f"{months}m")
    if days:   parts.append(f"{days}d")
    if hours:  parts.append(f"{hours}h")
    return " ".join(parts) if parts else "Less than an hour"


class WelcomerCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.loop.create_task(self._count_loop())

    def _human_count(self, guild: discord.Guild) -> int:
        return sum(1 for m in guild.members if not m.bot)

    async def _update_vc(self, guild: discord.Guild) -> None:
        try:
            vc = guild.get_channel(MEMBER_COUNT_VC)
            if not vc:
                return
            new_name = f"💎｜Members: {self._human_count(guild):,}"
            if vc.name != new_name:
                await vc.edit(name=new_name)  # type: ignore[union-attr]
        except Exception as e:
            print(f"Member count VC update failed: {e}")

    async def _count_loop(self) -> None:
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            for guild in self.bot.guilds:
                await self._update_vc(guild)
            await asyncio.sleep(300)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        count = self._human_count(member.guild)

        try:
            role = member.guild.get_role(UNVERIFIED_ROLE)
            if role:
                await member.add_roles(role)
        except Exception as e:
            print(f"Unverified role assign failed: {e}")

        try:
            ch = self.bot.get_channel(WELCOME_CHANNEL)
            if ch:
                await ch.send(  # type: ignore[union-attr]
                    f"Welcome to **{member.guild.name}** {member.mention}!\n"
                    f"We now have **{count:,}** members!"
                )
        except Exception as e:
            print(f"Welcome message failed: {e}")

        try:
            payload = v2_payload(
                v2_text("## 👋 New Member Joined"),
                v2_divider(),
                v2_text(
                    f"{member.mention} **({member.name})** joined the server.\n"
                    f"We now have **{count:,}** members.\n"
                    f"📅 **Account Created:** <t:{int(member.created_at.timestamp())}:f>"
                ),
                v2_footer(),
            )
            await send_components_v2(self.bot.http.token, WELCOME_LOGS, payload)
        except Exception as e:
            print(f"Welcome log failed: {e}")

        await self._update_vc(member.guild)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        before_ids = {r.id for r in before.roles}
        after_ids  = {r.id for r in after.roles}
        if VERIFIED_ROLE in after_ids and VERIFIED_ROLE not in before_ids and UNVERIFIED_ROLE in after_ids:
            try:
                role = after.guild.get_role(UNVERIFIED_ROLE)
                if role:
                    await after.remove_roles(role)
            except Exception as e:
                print(f"Unverified role removal failed: {e}")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        count      = self._human_count(member.guild)
        joined_at  = member.joined_at
        joined_str = f"<t:{int(joined_at.timestamp())}:f>" if joined_at else "Unknown"
        duration   = calculate_duration(joined_at) if joined_at else "Unknown"

        try:
            payload = v2_payload(
                v2_text("## 👋 Member Left"),
                v2_divider(),
                v2_text(
                    f"**{member.display_name}** ({member.name}) left the server.\n"
                    f"We now have **{count:,}** members.\n"
                    f"📅 **Joined:** {joined_str}\n"
                    f"⏱️ **Time in server:** {duration}"
                ),
                v2_footer(),
            )
            await send_components_v2(self.bot.http.token, DEPARTURE_LOGS, payload)
        except Exception as e:
            print(f"Departure log failed: {e}")

        await self._update_vc(member.guild)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WelcomerCog(bot))
