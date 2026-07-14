import asyncio
import os
import random
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.config import DATA_DIR, FOOTER_TEXT
from utils.helpers import run_db_query, is_mod_member

DB_PATH      = os.path.join(DATA_DIR, "giveaways.db")
ACTIVE_COLOR = 0x5865F2
ENDED_COLOR  = 0xED4245


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS giveaways (
                message_id    INTEGER PRIMARY KEY,
                guild_id      INTEGER,
                channel_id    INTEGER,
                prize         TEXT,
                description   TEXT,
                host_id       INTEGER,
                end_ts        INTEGER,
                winners_count INTEGER,
                role_ids      TEXT,
                role_mode     TEXT,
                ended         INTEGER,
                blocked_role_id INTEGER
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS entries (
                message_id INTEGER,
                user_id    INTEGER,
                PRIMARY KEY (message_id, user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS winners (
                message_id INTEGER,
                user_id    INTEGER
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_giveaways (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id         INTEGER,
                channel_id       INTEGER,
                prize            TEXT,
                description      TEXT,
                host_id          INTEGER,
                start_ts         INTEGER,
                duration_minutes INTEGER,
                winners_count    INTEGER,
                role_ids         TEXT,
                role_mode        TEXT,
                blocked_role_id  INTEGER
            )
        """)
        conn.commit()


async def run_query(query: str, params: tuple = (), fetch: str = "none") -> object:
    return await run_db_query(DB_PATH, query, params, fetch)


async def has_permission(member: discord.Member) -> bool:
    return is_mod_member(member)


async def read_giveaway(mid: int) -> dict | None:
    row = await run_query("SELECT * FROM giveaways WHERE message_id=?", (mid,), "one")
    if not row:
        return None
    return {
        "message_id":      row[0],  # type: ignore[index]
        "guild_id":        row[1],  # type: ignore[index]
        "channel_id":      row[2],  # type: ignore[index]
        "prize":           row[3],  # type: ignore[index]
        "description":     row[4],  # type: ignore[index]
        "host_id":         row[5],  # type: ignore[index]
        "end_ts":          row[6],  # type: ignore[index]
        "winners_count":   row[7],  # type: ignore[index]
        "role_ids":        [int(x) for x in row[8].split(",")] if row[8] else [],  # type: ignore[index]
        "role_mode":       row[9],  # type: ignore[index]
        "ended":           bool(row[10]),  # type: ignore[index]
        "blocked_role_id": row[11],  # type: ignore[index]
    }


async def giveaway_embed(bot: commands.Bot, d: dict, ended: bool = False) -> discord.Embed:
    color = discord.Color(ENDED_COLOR if ended else ACTIVE_COLOR)
    embed = discord.Embed(color=color, title="🎁 Giveaway")
    embed.description = f"**{d['prize']}**"
    if d.get("description"):
        embed.description += f"\n{d['description']}"

    entry_row   = await run_query("SELECT COUNT(*) FROM entries WHERE message_id=?", (d["message_id"],), "one")
    entry_count = entry_row[0] if entry_row else 0  # type: ignore[index]
    et          = datetime.fromtimestamp(d["end_ts"], timezone.utc)

    if not ended:
        info = (
            f"**Ends:** {discord.utils.format_dt(et, 'f')} ({discord.utils.format_dt(et, 'R')})\n"
            f"**Winners:** {d['winners_count']}\n"
            f"**Hosted by:** <@{d['host_id']}>\n"
        )
        if d["role_ids"]:
            many = len(d["role_ids"]) > 1
            info += f"**{'Required Roles' if many else 'Required Role'}:** {', '.join(f'<@&{r}>' for r in d['role_ids'])}\n"
            if many:
                info += f"**Role mode:** {d['role_mode'].capitalize()}\n"
        info += f"**Total Entries:** {entry_count}"
    else:
        winners  = await run_query("SELECT user_id FROM winners WHERE message_id=?", (d["message_id"],), "all")
        win_text = ", ".join(f"<@{w[0]}>" for w in winners) if winners else "No winners."  # type: ignore[union-attr]
        info = (
            f"**Ended:** {discord.utils.format_dt(et, 'f')}\n"
            f"**Winners:** {win_text}\n"
            f"**Hosted by:** <@{d['host_id']}>\n"
            f"**Total Entries:** {entry_count}"
        )

    embed.add_field(name="Giveaway Information", value=info, inline=False)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


async def ephemeral_send(interaction: discord.Interaction, content: str, delay: int = 7) -> None:
    try:
        if interaction.response.is_done():
            msg = await interaction.followup.send(content, ephemeral=True)
        else:
            await interaction.response.send_message(content, ephemeral=True)
            msg = await interaction.original_response()
        if delay:
            await asyncio.sleep(delay)
            try:
                await msg.delete()  # type: ignore[union-attr]
            except Exception:
                pass
    except Exception:
        pass


class LeaveConfirmView(discord.ui.View):
    def __init__(self, bot: commands.Bot, mid: int):
        super().__init__(timeout=15)
        self.bot = bot
        self.mid = mid

    @discord.ui.button(label="Leave Giveaway", style=discord.ButtonStyle.red)
    async def leave_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await run_query("DELETE FROM entries WHERE message_id=? AND user_id=?", (self.mid, interaction.user.id))
        d = await read_giveaway(self.mid)
        if d:
            try:
                ch  = self.bot.get_channel(d["channel_id"]) or await self.bot.fetch_channel(d["channel_id"])
                msg = await ch.fetch_message(self.mid)  # type: ignore[union-attr]
                await msg.edit(embed=await giveaway_embed(self.bot, d))
            except Exception:
                pass
        await interaction.response.edit_message(content="You have left the giveaway.", view=None)


class EnterView(discord.ui.View):
    def __init__(self, bot: commands.Bot, mid: int, guild_id: int):
        super().__init__(timeout=None)
        self.bot      = bot
        self.mid      = mid
        self.guild_id = guild_id

    async def init_button(self) -> None:
        btn = discord.ui.Button(
            label="Enter Giveaway",
            style=discord.ButtonStyle.blurple,
            custom_id=f"ent_{self.mid}",
        )
        btn.callback = self.enter_callback
        self.add_item(btn)

    async def enter_callback(self, interaction: discord.Interaction) -> None:
        d = await read_giveaway(self.mid)
        if not d or d["ended"]:
            await ephemeral_send(interaction, "This giveaway has ended.")
            return

        if d.get("blocked_role_id") and any(r.id == d["blocked_role_id"] for r in interaction.user.roles):  # type: ignore[union-attr]
            await ephemeral_send(interaction, "Your role is blocked from entering.")
            return

        existing = await run_query(
            "SELECT user_id FROM entries WHERE message_id=? AND user_id=?", (self.mid, interaction.user.id), "one"
        )
        if existing:
            await interaction.response.send_message(
                "Already entered. Do you want to leave?",
                view=LeaveConfirmView(self.bot, self.mid),
                ephemeral=True,
            )
            return

        if d["role_ids"]:
            user_role_ids = {r.id for r in interaction.user.roles}  # type: ignore[union-attr]
            missing = [f"<@&{rid}>" for rid in d["role_ids"] if rid not in user_role_ids]
            if d["role_mode"] == "all" and missing:
                await ephemeral_send(interaction, f"You are missing required roles: {', '.join(missing)}")
                return
            if d["role_mode"] == "any" and len(missing) == len(d["role_ids"]):
                await ephemeral_send(
                    interaction, f"You need at least one of: {', '.join(f'<@&{r}>' for r in d['role_ids'])}"
                )
                return

        try:
            await run_query("INSERT INTO entries (message_id, user_id) VALUES (?,?)", (self.mid, interaction.user.id))
        except sqlite3.IntegrityError:
            await ephemeral_send(interaction, "Already entered ✅")
            return

        try:
            await interaction.message.edit(embed=await giveaway_embed(self.bot, d))  # type: ignore[union-attr]
        except Exception:
            pass
        await ephemeral_send(interaction, "Entered Giveaway ✅")


class SummaryPagination(discord.ui.View):
    def __init__(self, bot: commands.Bot, d: dict, entries: list, winners: list):
        super().__init__(timeout=120)
        self.bot      = bot
        self.d        = d
        self.entries  = entries
        self.winners  = winners
        self.page     = 0
        self.per_page = 10

    async def create_embed(self) -> discord.Embed:
        start        = self.page * self.per_page
        current      = self.entries[start:start + self.per_page]
        et           = datetime.fromtimestamp(self.d["end_ts"], timezone.utc)
        embed        = discord.Embed(title="Giveaway Summary", color=discord.Color(ENDED_COLOR))
        win_mentions = ", ".join(f"<@{w}>" for w in self.winners) if self.winners else "None"
        p_list       = "\n".join(f"{i + 1 + start}. <@{uid}>" for i, uid in enumerate(current)) or "No entries."
        total_pages  = max(1, (len(self.entries) - 1) // self.per_page + 1)
        embed.description = (
            f"**Prize:** {self.d['prize']}\n"
            f"**Hosted by:** <@{self.d['host_id']}>\n"
            f"**Entries:** {len(self.entries)}\n"
            f"**Winners:** {win_mentions}\n"
            f"**Ended:** {discord.utils.format_dt(et, 'f')}\n\n"
            f"**Participants ({len(self.entries)}):**\n{p_list}"
        )
        embed.set_footer(text=f"Page {self.page + 1} of {total_pages} • {FOOTER_TEXT}")
        return embed

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.gray)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.page > 0:
            self.page -= 1
            await interaction.response.edit_message(embed=await self.create_embed(), view=self)
        else:
            await interaction.response.defer()

    @discord.ui.button(label="Next", style=discord.ButtonStyle.gray)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if (self.page + 1) * self.per_page < len(self.entries):
            self.page += 1
            await interaction.response.edit_message(embed=await self.create_embed(), view=self)
        else:
            await interaction.response.defer()


class SummaryView(discord.ui.View):
    def __init__(self, bot: commands.Bot, mid: int, guild_id: int):
        super().__init__(timeout=None)
        self.bot      = bot
        self.mid      = mid
        self.guild_id = guild_id
        self.summary_btn.custom_id = f"sum_btn_{mid}"

    @discord.ui.button(label="Giveaway Summary", style=discord.ButtonStyle.danger)
    async def summary_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        mid = int(interaction.data["custom_id"].split("_")[-1])  # type: ignore[index]
        d   = await read_giveaway(mid)
        if not d:
            await interaction.response.send_message("Giveaway not found.", ephemeral=True)
            return
        winners_rows = await run_query("SELECT user_id FROM winners WHERE message_id=?", (mid,), "all")
        entries_rows = await run_query("SELECT user_id FROM entries WHERE message_id=?", (mid,), "all")
        view = SummaryPagination(
            self.bot, d,
            [r[0] for r in entries_rows],  # type: ignore[union-attr]
            [r[0] for r in winners_rows],  # type: ignore[union-attr]
        )
        await interaction.response.send_message(embed=await view.create_embed(), view=view, ephemeral=True)


class RerollSelectView(discord.ui.View):
    def __init__(self, bot: commands.Bot, d: dict, current_winners: list, options: list):
        super().__init__(timeout=60)
        self.bot             = bot
        self.d               = d
        self.current_winners = current_winners
        self.select.options  = options
        self.select.max_values = len(options)

    @discord.ui.select(placeholder="Select winner(s) to reroll...")
    async def select(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        await interaction.response.defer(ephemeral=True)
        to_replace  = [int(v) for v in select.values]
        entry_rows  = await run_query("SELECT user_id FROM entries WHERE message_id=?", (self.d["message_id"],), "all")
        pool        = [r[0] for r in entry_rows if r[0] not in self.current_winners]  # type: ignore[union-attr]
        if len(pool) < len(to_replace):
            await interaction.followup.send("Not enough participants to reroll.", ephemeral=True)
            return

        new_picks     = random.sample(pool, len(to_replace))
        final_winners = [u for u in self.current_winners if u not in to_replace] + new_picks

        await run_query("DELETE FROM winners WHERE message_id=?", (self.d["message_id"],))
        for u in final_winners:
            await run_query("INSERT INTO winners VALUES (?,?)", (self.d["message_id"], u))

        ch  = self.bot.get_channel(self.d["channel_id"]) or await self.bot.fetch_channel(self.d["channel_id"])
        msg = await ch.fetch_message(self.d["message_id"])  # type: ignore[union-attr]
        await msg.edit(
            embed=await giveaway_embed(self.bot, await read_giveaway(self.d["message_id"]), True),  # type: ignore[arg-type]
            view=SummaryView(self.bot, self.d["message_id"], self.d["guild_id"]),
        )

        mentions = ", ".join(f"<@{u}>" for u in new_picks)
        await msg.reply(f"🔄 Reroll complete! Congratulations {mentions}! You won **{self.d['prize']}**!")

        guild = self.bot.get_guild(self.d["guild_id"])
        for uid in to_replace:
            try:
                u = await self.bot.fetch_user(uid)
                await u.send(f"Sorry, your win for **{self.d['prize']}** was rerolled in **{guild.name}** 😔")  # type: ignore[union-attr]
            except Exception:
                pass
        for uid in new_picks:
            try:
                u = await self.bot.fetch_user(uid)
                await u.send(f"🎊 Congratulations! You won **{self.d['prize']}** in **{guild.name}**! 🎊")  # type: ignore[union-attr]
            except Exception:
                pass

        await interaction.edit_original_response(content="Reroll complete.", view=None)


class DropView(discord.ui.View):
    def __init__(self, host_id: int, prize: str):
        super().__init__(timeout=None)
        self.host_id = host_id
        self.prize   = prize
        self.winner: discord.User | None = None

    @discord.ui.button(label="CLAIM NOW!", emoji="⚡", style=discord.ButtonStyle.blurple)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self.winner:
            await interaction.response.send_message(
                f"Too slow! Already claimed by {self.winner.mention}.", ephemeral=True
            )
            return
        winner          = interaction.user
        self.winner     = winner  # type: ignore[assignment]
        button.label    = f"Claimed by {winner.display_name}"
        button.style    = discord.ButtonStyle.danger
        button.disabled = True
        self.stop()
        embed             = interaction.message.embeds[0]  # type: ignore[union-attr]
        embed.color       = discord.Color(ENDED_COLOR)
        embed.title       = "⚡ DROP CLAIMED ⚡"
        embed.description = (
            f"**{self.prize}**\n\n"
            f"**Winner:** {winner.mention}\n"
            f"**Hosted by:** <@{self.host_id}>\n"
            f"**Claimed at:** {discord.utils.format_dt(discord.utils.utcnow(), 'T')}"
        )
        await interaction.response.edit_message(embed=embed, view=self)
        await interaction.message.reply(  # type: ignore[union-attr]
            f"🎉 **FLASH DROP:** {winner.mention} won **{self.prize}**! ⚡"
        )


class RoleSetupView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=120)
        self.roles: list[discord.Role] = []
        self.mode  = "any"
        self.done  = asyncio.Event()

    @discord.ui.select(cls=discord.ui.RoleSelect, min_values=0, max_values=5, placeholder="Required roles (optional)...")
    async def select_roles(self, interaction: discord.Interaction, select: discord.ui.RoleSelect) -> None:
        self.roles = list(select.values)
        await interaction.response.defer(ephemeral=True)

    @discord.ui.button(label="Confirm Roles", style=discord.ButtonStyle.green)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if len(self.roles) > 1:
            mode_view = discord.ui.View()
            sel = discord.ui.Select(options=[
                discord.SelectOption(label="Any (need at least one)", value="any"),
                discord.SelectOption(label="All (need every role)",   value="all"),
            ])
            async def mode_cb(i: discord.Interaction) -> None:
                self.mode = sel.values[0]
                await i.response.edit_message(content=f"Mode set: {self.mode}", view=None)
                self.done.set()
            sel.callback = mode_cb  # type: ignore[assignment]
            mode_view.add_item(sel)
            await interaction.response.edit_message(content="Select role requirement mode:", view=mode_view)
        else:
            await interaction.response.edit_message(content="Roles configured.", view=None)
            self.done.set()


class CancelScheduleView(discord.ui.View):
    def __init__(self, options: list) -> None:
        super().__init__(timeout=60)
        sel = discord.ui.Select(placeholder="Select a giveaway to cancel...", options=options)
        async def cb(i: discord.Interaction) -> None:
            await run_query("DELETE FROM scheduled_giveaways WHERE id=?", (int(sel.values[0]),))
            await i.response.edit_message(content="Scheduled giveaway cancelled.", view=None)
        sel.callback = cb  # type: ignore[assignment]
        self.add_item(sel)


class GiveawayCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        init_db()

    async def cog_load(self) -> None:
        self.check_giveaways.start()
        rows = await run_query("SELECT message_id, guild_id, ended FROM giveaways", fetch="all")
        for mid, guild_id, ended in (rows or []):  # type: ignore[union-attr]
            if not ended:
                v = EnterView(self.bot, mid, guild_id)
                await v.init_button()
                self.bot.add_view(v)
            else:
                self.bot.add_view(SummaryView(self.bot, mid, guild_id))

    async def cog_unload(self) -> None:
        self.check_giveaways.cancel()

    async def end_giveaway(self, d: dict) -> None:
        if not d:
            return
        await run_query("UPDATE giveaways SET ended=1 WHERE message_id=? AND ended=0", (d["message_id"],))
        entries = await run_query("SELECT user_id FROM entries WHERE message_id=?", (d["message_id"],), "all")
        pool    = [r[0] for r in entries]  # type: ignore[union-attr]
        random.shuffle(pool)

        ch  = self.bot.get_channel(d["channel_id"]) or await self.bot.fetch_channel(d["channel_id"])
        msg = await ch.fetch_message(d["message_id"])  # type: ignore[union-attr]

        if not pool:
            await msg.edit(
                embed=await giveaway_embed(self.bot, d, True),
                view=SummaryView(self.bot, d["message_id"], d["guild_id"]),
            )
            await msg.reply("Giveaway ended with no entries.")
            return

        winners = random.sample(pool, min(d["winners_count"], len(pool)))
        for u in winners:
            await run_query("INSERT INTO winners VALUES (?,?)", (d["message_id"], u))

        await msg.edit(
            embed=await giveaway_embed(self.bot, d, True),
            view=SummaryView(self.bot, d["message_id"], d["guild_id"]),
        )
        mentions = ", ".join(f"<@{u}>" for u in winners)
        await msg.reply(f"🎉 Congratulations {mentions}! You won **{d['prize']}**!")

        guild = self.bot.get_guild(d["guild_id"])
        for uid in winners:
            try:
                u = await self.bot.fetch_user(uid)
                await u.send(f"🎊 Congratulations! You won **{d['prize']}** in **{guild.name}**! 🎊")  # type: ignore[union-attr]
            except Exception:
                pass

    @tasks.loop(seconds=10)
    async def check_giveaways(self) -> None:
        try:
            now    = int(discord.utils.utcnow().timestamp())
            to_end = await run_query("SELECT message_id FROM giveaways WHERE ended=0 AND end_ts <= ?", (now,), "all")
            for (mid,) in (to_end or []):  # type: ignore[union-attr]
                d = await read_giveaway(mid)
                if d:
                    await self.end_giveaway(d)

            to_start = await run_query("SELECT * FROM scheduled_giveaways WHERE start_ts <= ?", (now,), "all")
            for row in (to_start or []):  # type: ignore[union-attr]
                rid, guild_id, cid, prize, desc, host, start, dur, winc, rids, rmod, block = row
                try:
                    channel = self.bot.get_channel(cid) or await self.bot.fetch_channel(cid)
                    end_ts  = int((discord.utils.utcnow() + timedelta(minutes=dur)).timestamp())
                    d = {
                        "message_id":      0,
                        "guild_id":        guild_id,
                        "channel_id":      cid,
                        "prize":           prize,
                        "description":     desc,
                        "host_id":         host,
                        "end_ts":          end_ts,
                        "winners_count":   winc,
                        "role_ids":        [int(x) for x in rids.split(",") if x] if rids else [],
                        "role_mode":       rmod,
                        "ended":           False,
                        "blocked_role_id": block,
                    }
                    msg    = await channel.send(embed=await giveaway_embed(self.bot, d))  # type: ignore[union-attr]
                    d["message_id"] = msg.id
                    await run_query(
                        "INSERT INTO giveaways VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (msg.id, guild_id, cid, prize, desc, host, end_ts, winc, rids, rmod, 0, block),
                    )
                    v = EnterView(self.bot, msg.id, guild_id)
                    await v.init_button()
                    await msg.edit(view=v)
                    await run_query("DELETE FROM scheduled_giveaways WHERE id=?", (rid,))
                except Exception as e:
                    print(f"Scheduled giveaway start error: {e}")
        except Exception as e:
            print(f"check_giveaways error: {e}")

    @check_giveaways.before_loop
    async def before_check(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="giveaway_create", description="Start a new giveaway")
    @app_commands.describe(
        prize="The prize",
        duration="Duration: use m/h/d (e.g. 10m, 2h, 1d)",
        winners="Number of winners",
        channel="Channel to post in (defaults to current)",
        description="Optional description",
        blocked_role="Role blocked from entering",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_create(
        self,
        interaction: discord.Interaction,
        prize: str,
        duration: str,
        winners: int,
        channel: discord.TextChannel | None = None,
        description: str | None = None,
        blocked_role: discord.Role | None = None,
    ) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return

        minutes = _parse_duration(duration)
        if minutes is None:
            await interaction.response.send_message("Invalid duration. Examples: `10m` `2h` `1d`", ephemeral=True)
            return

        rs = RoleSetupView()
        await interaction.response.send_message("Select required roles (or skip):", view=rs, ephemeral=True)
        await rs.done.wait()

        target = channel or interaction.channel
        end_ts = int((discord.utils.utcnow() + timedelta(minutes=minutes)).timestamp())
        r_ids  = ",".join(str(r.id) for r in rs.roles)
        d = {
            "message_id":      0,
            "guild_id":        interaction.guild.id,  # type: ignore[union-attr]
            "channel_id":      target.id,  # type: ignore[union-attr]
            "prize":           prize,
            "description":     description or "",
            "host_id":         interaction.user.id,
            "end_ts":          end_ts,
            "winners_count":   winners,
            "role_ids":        [r.id for r in rs.roles],
            "role_mode":       rs.mode,
            "ended":           False,
            "blocked_role_id": blocked_role.id if blocked_role else None,
        }
        msg = await target.send(embed=await giveaway_embed(self.bot, d))  # type: ignore[union-attr]
        d["message_id"] = msg.id
        await run_query(
            "INSERT INTO giveaways VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (msg.id, interaction.guild.id, target.id, prize, description or "",  # type: ignore[union-attr]
             interaction.user.id, end_ts, winners, r_ids, rs.mode, 0,
             blocked_role.id if blocked_role else None),
        )
        v = EnterView(self.bot, msg.id, interaction.guild.id)  # type: ignore[union-attr]
        await v.init_button()
        await msg.edit(view=v)

    @app_commands.command(name="giveaway_schedule", description="Schedule a giveaway to start later")
    @app_commands.describe(
        start_at="When to start: relative (10m/2h/1d) or DD/MM/YYYY HH:MM UTC",
        prize="The prize",
        duration="Duration after start: m/h/d",
        winners="Number of winners",
        channel="Channel to post in",
        description="Optional description",
        blocked_role="Role blocked from entering",
    )
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_schedule(
        self,
        interaction: discord.Interaction,
        start_at: str,
        prize: str,
        duration: str,
        winners: int,
        channel: discord.TextChannel | None = None,
        description: str | None = None,
        blocked_role: discord.Role | None = None,
    ) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return

        start = _parse_timestamp(start_at)
        if not start or start < int(discord.utils.utcnow().timestamp()):
            await interaction.response.send_message("Invalid or past start time.", ephemeral=True)
            return

        dur = _parse_duration(duration)
        if dur is None:
            await interaction.response.send_message("Invalid duration.", ephemeral=True)
            return

        rs = RoleSetupView()
        await interaction.response.send_message("Select required roles (or skip):", view=rs, ephemeral=True)
        await rs.done.wait()

        target = channel or interaction.channel
        await run_query(
            "INSERT INTO scheduled_giveaways "
            "(guild_id, channel_id, prize, description, host_id, start_ts, duration_minutes, "
            "winners_count, role_ids, role_mode, blocked_role_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (interaction.guild.id, target.id, prize, description or "", interaction.user.id,  # type: ignore[union-attr]
             start, dur, winners, ",".join(str(r.id) for r in rs.roles), rs.mode,
             blocked_role.id if blocked_role else None),
        )
        await interaction.edit_original_response(content=f"Giveaway scheduled for <t:{start}:F>.", view=None)

    @app_commands.command(name="giveaway_drop", description="First person to click wins instantly")
    @app_commands.describe(prize="The prize for the flash drop")
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_drop(self, interaction: discord.Interaction, prize: str) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        embed = discord.Embed(
            title="⚡ FLASH DROP ⚡",
            color=discord.Color(ACTIVE_COLOR),
            description=f"**{prize}**\n\n**Hosted by:** {interaction.user.mention}\n\n👇 **First to click wins!** 👇",
        )
        embed.set_footer(text=FOOTER_TEXT)
        await interaction.response.send_message("Drop posted!", ephemeral=True)
        await interaction.channel.send(embed=embed, view=DropView(interaction.user.id, prize))  # type: ignore[union-attr]

    @app_commands.command(name="giveaway_end", description="End an active giveaway immediately")
    @app_commands.describe(message_id="The message ID of the giveaway")
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_end(self, interaction: discord.Interaction, message_id: str) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        try:
            mid = int(message_id)
        except ValueError:
            await interaction.response.send_message("Invalid message ID.", ephemeral=True)
            return
        d = await read_giveaway(mid)
        if not d:
            await interaction.response.send_message("Giveaway not found.", ephemeral=True)
            return
        if d["ended"]:
            await interaction.response.send_message("This giveaway already ended.", ephemeral=True)
            return
        await self.end_giveaway(d)
        await interaction.response.send_message("Giveaway ended.", ephemeral=True)

    @app_commands.command(name="giveaway_reroll", description="Reroll winner(s) for an ended giveaway")
    @app_commands.describe(message_id="The message ID of the giveaway")
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_reroll(self, interaction: discord.Interaction, message_id: str) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        try:
            mid = int(message_id)
        except ValueError:
            await interaction.response.send_message("Invalid message ID.", ephemeral=True)
            return
        d = await read_giveaway(mid)
        if not d or not d["ended"]:
            await interaction.response.send_message("Giveaway not found or still active.", ephemeral=True)
            return
        winner_rows = await run_query("SELECT user_id FROM winners WHERE message_id=?", (mid,), "all")
        current     = [r[0] for r in winner_rows]  # type: ignore[union-attr]
        if not current:
            await interaction.response.send_message("No winners to reroll.", ephemeral=True)
            return
        options = []
        for uid in current:
            try:
                u    = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                name = u.name
            except Exception:
                name = f"Unknown ({uid})"
            options.append(discord.SelectOption(label=name, value=str(uid), description=f"ID: {uid}"))
        await interaction.response.send_message(
            "Select winner(s) to reroll:",
            view=RerollSelectView(self.bot, d, current, options),
            ephemeral=True,
        )

    @app_commands.command(name="giveaway_list", description="List all active giveaways")
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_list(self, interaction: discord.Interaction) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        rows = await run_query("SELECT message_id, prize FROM giveaways WHERE guild_id=? AND ended=0", (interaction.guild.id,), "all")  # type: ignore[union-attr]
        text = "\n".join(f"`{r[0]}` — **{r[1]}**" for r in rows) if rows else "No active giveaways."  # type: ignore[union-attr]
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(name="giveaway_info", description="View info for a specific giveaway")
    @app_commands.describe(message_id="The message ID of the giveaway")
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_info(self, interaction: discord.Interaction, message_id: str) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        d = await read_giveaway(int(message_id))
        if not d:
            await interaction.response.send_message("Not found.", ephemeral=True)
            return
        await interaction.response.send_message(embed=await giveaway_embed(self.bot, d, d["ended"]), ephemeral=True)

    @app_commands.command(name="schedule_list", description="List upcoming scheduled giveaways")
    @app_commands.default_permissions(manage_guild=True)
    async def schedule_list(self, interaction: discord.Interaction) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        rows = await run_query("SELECT id, prize, start_ts FROM scheduled_giveaways WHERE guild_id=?", (interaction.guild.id,), "all")  # type: ignore[union-attr]
        if not rows:
            await interaction.response.send_message("No scheduled giveaways.", ephemeral=True)
            return
        text = "\n".join(f"**ID {r[0]}** | {r[1]} | starts <t:{r[2]}:R>" for r in rows)  # type: ignore[union-attr]
        await interaction.response.send_message(text, ephemeral=True)

    @app_commands.command(name="schedule_cancel", description="Cancel a scheduled giveaway")
    @app_commands.default_permissions(manage_guild=True)
    async def schedule_cancel(self, interaction: discord.Interaction) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        rows = await run_query("SELECT id, prize, start_ts FROM scheduled_giveaways WHERE guild_id=?", (interaction.guild.id,), "all")  # type: ignore[union-attr]
        if not rows:
            await interaction.response.send_message("No scheduled giveaways.", ephemeral=True)
            return
        opts = [
            discord.SelectOption(
                label=r[1][:100],  # type: ignore[index]
                value=str(r[0]),  # type: ignore[index]
                description=f"Starts {datetime.fromtimestamp(r[2], timezone.utc).strftime('%d/%m/%Y %H:%M')} UTC",  # type: ignore[index]
            )
            for r in rows[:25]  # type: ignore[union-attr]
        ]
        await interaction.response.send_message("Select a scheduled giveaway to cancel:", view=CancelScheduleView(opts), ephemeral=True)

    @app_commands.command(name="giveaway_help", description="Show all giveaway commands")
    @app_commands.default_permissions(manage_guild=True)
    async def giveaway_help(self, interaction: discord.Interaction) -> None:
        if not await has_permission(interaction.user):  # type: ignore[arg-type]
            await interaction.response.send_message("No permission.", ephemeral=True)
            return
        embed = discord.Embed(title="🎁 Giveaway Commands", color=discord.Color(ACTIVE_COLOR))
        embed.add_field(
            name="Core",
            value=(
                "**/giveaway_create** — Start a giveaway now\n"
                "**/giveaway_schedule** — Schedule for later\n"
                "**/giveaway_drop** — Flash claim event\n"
                "**/giveaway_end** — End a giveaway early\n"
                "**/giveaway_reroll** — Reroll winner(s)"
            ),
            inline=False,
        )
        embed.add_field(
            name="Management",
            value=(
                "**/giveaway_list** — List active giveaways\n"
                "**/giveaway_info** — View a specific giveaway\n"
                "**/schedule_list** — View scheduled giveaways\n"
                "**/schedule_cancel** — Cancel a scheduled giveaway"
            ),
            inline=False,
        )
        embed.set_footer(text=FOOTER_TEXT)
        await interaction.response.send_message(embed=embed, ephemeral=True)


def _parse_duration(s: str) -> int | None:
    s = s.strip()
    if s.isdigit():
        return int(s)
    m = re.match(r"^(\d+)([mhd])$", s.lower())
    if not m:
        return None
    val, unit = int(m.group(1)), m.group(2)
    return val * (1 if unit == "m" else 60 if unit == "h" else 1440)


def _parse_timestamp(s: str) -> int | None:
    m = re.match(r"^(\d+)([mhd])$", s.lower().strip())
    if m:
        val, unit = int(m.group(1)), m.group(2)
        secs = val * (60 if unit == "m" else 3600 if unit == "h" else 86400)
        return int((discord.utils.utcnow() + timedelta(seconds=secs)).timestamp())
    for fmt in ("%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M"):
        try:
            return int(datetime.strptime(s.strip(), fmt).replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
    return None


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GiveawayCog(bot))
