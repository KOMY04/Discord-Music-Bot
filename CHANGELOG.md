# Changelog

All notable changes to this project are documented in this file.

## [1.3.0] - 2026-12-07

### Added
- `/firstplay` command to insert a track at the front of the queue (plays right after the current song).
- `/forward` command to seek forward (`10s` or `30s`) in the currently playing track.
- Range/position support in `/clear` (e.g., `/clear 3` or `/clear 3-5`) in addition to clearing the entire queue.
- Python 3.13+ compatibility via `audioop-lts>=0.2.1` in `requirements.txt`.
- GitHub preparation files: `README.md`, `CHANGELOG.md`, `LICENSE`, `.github/workflows/ci.yml`, and expanded `.gitignore`.

## [1.2.0] - 2026-11-18

### Added
- `/undo` slash command to remove the most recently added song or playlist batch (and skip if it had just started playing).
- `run.bat` Windows launcher that checks `.env` and `ffmpeg`, bootstraps `.venv` and `requirements.txt` if missing, and starts `main.py`.

### Changed
- Increased default `IDLE_TIMEOUT_SECONDS` from `180` (3 minutes) to `1800` (30 minutes).

### Fixed
- Fixed `/play` failing after an automatic idle disconnect: `_idle_worker()` previously cancelled its own `asyncio.Task` inside `stop()`, leaving `_stopping = True` and a stale `VoiceClient`.
- `_ensure_voice()` now force-cleans stale disconnected `VoiceClient` instances before reconnecting.

## [1.1.0] - 2026-11-16

### Added
- `/mute`, `/unmute`, `/volume_up`, and `/volume_down` slash commands.
- Second row of interactive buttons (`Vol -10%`, `Mute`/`Unmute`, `Vol +10%`) on the Now Playing embed.
- Voice and FFmpeg diagnostic logging to `bot.log`.

### Fixed
- **Silent audio / DAVE E2EE incompatibility**: Pinned `davey>=0.1.0,<0.2.0` (`0.1.7`) so `discord.py` completes DAVE voice encryption (`can_encrypt=True`) instead of sending unencrypted Opus packets dropped by Discord clients.
- **Windows FFmpeg stream parsing**: Replaced `-headers "...\r\n"` with `-user_agent "..."` and improved `yt-dlp` format selection (`bestaudio[acodec!=none]/bestaudio/best` with `android`/`web` player clients).
- **Long track titles**: Truncated Now Playing embed titles to Discord's 256-character limit (`_truncate()`), preventing `HTTP 400 Invalid Form Body` errors.

## [1.0.0] - 2026-11-16

### Added
- Initial release of the multi-source Discord music bot (`discord.py[voice]`, `yt-dlp`, `FFmpeg`, `spotipy`).
- Support for YouTube, YouTube Music, SoundCloud, Spotify (Web API + no-key oEmbed single-track fallback), and generic `yt-dlp` links.
- Slash commands (`/play`, `/search`, `/queue`, `/nowplaying`, `/pause`, `/resume`, `/skip`, `/stop`, `/leave`, `/remove`, `/move`, `/shuffle`, `/clear`, `/loop`, `/volume`, `/help`).
- Interactive Now Playing buttons, paginated Songs List, and automatic idle/empty-channel disconnect.
- Unit test suite (`tests/test_player.py`, `tests/test_sources.py`).
