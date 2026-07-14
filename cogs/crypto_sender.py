import os
import re
import asyncio
import datetime
import requests
import discord
from discord.ext import commands
from decimal import Decimal, InvalidOperation
from typing import Callable
from web3 import Web3

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.system_program import transfer, TransferParams
from solders.transaction import Transaction
from solders.message import Message
from solana.rpc.api import Client as SolanaClient
from spl.token.client import Token
from spl.token.constants import TOKEN_PROGRAM_ID
from spl.token.instructions import get_associated_token_address

from utils.config import (
    DATA_DIR,
    TIP_CHANNEL,
    ALLOWED_CRYPTO_USERS,
    E_SOL, E_USDT, E_USDC, E_ETH, E_BNB,
)
from utils.secrets import (
    PRIVATE_KEY_ETH, WALLET_ETH, ETHERSCAN_API_KEY,
    PRIVATE_KEY_SOL, WALLET_SOL,
    EXCHANGE_RATE_API_KEY,
)
from utils.helpers import send_components_v2, run_db_query, v2_payload, v2_text, v2_divider, v2_no_divider


DB_PATH         = os.path.join(DATA_DIR, "crypto.db")
ETH_ADDR_IMG    = os.path.join(DATA_DIR, "ethaddy.png")
SOL_ADDR_IMG    = os.path.join(DATA_DIR, "soladdy.png")

USDT_CONTRACT     = "0xdAC17F958D2ee523a2206206994597C13D831ec7"
USDC_CONTRACT     = "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48"
BSC_USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
BSC_USDC_CONTRACT = "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d"
SOL_USDC_MINT     = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_USDT_MINT     = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

SOL_LAMPORTS    = 1_000_000_000
SOL_GAS_RESERVE = Decimal("0.01")

SOL_RPC_URLS = ["https://api.mainnet-beta.solana.com"]

RPC_URLS = [
    "https://rpc.ankr.com/eth",
    "https://eth.llamarpc.com",
    "https://virginia.rpc.blxrbdn.com",
    "https://core.gashawk.io/rpc",
    "https://ethereum.publicnode.com",
]

BSC_RPC_URLS = [
    "https://bsc-dataseed1.binance.org",
    "https://bsc-dataseed2.binance.org",
    "https://bsc-dataseed3.binance.org",
    "https://bsc-dataseed4.binance.org",
    "https://rpc.ankr.com/bsc",
]

ERC20_ABI = [
    {"name": "transfer", "type": "function", "inputs": [
        {"name": "recipient", "type": "address"},
        {"name": "amount",    "type": "uint256"},
    ], "outputs": [{"type": "bool"}], "stateMutability": "nonpayable"},
    {"name": "decimals", "type": "function", "inputs": [],
     "outputs": [{"type": "uint8"}], "stateMutability": "view"},
    {"name": "balanceOf", "type": "function", "inputs": [
        {"name": "account", "type": "address"},
    ], "outputs": [{"type": "uint256"}], "stateMutability": "view"},
]

TOKEN_DISPLAY: dict[str, tuple[str, str]] = {
    "ETH":      (f"{E_ETH}",         "https://etherscan.io/tx/"),
    "USDT":     (f"{E_USDT}{E_ETH}", "https://etherscan.io/tx/"),
    "USDC":     (f"{E_USDC}{E_ETH}", "https://etherscan.io/tx/"),
    "BNB":      (f"{E_BNB}",         "https://bscscan.com/tx/"),
    "USDT-BSC": (f"{E_USDT}{E_BNB}", "https://bscscan.com/tx/"),
    "USDC-BSC": (f"{E_USDC}{E_BNB}", "https://bscscan.com/tx/"),
    "SOL":      (f"{E_SOL}",         "https://solscan.io/tx/"),
    "USDC-SOL": (f"{E_USDC}{E_SOL}", "https://solscan.io/tx/"),
    "USDT-SOL": (f"{E_USDT}{E_SOL}", "https://solscan.io/tx/"),
}


def connect_web3() -> Web3:
    for url in RPC_URLS:
        try:
            _w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 10}))
            if _w3.is_connected():
                print(f"✅ Connected to ETH RPC: {url}")
                return _w3
        except Exception as e:
            print(f"❌ Failed {url}: {e}")
    raise ConnectionError("All ETH RPC endpoints failed.")


