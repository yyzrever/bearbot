import asyncio
import json
import os
import re
import sqlite3
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.config import APP_BASE_URL, DATA_DIR, FOOTER_TEXT, VERIFIED_ROLE
from utils.drand import (
    draw_round,
    entrant_hash,
    format_id_list,
    normalize_ids,
    parse_id_list,
    round_available_at,
    select_winners,
    wait_for_round,
)
from utils.helpers import (
    Database,
    ephemeral_send,
    is_mod_interaction,
    log,
    quiet,
    resolve_message,
    resolve_user_name,
)

ACTIVE_COLOR = 0x5865F2
ENDED_COLOR  = 0xED4245

MAX_WINNERS          = 50
MAX_DURATION_MINUTES = 525600
ROLE_SETUP_TIMEOUT   = 180
SELECT_OPTION_LIMIT  = 25
ANNOUNCED_LIMIT      = 512
SEAL_PUBLISH_MARGIN  = 5

IDLE_INTERVAL     = 10
IMMINENT_INTERVAL = 2
IMMINENT_WINDOW   = 15
PENDING_INTERVAL  = 10

INITIAL_ATTEMPT = 0

db = Database(os.path.join(DATA_DIR, "giveaways.db"))

SCHEMA = (
    """
        CREATE TABLE IF NOT EXISTS giveaways (
            message_id      INTEGER PRIMARY KEY,
            guild_id        INTEGER,
            channel_id      INTEGER,
            prize           TEXT,
            description     TEXT,
            host_id         INTEGER,
            end_ts          INTEGER,
            winners_count   INTEGER,
            role_ids        TEXT,
            role_mode       TEXT,
            ended           INTEGER
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS entries (
            message_id INTEGER,
            user_id    INTEGER,
            PRIMARY KEY (message_id, user_id)
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS winners (
            message_id INTEGER,
            user_id    INTEGER
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS proofs (
            message_id     INTEGER,
            attempt        INTEGER,
            drand_round    INTEGER,
            entrant_ids    TEXT,
            entrant_hash   TEXT,
            excluded_ids   TEXT,
            replace_ids    TEXT,
            winners_needed INTEGER,
            randomness     TEXT,
            signature      TEXT,
            winner_ids     TEXT,
            created_ts     INTEGER,
            commit_msg_id  INTEGER,
            commit_ts      INTEGER,
            entrant_names  TEXT,
            PRIMARY KEY (message_id, attempt)
        )
    """,
    "CREATE INDEX IF NOT EXISTS idx_giveaways_active ON giveaways(ended, end_ts)",
    "CREATE INDEX IF NOT EXISTS idx_winners_message ON winners(message_id)",
    "CREATE INDEX IF NOT EXISTS idx_proofs_pending ON proofs(message_id, attempt) "
    "WHERE randomness IS NULL",
)

GIVEAWAY_COLUMNS = (
    "message_id, guild_id, channel_id, prize, description, host_id, end_ts, "
    "winners_count, role_ids, role_mode, ended, drand_round"
)
PROOF_COLUMNS = (
    "drand_round, entrant_ids, entrant_hash, excluded_ids, replace_ids, winners_needed, "
    "randomness, signature, winner_ids, created_ts, commit_msg_id, commit_ts, entrant_names"
)


def init_db() -> None:
    db.setup(*SCHEMA)
    db.migrate("giveaways", (("drand_round", "INTEGER"),))
    db.migrate("proofs", (
        ("commit_msg_id", "INTEGER"),
        ("commit_ts", "INTEGER"),
        ("entrant_names", "TEXT"),
    ))


def missing_required_roles(user_role_ids: set, required_role_ids: list) -> list:
    return [role_id for role_id in required_role_ids if role_id not in user_role_ids]


def role_requirement_satisfied(user_role_ids: set, required_role_ids: list, mode: str) -> bool:
    if not required_role_ids:
        return True
    missing = missing_required_roles(user_role_ids, required_role_ids)
    if mode == "all":
        return not missing
    return len(missing) < len(required_role_ids)


