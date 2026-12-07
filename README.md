# Discord Multi-Source Music Bot

A Python Discord music bot built with `discord.py`, `yt-dlp`, `FFmpeg`, and `spotipy` that streams audio from **YouTube**, **YouTube Music**, **Spotify**, **SoundCloud**, and other `yt-dlp`-supported sources.

## Features

- **Multi-Source Playback**:
  - **YouTube & YouTube Music** (tracks, playlists, and text search)
  - **Spotify** (tracks, albums, playlists, and artist top tracks via Spotify Web API, plus a no-key oEmbed fallback for single tracks)
  - **SoundCloud** (tracks and sets)
  - **Direct / Web Links** (any `yt-dlp`-supported audio/video URL)
- **Interactive Controls**:
  - **Now Playing Embed** with buttons for `Pause / Resume`, `Skip`, `Loop`, `Songs List`, `Stop`, `Vol -10%`, `Mute / Unmute`, and `Vol +10%`.
  - **Paginated Songs List (`/queue`)** with `Previous` and `Next` page buttons.
  - **Search Picker (`/search`)** with a top-5 dropdown menu.
- **Queue & Playback Controls**:
  - Play next (`/firstplay`), seek forward (`/forward`), undo last add (`/undo`), remove, move, shuffle, range clear (`/clear 3-5`), loop (`off` / `track` / `queue`), volume (`0–200%`), mute/unmute, and 30-minute auto-disconnect on idle or empty voice channel.

## Requirements

- **Python 3.10+** (Python 3.12 recommended; Python 3.13+ uses `audioop-lts` included in `requirements.txt`)
- **FFmpeg** installed and available on `PATH`
  - Windows: `winget install Gyan.FFmpeg`
  - macOS: `brew install ffmpeg`
  - Linux (Debian/Ubuntu): `sudo apt install ffmpeg`

## Setup

### 1. Create a Discord Bot Token
1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and create an application.
2. Go to **Bot** → **Reset Token** and copy your token.
3. Go to **OAuth2 → URL Generator**, select `bot` and `applications.commands`, and grant **Send Messages**, **Embed Links**, **Read Message History**, **Connect**, and **Speak**. Open the generated URL to invite the bot to your server.

### 2. Configure `.env`
Copy `.env.example` to `.env` and fill in your `DISCORD_TOKEN`:

```env
DISCORD_TOKEN=your_discord_bot_token_here

# Optional: enables full Spotify playlists, albums, and artist top tracks
SPOTIFY_CLIENT_ID=
SPOTIFY_CLIENT_SECRET=

# Optional behavior settings
IDLE_TIMEOUT_SECONDS=1800
DEFAULT_VOLUME=50
MAX_PLAYLIST_ITEMS=100
```

### 3. Run the Bot

**Windows (one-click):**
Double-click `run.bat` (automatically creates `.venv`, installs dependencies, and launches `main.py`).

**Manual (Windows / macOS / Linux):**
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Slash Commands

| Command | Description |
| :--- | :--- |
| `/play <query>` | Play or queue a link (YouTube, YT Music, Spotify, SoundCloud, etc.) or search query |
| `/firstplay <query>` | Queue a song to play next, right after the current track |
| `/search <query>` | Search YouTube and pick from the top 5 results |
| `/queue [page]` | View the paginated songs list |
| `/nowplaying` | Show the current song and interactive control buttons |
| `/pause` / `/resume` | Pause or resume playback |
| `/skip` | Skip the current song |
| `/forward [seconds]` | Seek forward `10s` or `30s` in the current song |
| `/stop` / `/leave` | Stop playback, clear the queue, and disconnect |
| `/undo` | Undo adding the last queued song or playlist |
| `/remove <position>` | Remove a song from the queue by its 1-based position |
| `/move <from> <to>` | Move a song to a new position in the queue |
| `/shuffle` | Shuffle upcoming songs in the queue |
| `/clear [positions]` | Clear the whole queue or specific position(s) (e.g., `3` or `3-5`) |
| `/loop <off\|track\|queue>` | Set loop mode |
| `/volume <0-200>` | Set exact playback volume |
| `/volume_up [amount]` | Increase volume (default `+10%`) |
| `/volume_down [amount]` | Decrease volume (default `-10%`) |
| `/mute` / `/unmute` | Mute or unmute playback without losing your volume setting |
| `/help` | Show the in-Discord user guide |

## Running Tests

```bash
python -m pytest -v
```
