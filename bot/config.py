"""Configuration loader for the Discord music bot."""

from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    """Application configuration loaded from environment variables."""

    discord_token: str
    spotify_client_id: str | None
    spotify_client_secret: str | None
    idle_timeout_seconds: int
    default_volume: float
    max_playlist_items: int

    @classmethod
    def from_env(cls, env_path: str | None = None) -> Config:
        """Load configuration from a .env file and environment variables."""
        load_dotenv(dotenv_path=env_path)

        discord_token = os.getenv("DISCORD_TOKEN", "").strip()
        if not discord_token or discord_token == "your_discord_bot_token_here":
            raise ValueError(
                "DISCORD_TOKEN is missing or still set to the placeholder value. "
                "Copy .env.example to .env and set your Discord bot token."
            )

        spotify_client_id = os.getenv("SPOTIFY_CLIENT_ID", "").strip() or None
        spotify_client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip() or None

        idle_timeout = _parse_int("IDLE_TIMEOUT_SECONDS", default=1800, minimum=10)
        default_volume_pct = _parse_int("DEFAULT_VOLUME", default=50, minimum=0, maximum=200)
        max_playlist_items = _parse_int("MAX_PLAYLIST_ITEMS", default=100, minimum=1)

        return cls(
            discord_token=discord_token,
            spotify_client_id=spotify_client_id,
            spotify_client_secret=spotify_client_secret,
            idle_timeout_seconds=idle_timeout,
            default_volume=default_volume_pct / 100.0,
            max_playlist_items=max_playlist_items,
        )


def _parse_int(
    name: str,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Parse an integer environment variable with optional bounds."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}.") from exc

    if minimum is not None and value < minimum:
        raise ValueError(f"Environment variable {name} must be >= {minimum}, got {value}.")
    if maximum is not None and value > maximum:
        raise ValueError(f"Environment variable {name} must be <= {maximum}, got {value}.")
    return value