def entry_rejection(user_role_ids: set, required_role_ids: list, role_mode: str) -> str | None:
    if VERIFIED_ROLE not in user_role_ids:
        return "verified"
    if not role_requirement_satisfied(user_role_ids, required_role_ids, role_mode):
        return "roles"
    return None


def poll_interval(nearest_end_ts: int | None, now: int) -> int:
    if nearest_end_ts is None:
        return IDLE_INTERVAL
    if nearest_end_ts - now <= IMMINENT_WINDOW:
        return IMMINENT_INTERVAL
    return IDLE_INTERVAL


def committed_or_fresh_round(committed: int | None, now: int) -> int:
    if committed and round_available_at(int(committed)) - now >= SEAL_PUBLISH_MARGIN:
        return int(committed)
    return draw_round(now)


def verify_url(message_id: int) -> str:
    return f"{APP_BASE_URL}/giveaway/{message_id}"


def seal_text(round_no: int, commitment: str, entrant_count: int) -> str:
    publishes = round_available_at(round_no)
    noun      = "entrant" if entrant_count == 1 else "entrants"
    return (
        f"🔒 **Entries closed** · {entrant_count} {noun} · winner comes from drand round "
        f"`{round_no}`, not generated yet (publishes <t:{publishes}:T>)\n"
        f"Sealed list `{commitment}`"
    )


def parse_duration(value: str) -> int | None:
    value = value.strip()
    if value.isdigit():
        minutes = int(value)
    else:
        match = re.match(r"^(\d+)([mhd])$", value.lower())
        if not match:
            return None
        amount, unit = int(match.group(1)), match.group(2)
        minutes = amount * (1 if unit == "m" else 60 if unit == "h" else 1440)
    if minutes < 1 or minutes > MAX_DURATION_MINUTES:
        return None
    return minutes


async def read_giveaway(message_id: int) -> dict | None:
    row = await db.fetch_one(
        f"SELECT {GIVEAWAY_COLUMNS} FROM giveaways WHERE message_id=?", (message_id,)
    )
    if not row:
        return None
    return {
        "message_id":    row[0],
        "guild_id":      row[1],
        "channel_id":    row[2],
        "prize":         row[3],
        "description":   row[4],
        "host_id":       row[5],
        "end_ts":        row[6],
        "winners_count": row[7],
        "role_ids":      parse_id_list(row[8]),
        "role_mode":     row[9],
        "ended":         bool(row[10]),
        "drand_round":   row[11],
    }


