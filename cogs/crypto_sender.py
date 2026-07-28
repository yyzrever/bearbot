import asyncio
import datetime
import os
import re
import threading
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any

import discord
import requests
from discord.ext import commands
from solana.rpc.api import Client as SolanaClient
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction
from spl.token.client import Token
from spl.token.constants import TOKEN_PROGRAM_ID
from spl.token.instructions import get_associated_token_address
from web3 import Web3

from utils.components import send_components_v2, v2_divider, v2_no_divider, v2_payload, v2_text
from utils.config import (
    ALLOWED_CRYPTO_USERS,
    DATA_DIR,
    E_BNB,
    E_ETH,
    E_SOL,
    E_USDC,
    E_USDT,
    TIP_CHANNEL,
)
from utils.helpers import Database, log, quiet, run_db_query
from utils.secrets import (
    ETHERSCAN_API_KEY,
    EXCHANGE_RATE_API_KEY,
    PRIVATE_KEY_ETH,
    PRIVATE_KEY_SOL,
    WALLET_ETH,
    WALLET_SOL,
)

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

HTTP_TIMEOUT = 10
RPC_TIMEOUT  = 10

WEI_PRECISION = Decimal("0.000000000000000001")
SOL_PRECISION = Decimal("0.000000001")

COINGECKO_URL     = "https://api.coingecko.com/api/v3/simple/price"
CRYPTOCOMPARE_URL = "https://min-api.cryptocompare.com/data/price"
EXCHANGE_RATE_URL = "https://v6.exchangerate-api.com/v6"
ETHERSCAN_URL     = "https://api.etherscan.io/v2/api"

COINGECKO_IDS = {"ETH": "ethereum", "BNB": "binancecoin", "SOL": "solana"}

ETH_CHAIN_ID = 1
BSC_CHAIN_ID = 56
ETH_GAS_LIMIT = 21000
ETH_GAS_MULTIPLIER = Decimal("1.2")
BSC_GAS_MULTIPLIER = Decimal("1.1")
GAS_BASE_PADDING   = Decimal("0.009")
WEI_DECIMALS       = 18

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

SPL_DECIMALS = 6

AMOUNT_PATTERN  = re.compile(r"\d+(?:\.\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?")
MAX_SEND_AMOUNT = Decimal("1000000")

ETH_ADDRESS_ERROR = "❌ Invalid ETH address. Must start with `0x` and be 42 characters."
BSC_ADDRESS_ERROR = "❌ Invalid BSC address. Must start with `0x` and be 42 characters."
SOL_ADDRESS_ERROR = "❌ Invalid Solana address."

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


def connect_evm(urls: list[str], label: str) -> Web3:
    for url in urls:
        try:
            client = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": RPC_TIMEOUT}))
            if client.is_connected():
                log.info(f"✅ Connected to {label} RPC: {url}")
                return client
        except Exception as error:
            log.error(f"❌ Failed {url}: {error}")
    raise ConnectionError(f"All {label} RPC endpoints failed.")


def connect_web3() -> Web3:
    return connect_evm(RPC_URLS, "ETH")


def connect_bsc() -> Web3:
    return connect_evm(BSC_RPC_URLS, "BSC")


def _sol_rpc_alive(client: SolanaClient) -> bool:
    try:
        client.get_latest_blockhash()
        return True
    except Exception:
        return False


def _connect_solana() -> SolanaClient:
    for url in SOL_RPC_URLS:
        try:
            client = SolanaClient(url, timeout=RPC_TIMEOUT)
            if _sol_rpc_alive(client):
                log.info(f"✅ Connected to SOL RPC: {url}")
                return client
        except Exception as error:
            log.error(f"❌ SOL RPC failed ({url}): {error}")
    raise ConnectionError("All Solana RPC endpoints failed.")


w3: Web3 | None                    = None
w3_bsc: Web3 | None                = None
solana_client: SolanaClient | None = None

_eth_lock = threading.Lock()
_bsc_lock = threading.Lock()
_sol_lock = threading.Lock()
_send_lock = threading.Lock()


db = Database(DB_PATH)

