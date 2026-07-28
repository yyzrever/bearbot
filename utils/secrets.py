import os


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def optional(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


DISCORD_TOKEN         = required("DISCORD_TOKEN")
UPLOAD_SECRET         = required("UPLOAD_SECRET")

PRIVATE_KEY_ETH       = required("PRIVATE_KEY_ETH")
WALLET_ETH            = required("WALLET_ETH")
PRIVATE_KEY_SOL       = required("PRIVATE_KEY_SOL")
WALLET_SOL            = required("WALLET_SOL")

ETHERSCAN_API_KEY     = required("ETHERSCAN_API_KEY")
EXCHANGE_RATE_API_KEY = required("EXCHANGE_RATE_API_KEY")

KICK_CLIENT_ID     = optional("KICK_CLIENT_ID")
KICK_CLIENT_SECRET = optional("KICK_CLIENT_SECRET")