def _decode_names(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


async def read_proof(message_id: int, attempt: int) -> dict | None:
    row = await db.fetch_one(
        f"SELECT {PROOF_COLUMNS} FROM proofs WHERE message_id=? AND attempt=?",
        (message_id, attempt),
    )
    if not row:
        return None
    return {
        "message_id":     message_id,
        "attempt":        attempt,
        "drand_round":    row[0],
        "entrant_ids":    parse_id_list(row[1]),
        "entrant_hash":   row[2],
        "excluded_ids":   parse_id_list(row[3]),
        "replace_ids":    parse_id_list(row[4]),
        "winners_needed": row[5],
        "randomness":     row[6],
        "signature":      row[7],
        "winner_ids":     parse_id_list(row[8]),
        "created_ts":     row[9],
        "commit_msg_id":  row[10],
        "commit_ts":      row[11],
        "entrant_names":  _decode_names(row[12]),
    }


async def store_commitment(
    message_id: int,
    attempt: int,
    round_no: int,
    entrants: list,
    excluded: list,
    replaced: list,
    needed: int,
) -> None:
    sealed = normalize_ids(entrants)
    await db.execute(
        "INSERT OR REPLACE INTO proofs (message_id, attempt, drand_round, entrant_ids, "
        "entrant_hash, excluded_ids, replace_ids, winners_needed, randomness, signature, "
        "winner_ids, created_ts) VALUES (?,?,?,?,?,?,?,?,NULL,NULL,NULL,?)",
        (
            message_id, attempt, round_no,
            format_id_list(sealed), entrant_hash(sealed),
            format_id_list(normalize_ids(excluded)), format_id_list(normalize_ids(replaced)),
            needed, int(time.time()),
        ),
    )


async def record_seal(message_id: int, attempt: int, seal: discord.Message | None) -> None:
    if not seal:
        return
    await db.execute(
        "UPDATE proofs SET commit_msg_id=?, commit_ts=? WHERE message_id=? AND attempt=?",
        (seal.id, int(seal.created_at.timestamp()), message_id, attempt),
    )


async def entry_count(message_id: int) -> int:
    return await db.fetch_value(
        "SELECT COUNT(*) FROM entries WHERE message_id=?", (message_id,), 0
    )


async def entrant_ids(message_id: int) -> list[int]:
    return normalize_ids(await db.fetch_column(
        "SELECT user_id FROM entries WHERE message_id=?", (message_id,)
    ))


async def winner_ids(message_id: int) -> list[int]:
    return await db.fetch_column(
        "SELECT user_id FROM winners WHERE message_id=?", (message_id,)
    )


async def replace_winners(message_id: int, winners: list[int]) -> None:
    await db.execute("DELETE FROM winners WHERE message_id=?", (message_id,))
    for user_id in winners:
        await db.execute(
            "INSERT INTO winners (message_id, user_id) VALUES (?,?)", (message_id, user_id)
        )


async def giveaway_embed(d: dict, ended: bool = False) -> discord.Embed:
    embed = discord.Embed(
        color=discord.Color(ENDED_COLOR if ended else ACTIVE_COLOR), title="🎁 Giveaway"
    )
    embed.description = f"**{d['prize']}**"
    if d.get("description"):
        embed.description += f"\n{d['description']}"

    total   = await entry_count(d["message_id"])
    ends_at = datetime.fromtimestamp(d["end_ts"], timezone.utc)

    if ended:
        winners  = await winner_ids(d["message_id"])
        win_text = ", ".join(f"<@{user_id}>" for user_id in winners) if winners else "No winners."
        info = (
            f"**Ended:** {discord.utils.format_dt(ends_at, 'f')}\n"
            f"**Winners:** {win_text}\n"
            f"**Hosted by:** <@{d['host_id']}>\n"
            f"**Total Entries:** {total}"
        )
    else:
        info = (
            f"**Ends:** {discord.utils.format_dt(ends_at, 'f')} "
            f"({discord.utils.format_dt(ends_at, 'R')})\n"
            f"**Winners:** {d['winners_count']}\n"
            f"**Hosted by:** <@{d['host_id']}>\n"
            f"**Required Role:** <@&{VERIFIED_ROLE}>\n"
        )
        extra = [role_id for role_id in d["role_ids"] if role_id != VERIFIED_ROLE]
        if extra:
            many  = len(extra) > 1
            label = "Additional Roles" if many else "Additional Role"
            info += f"**{label}:** {', '.join(f'<@&{role_id}>' for role_id in extra)}\n"
            if many:
                info += f"**Role mode:** {(d['role_mode'] or 'any').capitalize()}\n"
        info += f"**Total Entries:** {total}"

    embed.add_field(name="Giveaway Information", value=info, inline=False)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class LeaveConfirmView(discord.ui.View):
    def __init__(self, bot: commands.Bot, message_id: int):
        super().__init__(timeout=15)
        self.bot        = bot
        self.message_id = message_id

    @discord.ui.button(label="Leave Giveaway", style=discord.ButtonStyle.red)
    async def leave_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await db.execute(
            "DELETE FROM entries WHERE message_id=? AND user_id=?",
            (self.message_id, interaction.user.id),
        )
        giveaway = await read_giveaway(self.message_id)
        if giveaway:
            with quiet("refresh giveaway embed"):
                message = await resolve_message(
                    self.bot, giveaway["channel_id"], self.message_id
                )
                await message.edit(embed=await giveaway_embed(giveaway))
        await interaction.response.edit_message(content="You have left the giveaway.", view=None)


class EnterView(discord.ui.View):
    def __init__(self, bot: commands.Bot, message_id: int, guild_id: int):
        super().__init__(timeout=None)
        self.bot        = bot
        self.message_id = message_id
        self.guild_id   = guild_id

    async def init_button(self) -> None:
        button = discord.ui.Button(
            label="Enter Giveaway",
            style=discord.ButtonStyle.blurple,
            custom_id=f"ent_{self.message_id}",
        )
        button.callback = self.enter_callback
        self.add_item(button)

    async def enter_callback(self, interaction: discord.Interaction) -> None:
        giveaway = await read_giveaway(self.message_id)
        if not giveaway or giveaway["ended"] or giveaway["end_ts"] <= int(time.time()):
            await ephemeral_send(interaction, "This giveaway has ended.")
            return

        already = await db.fetch_one(
            "SELECT user_id FROM entries WHERE message_id=? AND user_id=?",
            (self.message_id, interaction.user.id),
        )
        if already:
            await interaction.response.send_message(
                "Already entered. Do you want to leave?",
                view=LeaveConfirmView(self.bot, self.message_id),
                ephemeral=True,
            )
            return

        role_ids  = {role.id for role in getattr(interaction.user, "roles", [])}
        rejection = entry_rejection(role_ids, giveaway["role_ids"], giveaway["role_mode"])

        if rejection == "verified":
            await ephemeral_send(
                interaction, f"You must be <@&{VERIFIED_ROLE}> to enter giveaways."
            )
            return
        if rejection == "roles":
            if giveaway["role_mode"] == "all":
                missing  = missing_required_roles(role_ids, giveaway["role_ids"])
                mentions = ", ".join(f"<@&{role_id}>" for role_id in missing)
                await ephemeral_send(
                    interaction, f"You are missing required roles: {mentions}"
                )
            else:
                mentions = ", ".join(f"<@&{role_id}>" for role_id in giveaway["role_ids"])
                await ephemeral_send(
                    interaction, f"You need at least one of these roles: {mentions}"
                )
            return

        try:
            await db.execute(
                "INSERT INTO entries (message_id, user_id) VALUES (?,?)",
                (self.message_id, interaction.user.id),
            )
        except sqlite3.IntegrityError:
            await ephemeral_send(interaction, "Already entered ✅")
            return

        with quiet("refresh giveaway embed"):
            if interaction.message:
                await interaction.message.edit(embed=await giveaway_embed(giveaway))
        await ephemeral_send(interaction, "Entered Giveaway ✅")


class VerifyView(discord.ui.View):
    def __init__(self, message_id: int):
        super().__init__(timeout=None)
        self.add_item(discord.ui.Button(
            label="Provably Fair",
            style=discord.ButtonStyle.link,
            emoji="🔍",
            url=verify_url(message_id),
        ))


class RerollSelectView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        cog: "GiveawayCog",
        giveaway: dict,
        current_winners: list,
        options: list,
    ):
        super().__init__(timeout=60)
        self.bot               = bot
        self.cog               = cog
        self.giveaway          = giveaway
        self.current_winners   = current_winners
        self.select.options    = options[:SELECT_OPTION_LIMIT]
        self.select.max_values = max(1, min(len(options), SELECT_OPTION_LIMIT))

    @discord.ui.select(placeholder="Select winner(s) to reroll...")
    async def select(self, interaction: discord.Interaction, select: discord.ui.Select) -> None:
        await interaction.response.defer(ephemeral=True)
        message_id = self.giveaway["message_id"]
        to_replace = [int(value) for value in select.values]

        sealed   = await read_proof(message_id, INITIAL_ATTEMPT)
        entrants = sealed["entrant_ids"] if sealed else await entrant_ids(message_id)
        pool     = [user_id for user_id in entrants if user_id not in self.current_winners]
        if len(pool) < len(to_replace):
            await interaction.followup.send("Not enough participants to reroll.", ephemeral=True)
            return

        attempt  = await self.cog.next_attempt(message_id)
        round_no = draw_round(int(time.time()))
        await store_commitment(
            message_id, attempt, round_no, entrants,
            excluded=self.current_winners, replaced=to_replace, needed=len(to_replace),
        )
        seal = await self.cog.publish_seal(self.giveaway, round_no, entrants, attempt)
        await record_seal(message_id, attempt, seal)

        self.cog.schedule_resolve(message_id, attempt)
        await interaction.edit_original_response(
            content=f"Reroll sealed to drand round `{round_no}`. Winners announced once it publishes.",
            view=None,
        )