TX_HISTORY_SCHEMA = """
    CREATE TABLE IF NOT EXISTS tx_history (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        discord_id   TEXT NOT NULL,
        discord_name TEXT NOT NULL,
        token        TEXT NOT NULL,
        amount_usd   TEXT NOT NULL,
        tx_hash      TEXT NOT NULL,
        sent_at      INTEGER NOT NULL
    )
"""


def init_db() -> None:
    db.setup(TX_HISTORY_SCHEMA)


async def run_query(query: str, params: tuple = (), fetch: str = "none") -> object:
    return await run_db_query(DB_PATH, query, params, fetch)


def positive_rate(value: Any, label: str) -> Decimal:
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ConnectionError(f"{label} returned an unusable value: {value!r}") from error
    if not rate.is_finite() or rate <= 0:
        raise ConnectionError(f"{label} returned a non-positive value: {rate}")
    return rate


def get_cad_to_usd() -> Decimal:
    try:
        r = requests.get(
            f"{EXCHANGE_RATE_URL}/{EXCHANGE_RATE_API_KEY}/pair/CAD/USD",
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        payload = r.json()["conversion_rate"]
    except Exception as error:
        log.error(f"CAD/USD rate fetch failed: {error}")
        raise ConnectionError("Failed to fetch CAD/USD exchange rate.") from error
    return positive_rate(payload, "CAD/USD exchange rate")


def fetch_price(symbol: str) -> Decimal:
    coin_id = COINGECKO_IDS[symbol]
    sources = (
        (COINGECKO_URL, {"ids": coin_id, "vs_currencies": "usd"}),
        (f"{CRYPTOCOMPARE_URL}?fsym={symbol}&tsyms=USD", {}),
    )
    for url, params in sources:
        try:
            response = requests.get(url, params=params, timeout=HTTP_TIMEOUT)
            response.raise_for_status()
            data = response.json()
            value = data[coin_id]["usd"] if coin_id in data else data["USD"]
            return positive_rate(value, f"{symbol} price")
        except Exception as error:
            log.error(f"{symbol} price fetch failed ({url}): {error}")
    raise ConnectionError(f"All {symbol} price sources failed.")


def get_eth_price() -> Decimal:
    return fetch_price("ETH")


def get_bnb_price() -> Decimal:
    return fetch_price("BNB")


def get_sol_price() -> Decimal:
    return fetch_price("SOL")


def _etherscan_gas(chain_id: int) -> Decimal | None:
    try:
        r = requests.get(
            ETHERSCAN_URL,
            params={
                "chainid": chain_id, "module": "gastracker",
                "action": "gasoracle", "apikey": ETHERSCAN_API_KEY,
            },
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        return Decimal(str(r.json()["result"]["suggestBaseFee"])) + GAS_BASE_PADDING
    except Exception:
        return None


def get_gas_price() -> int:
    gwei = _etherscan_gas(ETH_CHAIN_ID)
    client = get_w3()
    return int(client.to_wei(gwei, "gwei")) if gwei else int(client.eth.gas_price * ETH_GAS_MULTIPLIER)


def get_bsc_gas_price() -> int:
    gwei = _etherscan_gas(BSC_CHAIN_ID)
    client = get_w3_bsc()
    return int(client.to_wei(gwei, "gwei")) if gwei else int(client.eth.gas_price * BSC_GAS_MULTIPLIER)


def get_w3() -> Web3:
    global w3
    with _eth_lock:
        if w3 is None or not w3.is_connected():
            log.warning("⚠️ ETH RPC disconnected, reconnecting...")
            w3 = connect_web3()
        return w3


def get_w3_bsc() -> Web3:
    global w3_bsc
    with _bsc_lock:
        if w3_bsc is None or not w3_bsc.is_connected():
            log.warning("⚠️ BSC RPC disconnected, reconnecting...")
            w3_bsc = connect_bsc()
        return w3_bsc


def get_solana_client() -> SolanaClient:
    global solana_client
    with _sol_lock:
        if solana_client is not None:
            with quiet("solana health check"):
                if _sol_rpc_alive(solana_client):
                    return solana_client
        solana_client = _connect_solana()
        return solana_client


def send_native_evm(
    to: str, usd: Decimal, w3_fn: Callable, price_fn: Callable, gas_fn: Callable, chain_id: int
) -> str:
    client = w3_fn()
    amount = (usd / price_fn()).quantize(WEI_PRECISION)
    with _send_lock:
        tx = {
            "nonce": client.eth.get_transaction_count(Web3.to_checksum_address(WALLET_ETH), "pending"),
            "to": Web3.to_checksum_address(to),
            "value": int(amount * Decimal(10 ** WEI_DECIMALS)),
            "gas": ETH_GAS_LIMIT, "gasPrice": gas_fn(), "chainId": chain_id,
        }
        signed = client.eth.account.sign_transaction(tx, PRIVATE_KEY_ETH)
        return client.to_hex(client.eth.send_raw_transaction(signed.raw_transaction))


def send_eth(to: str, usd: Decimal) -> str:
    return send_native_evm(to, usd, get_w3, get_eth_price, get_gas_price, ETH_CHAIN_ID)


def _send_erc20(to: str, usd: Decimal, contract_addr: str, w3_fn: Callable, gas_fn: Callable, chain_id: int) -> str:
    _w3        = w3_fn()
    contract   = _w3.eth.contract(address=Web3.to_checksum_address(contract_addr), abi=ERC20_ABI)
    decimals   = contract.functions.decimals().call()
    raw_amount = int(usd * Decimal(10 ** decimals))
    gas_limit  = contract.functions.transfer(Web3.to_checksum_address(to), raw_amount).estimate_gas({"from": WALLET_ETH})
    with _send_lock:
        tx = contract.functions.transfer(Web3.to_checksum_address(to), raw_amount).build_transaction({
            "from": WALLET_ETH, "nonce": _w3.eth.get_transaction_count(WALLET_ETH, "pending"),
            "gas": gas_limit, "gasPrice": gas_fn(), "chainId": chain_id,
        })
        signed = _w3.eth.account.sign_transaction(tx, PRIVATE_KEY_ETH)
        return _w3.to_hex(_w3.eth.send_raw_transaction(signed.raw_transaction))


def send_erc20(to: str, usd: Decimal, contract_addr: str) -> str:
    return _send_erc20(to, usd, contract_addr, get_w3, get_gas_price, ETH_CHAIN_ID)


def send_bnb(to: str, usd: Decimal) -> str:
    return send_native_evm(to, usd, get_w3_bsc, get_bnb_price, get_bsc_gas_price, BSC_CHAIN_ID)


def send_bsc_token(to: str, usd: Decimal, contract_addr: str) -> str:
    return _send_erc20(to, usd, contract_addr, get_w3_bsc, get_bsc_gas_price, BSC_CHAIN_ID)


def send_sol_native(to: str, usd: Decimal) -> str:
    client     = get_solana_client()
    amount_sol = (usd / get_sol_price()).quantize(SOL_PRECISION)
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
    except Exception as error:
        log.warning(f"SOL confirmation warning: {error}")
    return str(sig)


def _sol_account_exists(client: SolanaClient, address: Pubkey) -> bool:
    try:
        return client.get_account_info(address).value is not None
    except Exception:
        return False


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
    if not _sol_account_exists(client, to_ata):
        token.create_associated_token_account(to_pubkey)
    sig = token.transfer(from_ata, to_ata, keypair, raw_amount).value
    try:
        client.confirm_transaction(sig)
    except Exception as error:
        log.warning(f"SPL confirmation warning: {error}")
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


def _clean_amount(raw: str) -> Decimal | None:
    candidate = raw.replace("_", "").replace(" ", "")
    if not AMOUNT_PATTERN.fullmatch(candidate):
        return None
    try:
        value = Decimal(candidate.replace(",", ""))
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0 or value > MAX_SEND_AMOUNT:
        return None
    return value


def _parse_amount(amount: str) -> tuple[Decimal, str, bool] | None:
    amount = amount.strip()
    upper  = amount.upper()
    for prefix, is_cad in (("CA$", True), ("C$", True), ("$", False)):
        if upper.startswith(prefix):
            value = _clean_amount(amount[len(prefix):])
            if value is None:
                return None
            return value, (f"CA${value}" if is_cad else f"${value}"), is_cad
    return None


def _eth_addr(address: str) -> bool:
    return bool(re.match(r"^0x[0-9a-fA-F]{40}$", address))


def native_usd(client: Web3, price_fn: Callable) -> Decimal:
    balance = client.eth.get_balance(Web3.to_checksum_address(WALLET_ETH))
    return Decimal(client.from_wei(balance, "ether")) * price_fn()


def explorer_for(token: str) -> str:
    return TOKEN_DISPLAY.get(token, (token, "https://etherscan.io/tx/"))[1]


def money_line(amount: Decimal, rate: Decimal, emoji: str) -> str:
    return f"CA${(amount / rate):,.2f} {emoji}"


def optional_lines(rate: Decimal, entries: list[tuple[Decimal | None, str]]) -> list[str]:
    return [money_line(a, rate, e) for a, e in entries if a and a > 0]


def _sol_addr(address: str) -> bool:
    try:
        Pubkey.from_string(address)
        return True
    except Exception:
        return False


def _eth_balance_report() -> list[str]:
    rate    = get_cad_to_usd()
    eth_usd = native_usd(get_w3(), get_eth_price)
    return [money_line(eth_usd, rate, E_ETH)] + optional_lines(rate, [
        (get_erc20_balance(USDT_CONTRACT), E_USDT),
        (get_erc20_balance(USDC_CONTRACT), E_USDC),
    ])


def _bsc_balance_report() -> list[str]:
    rate    = get_cad_to_usd()
    bnb_usd = native_usd(get_w3_bsc(), get_bnb_price)
    return [money_line(bnb_usd, rate, E_BNB)] + optional_lines(rate, [
        (get_bsc_erc20_balance(BSC_USDT_CONTRACT), E_USDT),
        (get_bsc_erc20_balance(BSC_USDC_CONTRACT), E_USDC),
    ])


def _sol_balance_report() -> list[str]:
    rate    = get_cad_to_usd()
    sol_usd = get_sol_balance(WALLET_SOL) * get_sol_price()
    return [money_line(sol_usd, rate, E_SOL)] + optional_lines(rate, [
        (get_sol_spl_balance(WALLET_SOL, SOL_USDC_MINT), E_USDC),
        (get_sol_spl_balance(WALLET_SOL, SOL_USDT_MINT), E_USDT),
    ])


def _full_balance_report() -> str:
    sections = []
    for title, builder in (
        ("ETH Chain", _eth_balance_report),
        ("BNB Chain", _bsc_balance_report),
        ("SOL Chain", _sol_balance_report),
    ):
        try:
            lines = builder()
        except Exception as error:
            lines = [f"❌ {title} fetch failed: {error}"]
        sections.append(f"**{title}**\n" + "\n".join(lines))
    return "💰 Wallet Balance\n\n" + "\n\n".join(sections)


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
        await interaction.response.edit_message(content=self.build_content(rows), view=self)

    def build_content(self, rows: list) -> str:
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

    async def _guarded_send(
        self,
        ctx: commands.Context,
        address: str,
        amount: str,
        token: str,
        send_fn: Callable,
        label: str,
        member: discord.Member | None = None,
        validator: Callable = _eth_addr,
        address_error: str = ETH_ADDRESS_ERROR,
    ) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        if not validator(address):
            await ctx.send(address_error)
            return
        await self._send_flow(ctx, address, amount, token, send_fn, label, member)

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
        label: str,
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
        pending_msg = await ctx.send(f"⏳ Sending `{display_amount}` {label} to {display}...")
        try:
            if is_cad:
                usd = (raw_amount * await asyncio.to_thread(get_cad_to_usd)).quantize(Decimal("0.01"))
            else:
                usd = raw_amount
            tx_hash = await asyncio.to_thread(send_fn, address, usd)
        except Exception as error:
            await pending_msg.delete()
            await ctx.send(f"❌ Transaction failed: {error}")
            return
        await log_transaction(log_id, log_name, token, usd, tx_hash)
        msg = f"✅ `{display_amount}` {label} sent to {display} <{explorer_for(token)}{tx_hash}>"
        await pending_msg.delete()
        await ctx.send(msg)
        await self._tip_forward(msg)

    async def _address_command(self, ctx: commands.Context, heading: str, wallet: str, image: str) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        content = f"🤖 **{heading}**\n{wallet}"
        if os.path.isfile(image):
            await ctx.send(content, file=discord.File(image, filename=os.path.basename(image)))
            return
        log.warning(f"Address image missing: {image}")
        await ctx.send(content)

    @commands.command(name="botaddress")
    async def botaddress(self, ctx: commands.Context) -> None:
        await self._address_command(ctx, "Bot ETH / BNB Address", WALLET_ETH, ETH_ADDR_IMG)

    @commands.command(name="soladdress")
    async def soladdress(self, ctx: commands.Context) -> None:
        await self._address_command(ctx, "Bot SOL Address", WALLET_SOL, SOL_ADDR_IMG)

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

    async def _balance_command(self, ctx: commands.Context, heading: str, builder: Callable) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        async with ctx.typing():
            try:
                lines = await asyncio.to_thread(builder)
            except Exception as error:
                await ctx.send(f"❌ Failed to fetch balance: {error}")
                return
        await ctx.send("\n".join([heading, ""] + lines))

    @commands.command(name="ethbal")
    async def ethbal(self, ctx: commands.Context) -> None:
        await self._balance_command(ctx, "💰 ETH Wallet Balance", _eth_balance_report)

    @commands.command(name="bnbbal")
    async def bnbbal(self, ctx: commands.Context) -> None:
        await self._balance_command(ctx, "💰 BNB Wallet Balance", _bsc_balance_report)

    @commands.command(name="solbal")
    async def solbal(self, ctx: commands.Context) -> None:
        await self._balance_command(ctx, "💰 SOL Wallet Balance", _sol_balance_report)

    @commands.command(name="bal")
    async def bal(self, ctx: commands.Context) -> None:
        if not self._can_use(ctx):
            await self._deny(ctx)
            return
        async with ctx.typing():
            try:
                report = await asyncio.to_thread(_full_balance_report)
            except Exception as error:
                await ctx.send(f"❌ Failed to fetch balances: {error}")
                return
        await ctx.send(report)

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
        await ctx.send(view.build_content(rows), view=view)

    @commands.command(name="sendeth")
    async def sendeth(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(ctx, address, amount, "ETH", send_eth, "ETH", member)

    @commands.command(name="sendusdt")
    async def sendusdt(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "USDT",
            lambda a, u: send_erc20(a, u, USDT_CONTRACT), "USDT", member,
        )

    @commands.command(name="sendusdc")
    async def sendusdc(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "USDC",
            lambda a, u: send_erc20(a, u, USDC_CONTRACT), "USDC", member,
        )

    @commands.command(name="sendbnb")
    async def sendbnb(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "BNB", send_bnb, "BNB", member,
            address_error=BSC_ADDRESS_ERROR,
        )

    @commands.command(name="bnbusdt")
    async def bnbusdt(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "USDT-BSC",
            lambda a, u: send_bsc_token(a, u, BSC_USDT_CONTRACT), "USDT (BSC)", member,
            address_error=BSC_ADDRESS_ERROR,
        )

    @commands.command(name="bnbusdc")
    async def bnbusdc(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "USDC-BSC",
            lambda a, u: send_bsc_token(a, u, BSC_USDC_CONTRACT), "USDC (BSC)", member,
            address_error=BSC_ADDRESS_ERROR,
        )

    @commands.command(name="sendsol")
    async def sendsol(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "SOL", send_sol_native, "SOL", member,
            validator=_sol_addr, address_error=SOL_ADDRESS_ERROR,
        )

    @commands.command(name="solusdc")
    async def solusdc(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "USDC-SOL",
            lambda a, u: send_sol_spl(a, u, SOL_USDC_MINT, SPL_DECIMALS), "USDC (SOL)", member,
            validator=_sol_addr, address_error=SOL_ADDRESS_ERROR,
        )

    @commands.command(name="solusdt")
    async def solusdt(
        self, ctx: commands.Context, address: str, amount: str,
        member: discord.Member | None = None,
    ) -> None:
        await self._guarded_send(
            ctx, address, amount, "USDT-SOL",
            lambda a, u: send_sol_spl(a, u, SOL_USDT_MINT, SPL_DECIMALS), "USDT (SOL)", member,
            validator=_sol_addr, address_error=SOL_ADDRESS_ERROR,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CryptoSenderCog(bot))
