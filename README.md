# BadLuckBear Discord Bot

A Discord bot for BadLuckBear's community. Manages Kick live stream notifications, crypto tipping across three chains, giveaways, support tickets with HTML transcripts, message logging, member onboarding, and Discord server moderation.

[![Version](https://img.shields.io/badge/version-v1.0.0-green)](https://github.com/yyzrever/releases/tag/v1.0.6)
[![Python](https://img.shields.io/badge/python-3.11-blue)](https://python.org)
[![Fly.io](https://img.shields.io/badge/hosted-Fly.io-7c57c1)](https://fly.io)

---

## Features

| Feature | Description |
|---|---|
| **Kick Live Notifications** | Notifies the server and pings the verified role when BadLuckBear goes live on Kick, and posts a live GIF to general chat |
| **Crypto Sender** | Sends ETH, BNB, SOL, USDT, and USDC to wallet addresses or members across the ETH, BNB Smart Chain, and Solana chains — supports CA$ and USD |
| **Giveaways** | Provably fair giveaways using drand randomness, with role requirements, rerolls, and a public verification page |
| **Tickets** | Support ticket system with HTML transcripts, close logs, and add/remove user controls |
| **Message Logging** | Logs edited and deleted messages, with per-channel ignore toggles |
| **Welcomer** | Sends welcome and departure messages, assigns the unverified role on join (auto-removed once verified), and keeps the member count VC updated |
| **Purge** | Bulk delete messages in a channel, from a specific user, or in the bot's DMs |

---

## Stack

| Library | Purpose |
|---|---|
| [discord.py](https://github.com/Rapptz/discord.py) | Discord bot framework |
| [web3.py](https://github.com/ethereum/web3.py) | Ethereum and BNB Smart Chain transactions |
| [solana-py](https://github.com/michaelhly/solana-py) | Solana transactions and SPL token transfers |
| [solders](https://github.com/kevinheavey/solders) | Solana keypair and transaction primitives |
| [aiohttp](https://docs.aiohttp.org) | Async HTTP for Discord API calls |
| [requests](https://docs.python-requests.org) | Crypto price feeds and gas oracle |
| [Flask](https://flask.palletsprojects.com) | Transcript, media and webhook HTTP routes |
| [waitress](https://github.com/Pylons/waitress) | Production WSGI server |
| [python-dotenv](https://github.com/theskumar/python-dotenv) | Loads `.env` for local runs |
| [cryptography](https://cryptography.io) | Verifies Kick webhook signatures |
| [Fly.io](https://fly.io) | Hosting |

---

## Project Structure

```
.
├── main.py
├── Dockerfile
├── fly.toml
├── requirements.txt
├── env.example
├── pyproject.toml
├── docker-entrypoint.sh
├── web.py
├── .github/
│   └── workflows/
│       └── deploy.yml
├── cogs/
│   ├── crypto_sender.py
│   ├── giveaway.py
│   ├── kicklive.py
│   ├── logging.py
│   ├── purge.py
│   ├── tickets.py
│   └── welcomer.py
├── utils/
│   ├── components.py
│   ├── config.py
│   ├── db.py
│   ├── drand.py
│   ├── helpers.py
│   ├── kick.py
│   ├── proof_page.py
│   ├── secrets.py
│   └── webhook_bus.py
├── static_pages/
│   ├── provably_fair.html
│   └── waltandyworld.html
├── tests/
│   ├── behaviour_baseline.json
│   ├── snapshot_behaviour.py
│   └── test_drand.py
└── scripts/
    └── cleanup_verified.py
```

> **Fly.io volume** (`/app/data/`) holds the SQLite databases (`crypto.db`, `giveaways.db`, `tickets.db`), ticket transcripts (`transcripts/`), ticket media (`media/`), the ignored-logging-channels list (`ignored_log_channels.json`), the live GIF (`livegif.mp4`), and static assets (wallet QR images and the bot icon).

---

## Setup

### 1. Get the source code

Contact the project owner to receive the source files directly.

### 2. Install dependencies

```bash
pip3 install -r requirements.txt
```

### 3. Configure environment variables

Copy `env.example` to `.env` and fill in the values:

```bash
cp env.example .env
```

```env
DISCORD_TOKEN=your_discord_bot_token
UPLOAD_SECRET=your_upload_secret
PRIVATE_KEY_ETH=your_eth_private_key
WALLET_ETH=your_eth_wallet_address
PRIVATE_KEY_SOL=your_sol_private_key
WALLET_SOL=your_sol_wallet_address
ETHERSCAN_API_KEY=your_etherscan_api_key
EXCHANGE_RATE_API_KEY=your_exchangerate_api_key
KICK_CLIENT_ID=your_kick_client_id
KICK_CLIENT_SECRET=your_kick_client_secret
DATA_DIR=/app/data
APP_BASE_URL=https://badluckbearbot.fly.dev
FLASK_PORT=8080
```

`.env` is loaded automatically on startup. Real environment variables always take
precedence, so Fly.io secrets override anything in the file.

> **Never commit your `.env` file.**

The bot also requires two privileged gateway intents — **Server Members** and **Message Content** — enabled under **Bot → Privileged Gateway Intents** in the [Discord Developer Portal](https://discord.com/developers/applications). Without them the bot fails to start.

### 4. Prepare persistent data files

Before deploying, place the following files in your Fly.io volume at `/app/data/`:

| File | Purpose |
|---|---|
| `livegif.mp4` | Video posted to general chat when the streamer goes live |
| `ethaddy.png` | QR code image shown with `!botaddress` |
| `soladdy.png` | QR code image shown with `!soladdress` |
| `icons/bearbot.png` | Bot icon served at `/icons/bearbot.png` (used in all embeds) |

### 5. Run locally

```bash
python3 main.py
```

---

## Checks

CI runs these on every push and pull request, and a failure blocks the deploy.
Run the same commands locally to match CI exactly:

```bash
pip3 install ruff==0.16.0 pyright==1.1.411

ruff check \
  --target-version py311 \
  --line-length 120 \
  --select F,E4,E7,E9,B,SIM,UP,I \
  --ignore E501,UP035,UP017,UP041,SIM117,B904 \
  --config "lint.isort.known-first-party=['cogs','utils']" \
  --config "lint.isort.combine-as-imports=true" \
  .

pyright --pythonversion 3.11 main.py web.py cogs utils scripts

python3 tests/test_drand.py
python3 tests/snapshot_behaviour.py --check
```

`snapshot_behaviour.py` compares user-facing strings, command names and the database
schema against `tests/behaviour_baseline.json`. If a change to those is intentional,
regenerate the baseline with `python3 tests/snapshot_behaviour.py`.

---

## Deploying to Fly.io

```bash
fly launch
fly secrets set DISCORD_TOKEN=...
fly secrets set PRIVATE_KEY_ETH=...
fly secrets set WALLET_ETH=...
fly secrets set ETHERSCAN_API_KEY=...
fly secrets set PRIVATE_KEY_SOL=...
fly secrets set WALLET_SOL=...
fly secrets set UPLOAD_SECRET=...
fly secrets set EXCHANGE_RATE_API_KEY=...
fly deploy
```

Make sure the `bot_storage` volume is mounted at `/app/data` and contains the required data files before deploying. Upload them via SFTP:

```bash
fly sftp shell
put /path/to/bearbot.png /app/data/icons/bearbot.png
```

Every push to `main` automatically deploys to Fly.io via GitHub Actions. Add your Fly API token as a repository secret named `FLY_API_TOKEN` (**Settings → Secrets and variables → Actions**), using a token from [fly.io/user/personal_access_tokens](https://fly.io/user/personal_access_tokens). Deploys run one at a time in commit order.

---

## Crypto

The crypto sender moves ETH, BNB, SOL, and stablecoins from the bot's wallets to a member or a raw address. Commands are restricted to authorised users only (`ALLOWED_CRYPTO_USERS` in `utils/config.py`).

The default currency is **CA$** (Canadian dollars). Use the `$` prefix for USD:

```
CA$10   → 10 CAD
$10     → 10 USD
```

| Command | Who | Description |
|---|---|---|
| `!bal` | Authorised | Full wallet balance across ETH, BNB, and SOL chains |
| `!ethbal` | Authorised | ETH chain balance (ETH, USDT, USDC) |
| `!bnbbal` | Authorised | BNB chain balance (BNB, USDT, USDC) |
| `!solbal` | Authorised | SOL chain balance (SOL, USDC, USDT) |
| `!sendeth 0x… CA$amount [@user]` | Authorised | Send ETH to a wallet address |
| `!sendusdt 0x… CA$amount [@user]` | Authorised | Send USDT (ETH) to a wallet address |
| `!sendusdc 0x… CA$amount [@user]` | Authorised | Send USDC (ETH) to a wallet address |
| `!sendbnb 0x… CA$amount [@user]` | Authorised | Send BNB to a wallet address |
| `!bnbusdt 0x… CA$amount [@user]` | Authorised | Send USDT (BSC) to a wallet address |
| `!bnbusdc 0x… CA$amount [@user]` | Authorised | Send USDC (BSC) to a wallet address |
| `!sendsol address CA$amount [@user]` | Authorised | Send SOL to a wallet address |
| `!solusdc address CA$amount [@user]` | Authorised | Send USDC (SOL) to a wallet address |
| `!solusdt address CA$amount [@user]` | Authorised | Send USDT (SOL) to a wallet address |
| `!txhistory [@user]` | Authorised | View paginated transaction history |
| `!botaddress` | Authorised | Show the bot ETH/BNB wallet address |
| `!soladdress` | Authorised | Show the bot SOL wallet address |
| `!cryptohelp` | Authorised | Show all crypto commands |

---

## Commands

| Command | Permission | Description |
|---|---|---|
| `/giveaway_create` | Mod | Start a giveaway immediately |
| `/giveaway_end` | Mod | End a giveaway early |
| `/giveaway_reroll` | Mod | Reroll winner(s) for an ended giveaway |
| `/giveaway_info` | Mod | View info for a specific giveaway |
| `/ticket_panel` | Mod | Deploy the ticket panel to the support channel |
| `/ticket_logs` | Mod | View closed ticket history and transcripts for a user |
| `/active_tickets` | Mod | View all currently open tickets |
| `/reset_counter` | Mod | Unblock a user stuck with an existing open ticket |
| `/rename_ticket` | Mod | Rename the current ticket channel |
| `/add_user` | Mod | Add a member to the current ticket |
| `/remove_user` | Mod | Remove a member from the current ticket |
| `!close [reason]` | Mod | Close the current ticket with an optional reason |
| `!purge <amount>` | Mod | Bulk delete up to 500 messages in a channel |
| `!purge @user <amount>` | Mod | Bulk delete messages from a specific user |
| `!ignorelogging` | Mod | Disable message logging in the current channel |
| `!unignorelogging` | Mod | Re-enable message logging in the current channel |

Duration format for giveaways: `10m`, `2h`, `1d`. Start time for `/giveaway_schedule` also accepts `DD/MM/YYYY HH:MM` UTC. Mod permission covers the Owner, Admin, Manager, and Mod roles (in that hierarchy).

---

## Maintenance

### Adding an authorised crypto user

Add their Discord user ID to `ALLOWED_CRYPTO_USERS` in `utils/config.py` and redeploy.

### Fixing wrongly-verified members

If members ended up with the verified role by mistake, run the one-off cleanup script from the project root. It strips the verified role from anyone who also holds the unverified role and DMs them to re-verify:

```bash
python3 -m scripts.cleanup_verified
```

### Transcript server

Ticket transcripts are hosted at:

```
https://badluckbearbot.fly.dev/transcript/<id>
```

Uploads require the `X-Upload-Token` header matching `UPLOAD_SECRET`.

### Ignored logging channels

Channels where logging is disabled are saved to `data/ignored_log_channels.json` and persist across restarts.

---

## License

Copyright (c) 2026 BadLuckBear Bot. All rights reserved. See [LICENSE](LICENSE).

This project is proprietary. Unauthorised use, copying, or distribution is strictly prohibited.

For inquiries, contact: klaus@mikaelsons.com