def connect_bsc() -> Web3:
    for url in BSC_RPC_URLS:
        try:
            _w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 10}))
            if _w3.is_connected():
                print(f"✅ Connected to BSC RPC: {url}")
                return _w3
        except Exception as e:
            print(f"❌ Failed {url}: {e}")
    raise ConnectionError("All BSC RPC endpoints failed.")


def _sol_rpc_alive(client: SolanaClient) -> bool:
    try:
        client.get_latest_blockhash()
        return True
    except Exception:
        return False


def _connect_solana() -> SolanaClient:
    for url in SOL_RPC_URLS:
        try:
            client = SolanaClient(url, timeout=10)
            if _sol_rpc_alive(client):
                print(f"✅ Connected to SOL RPC: {url}")
                return client
        except Exception as e:
            print(f"❌ SOL RPC failed ({url}): {e}")
    raise ConnectionError("All Solana RPC endpoints failed.")


w3: Web3 | None                    = None
w3_bsc: Web3 | None                = None
solana_client: SolanaClient | None = None


def init_db() -> None:
    import sqlite3
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS tx_history (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            discord_id   TEXT NOT NULL,
            discord_name TEXT NOT NULL,
            token        TEXT NOT NULL,
            amount_usd   TEXT NOT NULL,
            tx_hash      TEXT NOT NULL,
            sent_at      INTEGER NOT NULL
        )""")
        conn.commit()


async def run_query(query: str, params: tuple = (), fetch: str = "none") -> object:
    return await run_db_query(DB_PATH, query, params, fetch)


def get_cad_to_usd() -> Decimal:
    try:
        r = requests.get(
            f"https://v6.exchangerate-api.com/v6/{EXCHANGE_RATE_API_KEY}/pair/CAD/USD",
            timeout=10,
        )
        r.raise_for_status()
        return Decimal(str(r.json()["conversion_rate"]))
    except Exception as e:
        print(f"CAD/USD rate fetch failed: {e}")
        raise ConnectionError("Failed to fetch CAD/USD exchange rate.")


def get_eth_price() -> Decimal:
    for url in [
        "https://api.coingecko.com/api/v3/simple/price",
        "https://min-api.cryptocompare.com/data/price?fsym=ETH&tsyms=USD",
    ]:
        try:
            r = requests.get(url, params={"ids": "ethereum", "vs_currencies": "usd"} if "coingecko" in url else {}, timeout=10)
            r.raise_for_status()
            data = r.json()
            return Decimal(str(data["ethereum"]["usd"] if "coingecko" in url else data["USD"]))
        except Exception as e:
            print(f"ETH price fetch failed ({url}): {e}")
    raise ConnectionError("All ETH price sources failed.")


def get_bnb_price() -> Decimal:
    for url in [
        "https://api.coingecko.com/api/v3/simple/price",
        "https://min-api.cryptocompare.com/data/price?fsym=BNB&tsyms=USD",
    ]:
        try:
            r = requests.get(url, params={"ids": "binancecoin", "vs_currencies": "usd"} if "coingecko" in url else {}, timeout=10)
            r.raise_for_status()
            data = r.json()
            return Decimal(str(data["binancecoin"]["usd"] if "coingecko" in url else data["USD"]))
        except Exception as e:
            print(f"BNB price fetch failed ({url}): {e}")
    raise ConnectionError("All BNB price sources failed.")


def get_sol_price() -> Decimal:
    for url in [
        "https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd",
        "https://min-api.cryptocompare.com/data/price?fsym=SOL&tsyms=USD",
    ]:
        try:
            r = requests.get(url, timeout=10)
            r.raise_for_status()
            data = r.json()
            return Decimal(str(data["solana"]["usd"] if "solana" in data else data["USD"]))
        except Exception as e:
            print(f"SOL price fetch failed ({url}): {e}")
    raise ConnectionError("All SOL price sources failed.")


def _etherscan_gas(chain_id: int) -> Decimal | None:
    try:
        r = requests.get(
            "https://api.etherscan.io/v2/api",
            params={"chainid": chain_id, "module": "gastracker", "action": "gasoracle", "apikey": ETHERSCAN_API_KEY},
            timeout=10,
        )
        r.raise_for_status()
        return Decimal(str(r.json()["result"]["suggestBaseFee"])) + Decimal("0.009")
    except Exception:
        return None


def get_gas_price() -> int:
    gwei = _etherscan_gas(1)
    return int(get_w3().to_wei(gwei, "gwei")) if gwei else int(get_w3().eth.gas_price * Decimal("1.2"))


def get_bsc_gas_price() -> int:
    gwei = _etherscan_gas(56)
    _w3  = get_w3_bsc()
    return int(_w3.to_wei(gwei, "gwei")) if gwei else int(_w3.eth.gas_price * Decimal("1.1"))


def get_w3() -> Web3:
    global w3
    if w3 is None or not w3.is_connected():
        print("⚠️ ETH RPC disconnected, reconnecting...")
        w3 = connect_web3()
    return w3


def get_w3_bsc() -> Web3:
    global w3_bsc
    if w3_bsc is None or not w3_bsc.is_connected():
        print("⚠️ BSC RPC disconnected, reconnecting...")
        w3_bsc = connect_bsc()
    return w3_bsc


def get_solana_client() -> SolanaClient:
    global solana_client
    if solana_client is not None:
        try:
            if _sol_rpc_alive(solana_client):
                return solana_client
        except Exception:
            pass
    solana_client = _connect_solana()
    return solana_client


def send_eth(to: str, usd: Decimal) -> str:
    _w3        = get_w3()
    amount_eth = (usd / get_eth_price()).quantize(Decimal("0.000000000000000001"))
    nonce      = _w3.eth.get_transaction_count(Web3.to_checksum_address(WALLET_ETH), "pending")
    tx = {
        "nonce": nonce, "to": Web3.to_checksum_address(to),
        "value": int(amount_eth * Decimal(10 ** 18)),
        "gas": 21000, "gasPrice": get_gas_price(), "chainId": 1,
    }
    signed = _w3.eth.account.sign_transaction(tx, PRIVATE_KEY_ETH)
    return _w3.to_hex(_w3.eth.send_raw_transaction(signed.raw_transaction))


def _send_erc20(to: str, usd: Decimal, contract_addr: str, w3_fn: Callable, gas_fn: Callable, chain_id: int) -> str:
    _w3        = w3_fn()
    contract   = _w3.eth.contract(address=Web3.to_checksum_address(contract_addr), abi=ERC20_ABI)
    decimals   = contract.functions.decimals().call()
    raw_amount = int(usd * Decimal(10 ** decimals))
    gas_limit  = contract.functions.transfer(Web3.to_checksum_address(to), raw_amount).estimate_gas({"from": WALLET_ETH})
    tx = contract.functions.transfer(Web3.to_checksum_address(to), raw_amount).build_transaction({
        "from": WALLET_ETH, "nonce": _w3.eth.get_transaction_count(WALLET_ETH, "pending"),
        "gas": gas_limit, "gasPrice": gas_fn(), "chainId": chain_id,
    })
    signed = _w3.eth.account.sign_transaction(tx, PRIVATE_KEY_ETH)
    return _w3.to_hex(_w3.eth.send_raw_transaction(signed.raw_transaction))


def send_erc20(to: str, usd: Decimal, contract_addr: str) -> str:
    return _send_erc20(to, usd, contract_addr, get_w3, get_gas_price, 1)


def send_bnb(to: str, usd: Decimal) -> str:
    _w3        = get_w3_bsc()
    amount_bnb = (usd / get_bnb_price()).quantize(Decimal("0.000000000000000001"))
    nonce      = _w3.eth.get_transaction_count(Web3.to_checksum_address(WALLET_ETH), "pending")
    tx = {
        "nonce": nonce, "to": Web3.to_checksum_address(to),
        "value": int(amount_bnb * Decimal(10 ** 18)),
        "gas": 21000, "gasPrice": get_bsc_gas_price(), "chainId": 56,
    }
    signed = _w3.eth.account.sign_transaction(tx, PRIVATE_KEY_ETH)
    return _w3.to_hex(_w3.eth.send_raw_transaction(signed.raw_transaction))


def send_bsc_token(to: str, usd: Decimal, contract_addr: str) -> str:
    return _send_erc20(to, usd, contract_addr, get_w3_bsc, get_bsc_gas_price, 56)


def send_sol_native(to: str, usd: Decimal) -> str:
    client     = get_solana_client()
    amount_sol = (usd / get_sol_price()).quantize(Decimal("0.000000001"))
    lamports   = int(amount_sol * Decimal(SOL_LAMPORTS))
    if get_sol_balance(WALLET_SOL) < amount_sol + SOL_GAS_RESERVE:
        raise Exception(f"Insufficient SOL balance ({get_sol_balance(WALLET_SOL):.6f} SOL)")
    keypair          = Keypair.from_base58_string(PRIVATE_KEY_SOL)
    from_pubkey      = Pubkey.from_string(WALLET_SOL)
    to_pubkey        = Pubkey.from_string(to)
    recent_blockhash = client.get_latest_blockhash().value.blockhash
    ix  = transfer(TransferParams(from_pubkey=from_pubkey, to_pubkey=to_pubkey, lamports=lamports))
    msg = Message.new_with_blockhash([ix], from_pubkey, recent_blockhash)
    tx  = Transaction([keypair], msg, recent_blockhash)
    sig = client.send_transaction(tx).value
    try:
        client.confirm_transaction(sig)
    except Exception as e:
        print(f"SOL confirmation warning: {e}")
    return str(sig)


def send_sol_spl(to: str, usd: Decimal, mint: str, decimals: int) -> str:
    client      = get_solana_client()
    keypair     = Keypair.from_base58_string(PRIVATE_KEY_SOL)
    from_pubkey = Pubkey.from_string(WALLET_SOL)
    to_pubkey   = Pubkey.from_string(to)
    mint_pubkey = Pubkey.from_string(mint)
    raw_amount  = int(usd * Decimal(10 ** decimals))
    token       = Token(client, mint_pubkey, TOKEN_PROGRAM_ID, keypair)
    from_ata    = get_associated_token_address(from_pubkey, mint_pubkey)
    to_ata      = get_associated_token_address(to_pubkey, mint_pubkey)
    try:
        client.get_account_info(to_ata)
    except Exception:
        token.create_associated_token_account(to_pubkey)
    sig = token.transfer(from_ata, to_ata, keypair, raw_amount).value
    try:
        client.confirm_transaction(sig)
    except Exception as e:
        print(f"SPL confirmation warning: {e}")
    return str(sig)


def _erc20_balance(contract_addr: str, w3_fn: Callable) -> Decimal | None:
    try:
        _w3      = w3_fn()
        contract = _w3.eth.contract(address=Web3.to_checksum_address(contract_addr), abi=ERC20_ABI)
        decimals = contract.functions.decimals().call()
        raw      = contract.functions.balanceOf(Web3.to_checksum_address(WALLET_ETH)).call()
        return Decimal(raw) / Decimal(10 ** decimals)
    except Exception:
        return None


def get_erc20_balance(contract_addr: str) -> Decimal | None:
    return _erc20_balance(contract_addr, get_w3)


def get_bsc_erc20_balance(contract_addr: str) -> Decimal | None:
    return _erc20_balance(contract_addr, get_w3_bsc)


def get_sol_balance(address: str) -> Decimal:
    return Decimal(get_solana_client().get_balance(Pubkey.from_string(address)).value) / Decimal(SOL_LAMPORTS)


def get_sol_spl_balance(wallet: str, mint: str) -> Decimal:
    try:
        client = get_solana_client()
        ata    = get_associated_token_address(Pubkey.from_string(wallet), Pubkey.from_string(mint))
        return Decimal(client.get_token_account_balance(ata).value.ui_amount_string)
    except Exception:
        return Decimal("0")


async def log_transaction(discord_id: int, discord_name: str, token: str, usd: Decimal, tx_hash: str) -> None:
    epoch = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    await run_query(
        "INSERT INTO tx_history (discord_id, discord_name, token, amount_usd, tx_hash, sent_at) VALUES (?,?,?,?,?,?)",
        (str(discord_id), discord_name, token, str(usd), tx_hash, epoch),
    )


async def fetch_tx_history(discord_id: int | None = None, page: int = 0) -> tuple[list, int]:
    offset = page * 10
    if discord_id is not None:
        rows  = await run_query("SELECT id, discord_id, discord_name, token, amount_usd, tx_hash, sent_at FROM tx_history WHERE discord_id=? ORDER BY id DESC LIMIT 10 OFFSET ?", (str(discord_id), offset), "all")
        total = await run_query("SELECT COUNT(*) FROM tx_history WHERE discord_id=?", (str(discord_id),), "one")
    else:
        rows  = await run_query("SELECT id, discord_id, discord_name, token, amount_usd, tx_hash, sent_at FROM tx_history ORDER BY id DESC LIMIT 10 OFFSET ?", (offset,), "all")
        total = await run_query("SELECT COUNT(*) FROM tx_history", fetch="one")
    return rows or [], total[0] if total else 0  # type: ignore[index,union-attr]


def build_tx_lines(rows: list, page: int) -> str:
    lines = []
    for i, row in enumerate(rows):
        _, discord_id, discord_name, token, amount_usd, tx_hash, sent_at = row
        emoji, base_url = TOKEN_DISPLAY.get(token, (token, "https://etherscan.io/tx/"))
        user_part = f"<@{discord_id}>" if discord_id and str(discord_id) != "0" else ""
        lines.append(f"`{page * 10 + i + 1}.` <t:{sent_at}:f> {emoji} — {user_part} — **${amount_usd}** — [Tx Hash](<{base_url}{tx_hash}>)")
    return "\n".join(lines)


def _parse_amount(amount: str) -> tuple[Decimal, str, bool] | None:
    amount = amount.strip()
    if amount.upper().startswith("CA$") or amount.upper().startswith("C$"):
        prefix = "CA$" if amount.upper().startswith("CA$") else "C$"
        raw = re.sub(r"[^0-9.]", "", amount[len(prefix):])
        try:
            cad = Decimal(raw)
            if cad <= 0:
                return None
            return cad, f"CA${cad}", True
        except InvalidOperation:
            return None
    elif amount.startswith("$"):
        raw = re.sub(r"[^0-9.]", "", amount[1:])
        try:
            usd = Decimal(raw)
            if usd <= 0:
                return None
            return usd, f"${usd}", False
        except InvalidOperation:
            return None
    return None


def _eth_addr(address: str) -> bool:
    return bool(re.match(r"^0x[0-9a-fA-F]{40}$", address))


def _sol_addr(address: str) -> bool:
    try:
        Pubkey.from_string(address)
        return True
    except Exception:
        return False


class TxHistoryView(discord.ui.View):
    def __init__(self, ctx: commands.Context, discord_id: int | None, page: int, total: int):
        super().__init__(timeout=60)
        self.ctx        = ctx
        self.discord_id = discord_id
        self.page       = page
        self.total      = total
        self.max_page   = max(0, (total - 1) // 10)
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= self.max_page

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.defer()
            return
        self.page -= 1
        await self._update(interaction)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.defer()
            return
        self.page += 1
        await self._update(interaction)

    async def _update(self, interaction: discord.Interaction) -> None:
        rows, total   = await fetch_tx_history(self.discord_id, self.page)
        self.total    = total
        self.max_page = max(0, (total - 1) // 10)
        self._update_buttons()
        await interaction.response.edit_message(content=self._build_content(rows), view=self)

    def _build_content(self, rows: list) -> str:
        header = "📋 Recent transactions:\n" if not self.discord_id else f"📋 Transactions for <@{self.discord_id}>:\n"
        footer = f"\nPage {self.page + 1} of {self.max_page + 1} • {self.total} total"
        return header + build_tx_lines(rows, self.page) + footer


class CryptoSenderCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        init_db()

    def _can_use(self, ctx: commands.Context) -> bool:
        return ctx.author.id in ALLOWED_CRYPTO_USERS

    async def _deny(self, ctx: commands.Context) -> None:
        await ctx.send("https://tenor.com/view/diddy-memes-69-gif-14341713895443202722")

    async def _tip_forward(self, message: str) -> None:
        channel = self.bot.get_channel(TIP_CHANNEL)
        if channel:
            await channel.send(message)  # type: ignore[union-attr]

    async def _send_flow(
        self,
        ctx: commands.Context,
        address: str,
        amount: str,
        token: str,
        send_fn: Callable,
        explorer_base: str,
        pending_text: str,
        success_text: str,
        member: discord.Member | None = None,
    ) -> None:
        parsed = _parse_amount(amount)
        if parsed is None:
            await ctx.send("❌ Amount must start with `CA$` (Canadian dollars) or `$` (USD). Example: `CA$10` or `$10`")
            return
        raw_amount, display_amount, is_cad = parsed
        log_id   = member.id if member else 0
        log_name = str(member) if member else address
        display  = member.mention if member else f"`{address}`"
        pending_msg = await ctx.send(f"⏳ Sending `{display_amount}` {pending_text} to {display}...")
        try:
            if is_cad:
                usd = (raw_amount * await asyncio.to_thread(get_cad_to_usd)).quantize(Decimal("0.01"))
            else:
                usd = raw_amount
            tx_hash = await asyncio.to_thread(send_fn, address, usd)
        except Exception as e:
            await pending_msg.delete()
            await ctx.send(f"❌ Transaction failed: {e}")
            return
        await log_transaction(log_id, log_name, token, usd, tx_hash)
        msg = f"✅ `{display_amount}` {success_text} sent to {display} <{explorer_base}{tx_hash}>"
        await pending_msg.delete()
        await ctx.send(msg)
        await self._tip_forward(msg)

    @commands.command(name="botaddress")
    async def botaddress(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        await ctx.send(f"🤖 **Bot ETH / BNB Address**\n{WALLET_ETH}", file=discord.File(ETH_ADDR_IMG, filename="ethaddy.png"))

    @commands.command(name="soladdress")
    async def soladdress(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        await ctx.send(f"🤖 **Bot SOL Address**\n{WALLET_SOL}", file=discord.File(SOL_ADDR_IMG, filename="soladdy.png"))

    @commands.command(name="cryptohelp")
    async def cryptohelp(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        payload = v2_payload(
            v2_text("# 💰 Crypto Bot — Commands"),
            v2_divider(),
            v2_text("## 📊 Balances\n`!bal` — Full wallet balance (ETH + BSC chains)\n`!ethbal` — ETH chain: ETH, USDT, USDC\n`!bnbbal` — BSC chain: BNB, USDT, USDC\n`!solbal` — SOL chain: SOL, USDC, USDT"),
            v2_no_divider(),
            v2_text("## 💱 Currency\nDefault currency is **CA$** (Canadian dollars). Use `$` prefix for USD.\nExamples: `CA$10` = 10 CAD — `$10` = 10 USD"),
            v2_no_divider(),
            v2_text(f"## {E_ETH} Send — Ethereum\n`!sendeth @user/0x… CA$amount` — Send ETH to a member or address\n`!sendusdt 0x… CA$amount [@user]` — Send USDT to a wallet address\n`!sendusdc 0x… CA$amount [@user]` — Send USDC to a wallet address"),
            v2_no_divider(),
            v2_text(f"## {E_BNB} Send — BNB Smart Chain\n`!sendbnb 0x… CA$amount [@user]` — Send BNB to a wallet address\n`!bnbusdt 0x… CA$amount [@user]` — Send USDT (BSC) to a wallet address\n`!bnbusdc 0x… CA$amount [@user]` — Send USDC (BSC) to a wallet address"),
            v2_no_divider(),
            v2_text(f"## {E_SOL} Send — Solana\n`!sendsol address CA$amount [@user]` — Send SOL to a wallet address\n`!solusdc address CA$amount [@user]` — Send USDC (SOL) to a wallet address\n`!solusdt address CA$amount [@user]` — Send USDT (SOL) to a wallet address"),
            v2_no_divider(),
            v2_text("## 📋 History\n`!txhistory` — View all recent transactions (paginated)\n`!txhistory @user` — View transactions for a specific member"),
            v2_no_divider(),
            v2_text("## ℹ️ Info\n`!botaddress` — Show bot ETH / BNB wallet address\n`!soladdress` — Show bot SOL wallet address\n`!cryptohelp` — Show this help message"),
        )
        await send_components_v2(self.bot.http.token, ctx.channel.id, payload)

    @commands.command(name="ethbal")
    async def ethbal(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        try:
            _w3 = get_w3()
        except ConnectionError:
            await ctx.send("❌ ETH RPC not connected.")
            return
        try:
            rate     = get_cad_to_usd()
            eth_usd  = Decimal(_w3.from_wei(_w3.eth.get_balance(Web3.to_checksum_address(WALLET_ETH)), "ether")) * get_eth_price()
            usdt_bal = get_erc20_balance(USDT_CONTRACT)
            usdc_bal = get_erc20_balance(USDC_CONTRACT)
            lines    = ["💰 ETH Wallet Balance\n", f"CA${(eth_usd / rate):,.2f} {E_ETH}"]
            if usdt_bal and usdt_bal > 0: lines.append(f"CA${(usdt_bal / rate):,.2f} {E_USDT}")
            if usdc_bal and usdc_bal > 0: lines.append(f"CA${(usdc_bal / rate):,.2f} {E_USDC}")
            await ctx.send("\n".join(lines))
        except Exception as e:
            await ctx.send(f"❌ Failed to fetch balance: {e}")

    @commands.command(name="bnbbal")
    async def bnbbal(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        try:
            _w3 = get_w3_bsc()
        except ConnectionError:
            await ctx.send("❌ BSC RPC not connected.")
            return
        try:
            rate     = get_cad_to_usd()
            bnb_usd  = Decimal(_w3.from_wei(_w3.eth.get_balance(Web3.to_checksum_address(WALLET_ETH)), "ether")) * get_bnb_price()
            usdt_bal = get_bsc_erc20_balance(BSC_USDT_CONTRACT)
            usdc_bal = get_bsc_erc20_balance(BSC_USDC_CONTRACT)
            lines    = ["💰 BNB Wallet Balance\n", f"CA${(bnb_usd / rate):,.2f} {E_BNB}"]
            if usdt_bal and usdt_bal > 0: lines.append(f"CA${(usdt_bal / rate):,.2f} {E_USDT}")
            if usdc_bal and usdc_bal > 0: lines.append(f"CA${(usdc_bal / rate):,.2f} {E_USDC}")
            await ctx.send("\n".join(lines))
        except Exception as e:
            await ctx.send(f"❌ Failed to fetch BSC balance: {e}")

    @commands.command(name="solbal")
    async def solbal(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        try:
            rate     = get_cad_to_usd()
            sol_usd  = get_sol_balance(WALLET_SOL) * get_sol_price()
            usdc_bal = get_sol_spl_balance(WALLET_SOL, SOL_USDC_MINT)
            usdt_bal = get_sol_spl_balance(WALLET_SOL, SOL_USDT_MINT)
            lines    = ["💰 SOL Wallet Balance\n", f"CA${(sol_usd / rate):,.2f} {E_SOL}"]
            if usdc_bal > 0: lines.append(f"CA${(usdc_bal / rate):,.2f} {E_USDC}")
            if usdt_bal > 0: lines.append(f"CA${(usdt_bal / rate):,.2f} {E_USDT}")
            await ctx.send("\n".join(lines))
        except Exception as e:
            await ctx.send(f"❌ Failed to fetch SOL balance: {e}")

    @commands.command(name="bal")
    async def bal(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        eth_lines: list[str] = []
        bsc_lines: list[str] = []
        sol_lines: list[str] = []
        rate = get_cad_to_usd()
        try:
            _w3      = get_w3()
            eth_usd  = Decimal(_w3.from_wei(_w3.eth.get_balance(Web3.to_checksum_address(WALLET_ETH)), "ether")) * get_eth_price()
            usdt_bal = get_erc20_balance(USDT_CONTRACT)
            usdc_bal = get_erc20_balance(USDC_CONTRACT)
            eth_lines.append(f"CA${(eth_usd / rate):,.2f} {E_ETH}")
            if usdt_bal and usdt_bal > 0: eth_lines.append(f"CA${(usdt_bal / rate):,.2f} {E_USDT}")
            if usdc_bal and usdc_bal > 0: eth_lines.append(f"CA${(usdc_bal / rate):,.2f} {E_USDC}")
        except Exception as e:
            eth_lines.append(f"❌ ETH fetch failed: {e}")
        try:
            _w3b     = get_w3_bsc()
            bnb_usd  = Decimal(_w3b.from_wei(_w3b.eth.get_balance(Web3.to_checksum_address(WALLET_ETH)), "ether")) * get_bnb_price()
            busdt    = get_bsc_erc20_balance(BSC_USDT_CONTRACT)
            busdc    = get_bsc_erc20_balance(BSC_USDC_CONTRACT)
            bsc_lines.append(f"CA${(bnb_usd / rate):,.2f} {E_BNB}")
            if busdt and busdt > 0: bsc_lines.append(f"CA${(busdt / rate):,.2f} {E_USDT}")
            if busdc and busdc > 0: bsc_lines.append(f"CA${(busdc / rate):,.2f} {E_USDC}")
        except Exception as e:
            bsc_lines.append(f"❌ BSC fetch failed: {e}")
        try:
            sol_usd = get_sol_balance(WALLET_SOL) * get_sol_price()
            susdc   = get_sol_spl_balance(WALLET_SOL, SOL_USDC_MINT)
            susdt   = get_sol_spl_balance(WALLET_SOL, SOL_USDT_MINT)
            sol_lines.append(f"CA${(sol_usd / rate):,.2f} {E_SOL}")
            if susdc > 0: sol_lines.append(f"CA${(susdc / rate):,.2f} {E_USDC}")
            if susdt > 0: sol_lines.append(f"CA${(susdt / rate):,.2f} {E_USDT}")
        except Exception as e:
            sol_lines.append(f"❌ SOL fetch failed: {e}")
        await ctx.send(
            f"💰 Wallet Balance\n\n"
            f"**ETH Chain**\n{chr(10).join(eth_lines)}\n\n"
            f"**BNB Chain**\n{chr(10).join(bsc_lines)}\n\n"
            f"**SOL Chain**\n{chr(10).join(sol_lines)}"
        )

    @commands.command(name="txhistory")
    async def txhistory(self, ctx: commands.Context, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        discord_id  = member.id if member else None
        rows, total = await fetch_tx_history(discord_id, 0)
        if not total:
            await ctx.send(f"📭 No transaction history found for {member.mention if member else 'anyone'}.")
            return
        view = TxHistoryView(ctx, discord_id, 0, total)
        await ctx.send(view._build_content(rows), view=view)

    @commands.command(name="sendeth")
    async def sendeth(self, ctx: commands.Context, address: str, amount: str) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _eth_addr(address):
            await ctx.send("❌ Invalid ETH address. Must start with `0x` and be 42 characters.")
            return
        await self._send_flow(ctx, address, amount, "ETH", send_eth, "https://etherscan.io/tx/", "ETH", "ETH")

    @commands.command(name="sendusdt")
    async def sendusdt(self, ctx: commands.Context, address: str, amount: str) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _eth_addr(address):
            await ctx.send("❌ Invalid ETH address. Must start with `0x` and be 42 characters.")
            return
        await self._send_flow(ctx, address, amount, "USDT", lambda a, u: send_erc20(a, u, USDT_CONTRACT), "https://etherscan.io/tx/", "USDT", "USDT")

    @commands.command(name="sendusdc")
    async def sendusdc(self, ctx: commands.Context, address: str, amount: str) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _eth_addr(address):
            await ctx.send("❌ Invalid ETH address. Must start with `0x` and be 42 characters.")
            return
        await self._send_flow(ctx, address, amount, "USDC", lambda a, u: send_erc20(a, u, USDC_CONTRACT), "https://etherscan.io/tx/", "USDC", "USDC")

    @commands.command(name="sendbnb")
    async def sendbnb(self, ctx: commands.Context, address: str, amount: str, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _eth_addr(address):
            await ctx.send("❌ Invalid BSC address. Must start with `0x` and be 42 characters.")
            return
        await self._send_flow(ctx, address, amount, "BNB", send_bnb, "https://bscscan.com/tx/", "BNB", "BNB", member)

    @commands.command(name="bnbusdt")
    async def bnbusdt(self, ctx: commands.Context, address: str, amount: str, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _eth_addr(address):
            await ctx.send("❌ Invalid BSC address. Must start with `0x` and be 42 characters.")
            return
        await self._send_flow(ctx, address, amount, "USDT-BSC", lambda a, u: send_bsc_token(a, u, BSC_USDT_CONTRACT), "https://bscscan.com/tx/", "USDT (BSC)", "USDT (BSC)", member)

    @commands.command(name="bnbusdc")
    async def bnbusdc(self, ctx: commands.Context, address: str, amount: str, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _eth_addr(address):
            await ctx.send("❌ Invalid BSC address. Must start with `0x` and be 42 characters.")
            return
        await self._send_flow(ctx, address, amount, "USDC-BSC", lambda a, u: send_bsc_token(a, u, BSC_USDC_CONTRACT), "https://bscscan.com/tx/", "USDC (BSC)", "USDC (BSC)", member)

    @commands.command(name="sendsol")
    async def sendsol(self, ctx: commands.Context, address: str, amount: str, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _sol_addr(address):
            await ctx.send("❌ Invalid Solana address.")
            return
        await self._send_flow(ctx, address, amount, "SOL", send_sol_native, "https://solscan.io/tx/", "SOL", "SOL", member)

    @commands.command(name="solusdc")
    async def solusdc(self, ctx: commands.Context, address: str, amount: str, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _sol_addr(address):
            await ctx.send("❌ Invalid Solana address.")
            return
        await self._send_flow(ctx, address, amount, "USDC-SOL", lambda a, u: send_sol_spl(a, u, SOL_USDC_MINT, 6), "https://solscan.io/tx/", "USDC (SOL)", "USDC (SOL)", member)

    @commands.command(name="solusdt")
    async def solusdt(self, ctx: commands.Context, address: str, amount: str, member: discord.Member | None = None) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not _sol_addr(address):
            await ctx.send("❌ Invalid Solana address.")
            return
        await self._send_flow(ctx, address, amount, "USDT-SOL", lambda a, u: send_sol_spl(a, u, SOL_USDT_MINT, 6), "https://solscan.io/tx/", "USDT (SOL)", "USDT (SOL)", member)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CryptoSenderCog(bot))