class RoleSetupView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=ROLE_SETUP_TIMEOUT)
        self.roles: list[discord.Role] = []
        self.mode      = "any"
        self.done      = asyncio.Event()
        self.timed_out = False

    async def on_timeout(self) -> None:
        self.timed_out = True
        self.done.set()

    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        min_values=0,
        max_values=5,
        placeholder="Required roles (optional)...",
    )
    async def select_roles(
        self, interaction: discord.Interaction, select: discord.ui.RoleSelect
    ) -> None:
        self.roles = list(select.values)
        await interaction.response.defer(ephemeral=True)

    @discord.ui.button(label="Confirm Roles", style=discord.ButtonStyle.green)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if len(self.roles) <= 1:
            await interaction.response.edit_message(content="Roles configured.", view=None)
            self.done.set()
            return

        mode_view = discord.ui.View()
        selector  = discord.ui.Select(options=[
            discord.SelectOption(label="Any (need at least one)", value="any"),
            discord.SelectOption(label="All (need every role)",   value="all"),
        ])

        async def on_mode(inner: discord.Interaction) -> None:
            self.mode = selector.values[0]
            await inner.response.edit_message(content=f"Mode set: {self.mode}", view=None)
            self.done.set()

        selector.callback = on_mode  # type: ignore[assignment]
        mode_view.add_item(selector)
        await interaction.response.edit_message(
            content="Select role requirement mode:", view=mode_view
        )


class GiveawayCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot       = bot
        self._interval = IDLE_INTERVAL
        self._resolving: set[tuple[int, int]] = set()
        self._announced: OrderedDict[tuple[int, int], None] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()
        init_db()

    async def cog_load(self) -> None:
        self.check_giveaways.start()
        self.resolve_pending.start()
        for message_id, guild_id, ended in await db.fetch_all(
            "SELECT message_id, guild_id, ended FROM giveaways"
        ):
            if ended:
                continue
            view = EnterView(self.bot, message_id, guild_id)
            await view.init_button()
            self.bot.add_view(view)

    async def cog_unload(self) -> None:
        self.check_giveaways.cancel()
        self.resolve_pending.cancel()
        for task in list(self._tasks):
            task.cancel()

    async def giveaway_message(self, giveaway: dict) -> discord.Message:
        return await resolve_message(
            self.bot, giveaway["channel_id"], giveaway["message_id"]
        )

    async def next_attempt(self, message_id: int) -> int:
        highest = await db.fetch_value(
            "SELECT MAX(attempt) FROM proofs WHERE message_id=?", (message_id,)
        )
        return INITIAL_ATTEMPT if highest is None else int(highest) + 1

    async def publish_seal(
        self, giveaway: dict, round_no: int, entrants: list, attempt: int
    ) -> discord.Message | None:
        try:
            message = await self.giveaway_message(giveaway)
            header  = "" if attempt == INITIAL_ATTEMPT else f"🔁 **Reroll #{attempt}** · "
            return await message.reply(
                f"{header}{seal_text(round_no, entrant_hash(entrants), len(entrants))}"
            )
        except Exception as error:
            log.error(f"seal publish failed for {giveaway['message_id']}: {error}")
            return None

    def schedule_resolve(self, message_id: int, attempt: int) -> None:
        key = (message_id, attempt)
        if key in self._resolving:
            return
        self._resolving.add(key)
        task = asyncio.create_task(self.resolve_proof(message_id, attempt))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def end_giveaway(self, giveaway: dict) -> None:
        if not giveaway:
            return
        message_id = giveaway["message_id"]
        claimed    = await db.modified(
            "UPDATE giveaways SET ended=1 WHERE message_id=? AND ended=0", (message_id,)
        )
        if not claimed:
            return

        entrants = await entrant_ids(message_id)
        if not entrants:
            try:
                message = await self.giveaway_message(giveaway)
                await message.edit(
                    embed=await giveaway_embed(giveaway, True), view=VerifyView(message_id)
                )
                await message.reply("Giveaway ended with no entries.")
            except Exception as error:
                log.error(f"empty giveaway {message_id} close failed: {error}")
            return

        round_no = committed_or_fresh_round(giveaway.get("drand_round"), int(time.time()))
        needed   = min(giveaway["winners_count"], len(entrants))
        await store_commitment(message_id, INITIAL_ATTEMPT, round_no, entrants, [], [], needed)
        seal = await self.publish_seal(giveaway, round_no, entrants, INITIAL_ATTEMPT)
        await record_seal(message_id, INITIAL_ATTEMPT, seal)
        self.schedule_resolve(message_id, INITIAL_ATTEMPT)

    async def resolve_proof(self, message_id: int, attempt: int) -> None:
        key = (message_id, attempt)
        self._resolving.add(key)
        try:
            proof    = await read_proof(message_id, attempt)
            giveaway = await read_giveaway(message_id)
            if not proof or proof["randomness"] or not giveaway:
                return

            beacon = await wait_for_round(proof["drand_round"])
            if not beacon:
                await self.announce_delay(giveaway, proof)
                return

            picks = select_winners(
                beacon["randomness"],
                proof["entrant_ids"],
                proof["winners_needed"],
                proof["excluded_ids"],
            )
            names = await self.resolve_names(giveaway, proof["entrant_ids"])
            await db.execute(
                "UPDATE proofs SET randomness=?, signature=?, winner_ids=?, entrant_names=? "
                "WHERE message_id=? AND attempt=?",
                (
                    beacon["randomness"], beacon["signature"], format_id_list(picks),
                    json.dumps(names), message_id, attempt,
                ),
            )

            if attempt == INITIAL_ATTEMPT:
                final = picks
            else:
                current = await winner_ids(message_id)
                final   = [u for u in current if u not in proof["replace_ids"]] + picks
            await replace_winners(message_id, final)

            self._announced.pop(key, None)
            await self.announce(giveaway, proof, picks)
        except Exception as error:
            log.error(f"resolve_proof {message_id}/{attempt} failed: {error}")
        finally:
            self._resolving.discard(key)

    async def resolve_names(self, giveaway: dict, user_ids: list) -> dict:
        guild = self.bot.get_guild(giveaway["guild_id"])
        if not guild:
            return {}
        names: dict = {}
        with quiet(f"name lookup for {giveaway['message_id']}"):
            for user_id in user_ids:
                member = guild.get_member(user_id)
                if member:
                    names[str(user_id)] = str(member.name)
        return names

    async def announce_delay(self, giveaway: dict, proof: dict) -> None:
        key = (giveaway["message_id"], proof["attempt"])
        if key in self._announced:
            return
        self._announced[key] = None
        while len(self._announced) > ANNOUNCED_LIMIT:
            self._announced.popitem(last=False)
        try:
            message = await self.giveaway_message(giveaway)
            await message.reply(
                f"⏳ drand round `{proof['drand_round']}` is not reachable yet. "
                "The draw is sealed and will resolve automatically — no winner has been picked."
            )
        except Exception as error:
            log.error(f"delay notice failed for {giveaway['message_id']}: {error}")

    async def announce(self, giveaway: dict, proof: dict, picks: list) -> None:
        message_id = giveaway["message_id"]
        mentions   = ", ".join(f"<@{user_id}>" for user_id in picks) or "nobody"
        try:
            message   = await self.giveaway_message(giveaway)
            refreshed = await read_giveaway(message_id) or giveaway
            await message.edit(
                embed=await giveaway_embed(refreshed, True), view=VerifyView(message_id)
            )
            verb = (
                "🎉 Congratulations"
                if proof["attempt"] == INITIAL_ATTEMPT
                else "🔄 Reroll complete! Congratulations"
            )
            await message.reply(f"{verb} {mentions}! You won **{giveaway['prize']}**!")
        except Exception as error:
            log.error(f"announce failed for {message_id}: {error}")

        guild      = self.bot.get_guild(giveaway["guild_id"])
        guild_name = guild.name if guild else "the server"
        await self.notify(
            proof["replace_ids"],
            f"Sorry, your win for **{giveaway['prize']}** was rerolled in **{guild_name}** 😔",
        )
        await self.notify(
            picks,
            f"🎊 Congratulations! You won **{giveaway['prize']}** in **{guild_name}**! 🎊",
        )

    async def notify(self, user_ids: list, content: str) -> None:
        for user_id in user_ids:
            with quiet(f"dm {user_id}"):
                user = await self.bot.fetch_user(user_id)
                await user.send(content)

    @tasks.loop(seconds=IDLE_INTERVAL)
    async def check_giveaways(self) -> None:
        now = int(discord.utils.utcnow().timestamp())
        try:
            active = await db.fetch_all(
                "SELECT message_id, end_ts FROM giveaways WHERE ended=0"
            )
        except Exception as error:
            log.error(f"check_giveaways query error: {error}")
            return

        for message_id, end_ts in active:
            if end_ts > now:
                continue
            try:
                giveaway = await read_giveaway(message_id)
                if giveaway:
                    await self.end_giveaway(giveaway)
            except Exception as error:
                log.error(f"check_giveaways failed to end {message_id}: {error}")

        self.tune_interval(min((e for _, e in active if e > now), default=None), now)

    def tune_interval(self, nearest_end_ts: int | None, now: int) -> None:
        target = poll_interval(nearest_end_ts, now)
        if target != self._interval:
            self._interval = target
            self.check_giveaways.change_interval(seconds=target)

    @tasks.loop(seconds=PENDING_INTERVAL)
    async def resolve_pending(self) -> None:
        try:
            pending = await db.fetch_all(
                "SELECT message_id, attempt FROM proofs WHERE randomness IS NULL"
            )
        except Exception as error:
            log.error(f"resolve_pending query error: {error}")
            return
        for message_id, attempt in pending:
            self.schedule_resolve(message_id, attempt)

    @check_giveaways.before_loop
    async def before_check(self) -> None:
        await self.bot.wait_until_ready()

    @resolve_pending.before_loop
    async def before_resolve(self) -> None:
        await self.bot.wait_until_ready()

    async def require_mod(self, interaction: discord.Interaction) -> bool:
        if is_mod_interaction(interaction):
            return True
        await interaction.response.send_message("No permission.", ephemeral=True)
        return False

    async def require_giveaway(
        self,
        interaction: discord.Interaction,
        message_id: str,
        missing: str = "Giveaway not found.",
    ) -> dict | None:
        try:
            parsed = int(message_id)
        except ValueError:
            await interaction.response.send_message("Invalid message ID.", ephemeral=True)
            return None
        giveaway = await read_giveaway(parsed)
        if not giveaway:
            await interaction.response.send_message(missing, ephemeral=True)
            return None
        return giveaway

    async def collect_roles(self, interaction: discord.Interaction) -> RoleSetupView | None:
        view = RoleSetupView()
        await interaction.response.send_message(
            "Select required roles (or skip):", view=view, ephemeral=True
        )
        try:
            await asyncio.wait_for(view.done.wait(), timeout=ROLE_SETUP_TIMEOUT + 10)
        except asyncio.TimeoutError:
            view.timed_out = True
        if view.timed_out:
            with quiet("role setup timeout notice"):
                await interaction.followup.send(
                    "Giveaway setup timed out. Nothing was created.", ephemeral=True
                )
            return None
        return view

    @app_commands.command(name="giveaway_create", description="Start a new giveaway")
    @app_commands.describe(
        prize="The prize",
        duration="Duration: use m/h/d (e.g. 10m, 2h, 1d)",
        winners="Number of winners",
        channel="Channel to post in (defaults to current)",
        description="Optional description",
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def giveaway_create(
        self,
        interaction: discord.Interaction,
        prize: str,
        duration: str,
        winners: int,
        channel: discord.TextChannel | None = None,
        description: str | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "This command can only be used in a server.", ephemeral=True
            )
            return
        if not await self.require_mod(interaction):
            return

        minutes = parse_duration(duration)
        if minutes is None:
            await interaction.response.send_message(
                f"Invalid duration. Use `10m`, `2h` or `1d` "
                f"(1 minute to {MAX_DURATION_MINUTES // 1440} days).",
                ephemeral=True,
            )
            return
        if winners < 1 or winners > MAX_WINNERS:
            await interaction.response.send_message(
                f"Winners must be between 1 and {MAX_WINNERS}.", ephemeral=True
            )
            return

        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.response.send_message(
                "Giveaways can only be posted in a text channel.", ephemeral=True
            )
            return

        roles = await self.collect_roles(interaction)
        if roles is None:
            return

        end_ts   = int((discord.utils.utcnow() + timedelta(minutes=minutes)).timestamp())
        round_no = draw_round(end_ts)
        giveaway = {
            "message_id":    0,
            "guild_id":      guild.id,
            "channel_id":    target.id,
            "prize":         prize,
            "description":   description or "",
            "host_id":       interaction.user.id,
            "end_ts":        end_ts,
            "winners_count": winners,
            "role_ids":      [role.id for role in roles.roles],
            "role_mode":     roles.mode,
            "ended":         False,
            "drand_round":   round_no,
        }
        message = await target.send(embed=await giveaway_embed(giveaway))
        giveaway["message_id"] = message.id
        await db.execute(
            f"INSERT INTO giveaways ({GIVEAWAY_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                message.id, guild.id, target.id, prize, description or "",
                interaction.user.id, end_ts, winners,
                ",".join(str(role.id) for role in roles.roles), roles.mode, 0, round_no,
            ),
        )
        view = EnterView(self.bot, message.id, guild.id)
        await view.init_button()
        await message.edit(view=view)

    @app_commands.command(name="giveaway_end", description="End an active giveaway immediately")
    @app_commands.describe(message_id="The message ID of the giveaway")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def giveaway_end(self, interaction: discord.Interaction, message_id: str) -> None:
        if not await self.require_mod(interaction):
            return
        giveaway = await self.require_giveaway(interaction, message_id)
        if not giveaway:
            return
        if giveaway["ended"]:
            await interaction.response.send_message(
                "This giveaway already ended.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.end_giveaway(giveaway)
        await interaction.followup.send(
            "Entries closed and sealed. Winners are announced once the committed drand round publishes.",
            ephemeral=True,
        )

    @app_commands.command(name="giveaway_reroll", description="Reroll winner(s) for an ended giveaway")
    @app_commands.describe(message_id="The message ID of the giveaway")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def giveaway_reroll(self, interaction: discord.Interaction, message_id: str) -> None:
        if not await self.require_mod(interaction):
            return
        giveaway = await self.require_giveaway(interaction, message_id)
        if not giveaway:
            return
        if not giveaway["ended"]:
            await interaction.response.send_message(
                "Giveaway not found or still active.", ephemeral=True
            )
            return

        parsed  = giveaway["message_id"]
        pending = await db.fetch_one(
            "SELECT 1 FROM proofs WHERE message_id=? AND randomness IS NULL", (parsed,)
        )
        if pending:
            await interaction.response.send_message(
                "A sealed draw for this giveaway is still awaiting its drand round.",
                ephemeral=True,
            )
            return

        current = await winner_ids(parsed)
        if not current:
            await interaction.response.send_message("No winners to reroll.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        options = [
            discord.SelectOption(
                label=(await resolve_user_name(self.bot, user_id))[:100],
                value=str(user_id),
                description=f"ID: {user_id}",
            )
            for user_id in current[:SELECT_OPTION_LIMIT]
        ]
        note = (
            f"\n-# Showing the first {SELECT_OPTION_LIMIT} of {len(current)} winners."
            if len(current) > SELECT_OPTION_LIMIT else ""
        )
        await interaction.followup.send(
            f"Select winner(s) to reroll:{note}",
            view=RerollSelectView(self.bot, self, giveaway, current, options),
            ephemeral=True,
        )

    @app_commands.command(name="giveaway_info", description="View info for a specific giveaway")
    @app_commands.describe(message_id="The message ID of the giveaway")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def giveaway_info(self, interaction: discord.Interaction, message_id: str) -> None:
        if not await self.require_mod(interaction):
            return
        giveaway = await self.require_giveaway(interaction, message_id, "Not found.")
        if not giveaway:
            return
        await interaction.response.send_message(
            embed=await giveaway_embed(giveaway, giveaway["ended"]), ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GiveawayCog(bot))
