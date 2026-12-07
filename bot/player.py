"""Per-guild music player, queue management, FFmpeg playback, and idle auto-disconnect."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import shutil
import time
from collections import deque
from typing import Awaitable, Callable

import discord

from bot.models import LoopMode, Track, format_duration
from bot.sources import SourceResolutionError, SourceResolver

logger = logging.getLogger(__name__)

FFMPEG_OPTIONS = "-vn"


def _build_ffmpeg_before_options(
    stream_url: str,
    http_headers: dict[str, str] | None,
    start_seconds: float = 0.0,
) -> str:
    """Build FFmpeg before_options with reconnect flags, optional seek offset, and User-Agent."""
    parts = ["-nostdin"]
    if ".m3u8" in stream_url:
        parts.extend(["-reconnect 1", "-reconnect_delay_max 5"])
    else:
        parts.extend(["-reconnect 1", "-reconnect_streamed 1", "-reconnect_delay_max 5"])

    if http_headers:
        ua = http_headers.get("User-Agent") or http_headers.get("user-agent")
        if ua:
            escaped_ua = ua.replace('"', '\\"')
            parts.append(f'-user_agent "{escaped_ua}"')

    if start_seconds > 0:
        parts.append(f"-ss {start_seconds:.3f}")

    return " ".join(parts)


class GuildPlayer:
    """Manages audio playback, queue state, and idle disconnection for a single guild."""

    def __init__(
        self,
        guild_id: int,
        bot: discord.Client,
        resolver: SourceResolver,
        idle_timeout_seconds: int = 1800,
        default_volume: float = 0.5,
        on_track_start: Callable[[GuildPlayer, Track], Awaitable[None]] | None = None,
        on_idle_disconnect: Callable[[GuildPlayer, str], Awaitable[None]] | None = None,
    ) -> None:
        self.guild_id = guild_id
        self.bot = bot
        self.resolver = resolver
        self.idle_timeout_seconds = idle_timeout_seconds
        self.volume = max(0.0, min(2.0, default_volume))
        self.is_muted: bool = False
        self.on_track_start = on_track_start
        self.on_idle_disconnect = on_idle_disconnect

        self.queue: deque[Track] = deque()
        self.current: Track | None = None
        self.loop_mode: LoopMode = LoopMode.OFF
        self.voice_client: discord.VoiceClient | None = None
        self.text_channel: discord.abc.Messageable | None = None
        self.now_playing_message: discord.Message | None = None

        self._lock = asyncio.Lock()
        self._idle_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._playback_generation = 0
        self._track_base_offset = 0.0
        self._play_started_at: float | None = None
        self._paused_position = 0.0
        self._enqueue_history: deque[list[Track]] = deque(maxlen=20)

    @property
    def is_playing(self) -> bool:
        """Return True if audio is currently playing or paused."""
        return bool(
            self.voice_client
            and self.voice_client.is_connected()
            and (self.voice_client.is_playing() or self.voice_client.is_paused())
        )

    @property
    def is_paused(self) -> bool:
        """Return True if playback is currently paused."""
        return bool(self.voice_client and self.voice_client.is_paused())

    async def enqueue(self, tracks: list[Track], *, front: bool = False) -> bool:
        """Add tracks to the queue (or front if `front=True`) and start playback if idle."""
        async with self._lock:
            self._cancel_idle_disconnect()
            if tracks:
                self._enqueue_history.append(list(tracks))
            if front:
                for track in reversed(tracks):
                    self.queue.appendleft(track)
            else:
                self.queue.extend(tracks)
            should_start = self.current is None and not self.is_playing

        if should_start:
            await self.play_next()
            return True
        return False

    async def play_next(self) -> None:
        """Advance to the next track based on loop mode and start FFmpeg playback."""
        async with self._lock:
            if self._stopping:
                self._stopping = False
                return

            if not self.voice_client or not self.voice_client.is_connected():
                self.current = None
                return

            previous = self.current
            if previous is not None:
                if self.loop_mode == LoopMode.TRACK:
                    next_track: Track | None = previous
                elif self.loop_mode == LoopMode.QUEUE:
                    self.queue.append(previous)
                    next_track = self.queue.popleft() if self.queue else None
                else:
                    next_track = self.queue.popleft() if self.queue else None
            else:
                next_track = self.queue.popleft() if self.queue else None

            if next_track is None:
                self.current = None
                self._schedule_idle_disconnect("Queue finished with no further tracks.")
                return

            self._cancel_idle_disconnect()
            self.current = next_track

        try:
            resolved = await self.resolver.resolve_stream(next_track)
        except SourceResolutionError as exc:
            logger.warning("Failed to resolve stream for %s: %s", next_track.title, exc)
            if self.text_channel:
                await self.text_channel.send(f"Skipped **{next_track.title}**: {exc}")
            async with self._lock:
                if self.loop_mode == LoopMode.TRACK:
                    self.current = None
            await self.play_next()
            return

        async with self._lock:
            if not self.voice_client or not self.voice_client.is_connected():
                self.current = None
                return
            self._start_ffmpeg_playback(resolved, start_seconds=0.0)

        if self.on_track_start:
            try:
                await self.on_track_start(self, resolved)
            except Exception:
                logger.exception("Error in on_track_start callback for guild %s", self.guild_id)

    def _start_ffmpeg_playback(self, track: Track, start_seconds: float = 0.0) -> None:
        """Start FFmpeg playback for `track` at `start_seconds` (caller must hold `self._lock`)."""
        assert self.voice_client is not None
        if not discord.opus.is_loaded():
            discord.opus._load_default()

        ffmpeg_exe = shutil.which("ffmpeg") or "ffmpeg"
        before_opts = _build_ffmpeg_before_options(
            track.stream_url or "", track.http_headers, start_seconds=start_seconds
        )
        audio_source = discord.FFmpegPCMAudio(
            track.stream_url,
            executable=ffmpeg_exe,
            before_options=before_opts,
            options=FFMPEG_OPTIONS,
        )
        effective_volume = 0.0 if self.is_muted else self.volume
        transformer = discord.PCMVolumeTransformer(audio_source, volume=effective_volume)
        conn = getattr(self.voice_client, "_connection", None)
        dave_sess = getattr(conn, "dave_session", None)
        logger.info(
            "Starting playback: vol=%.2f muted=%s offset=%.1fs opus=%s mode=%s dave_ver=%s can_encrypt=%s dave_ready=%s dave_status=%s",
            effective_volume,
            self.is_muted,
            start_seconds,
            discord.opus.is_loaded(),
            getattr(self.voice_client, "mode", None),
            getattr(conn, "dave_protocol_version", None),
            getattr(conn, "can_encrypt", None),
            getattr(dave_sess, "ready", None),
            getattr(dave_sess, "status", None),
        )
        self._playback_generation += 1
        gen = self._playback_generation
        self._track_base_offset = max(0.0, start_seconds)
        self._play_started_at = time.monotonic()
        self._paused_position = self._track_base_offset
        self.voice_client.play(transformer, after=lambda err, g=gen: self._after_playback(err, g))

    def current_position_seconds(self) -> float:
        """Return the estimated playback position in seconds for the current track."""
        if not self.current:
            return 0.0
        if self.is_paused:
            return self._paused_position
        if self._play_started_at is not None:
            return self._track_base_offset + max(0.0, time.monotonic() - self._play_started_at)
        return self._track_base_offset

    async def seek_forward(self, seconds: int) -> tuple[Track | None, float | None, bool]:
        """Skip forward by `seconds` on the current track. Returns (track, new_pos, skipped_to_next)."""
        async with self._lock:
            if not self.current or not self.voice_client or not self.voice_client.is_connected():
                return None, None, False
            if not (self.voice_client.is_playing() or self.voice_client.is_paused()):
                return None, None, False

            track = self.current
            target_pos = self.current_position_seconds() + max(0, seconds)
            if track.duration and target_pos >= track.duration:
                if self.loop_mode == LoopMode.TRACK:
                    self.current = None
                self.voice_client.stop()
                return track, None, True

            if not track.stream_url:
                return None, None, False

            self._playback_generation += 1
            self.voice_client.stop()
            self._start_ffmpeg_playback(track, start_seconds=target_pos)
            return track, target_pos, False

    def _after_playback(self, error: Exception | None, generation: int | None = None) -> None:
        """Thread-safe callback invoked by discord.py when a track finishes."""
        if error:
            logger.error("Voice playback error in guild %s: %s", self.guild_id, error)
        self.bot.loop.call_soon_threadsafe(self._schedule_next_task, generation)

    def _schedule_next_task(self, generation: int | None = None) -> None:
        """Schedule play_next on the bot's asyncio event loop."""
        if generation is not None and generation != self._playback_generation:
            return
        asyncio.create_task(self.play_next())

    async def skip(self) -> Track | None:
        """Skip the current track and return it."""
        async with self._lock:
            skipped = self.current
            if self.loop_mode == LoopMode.TRACK:
                self.current = None
            if self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused()):
                self.voice_client.stop()
            return skipped

    async def stop(self, disconnect: bool = True) -> None:
        """Clear the queue, stop playback, and optionally disconnect from voice."""
        async with self._lock:
            self._cancel_idle_disconnect()
            self.queue.clear()
            self._enqueue_history.clear()
            self.current = None
            was_active = bool(
                self.voice_client and (self.voice_client.is_playing() or self.voice_client.is_paused())
            )
            self._stopping = was_active
            try:
                if was_active and self.voice_client:
                    self.voice_client.stop()
                if disconnect and self.voice_client:
                    try:
                        if self.voice_client.is_connected():
                            await self.voice_client.disconnect(force=False)
                        else:
                            await self.voice_client.disconnect(force=True)
                    finally:
                        self.voice_client = None
            finally:
                if not was_active or disconnect:
                    self._stopping = False

    def pause(self) -> bool:
        """Pause playback if currently playing."""
        if self.voice_client and self.voice_client.is_playing():
            self._paused_position = self.current_position_seconds()
            self._play_started_at = None
            self.voice_client.pause()
            return True
        return False

    def resume(self) -> bool:
        """Resume playback if currently paused."""
        if self.voice_client and self.voice_client.is_paused():
            self._track_base_offset = self._paused_position
            self._play_started_at = time.monotonic()
            self.voice_client.resume()
            return True
        return False

    def set_volume(self, percent: int) -> float:
        """Set volume from 0 to 200 percent and return the normalized float."""
        clamped = max(0, min(200, percent))
        self.volume = clamped / 100.0
        if clamped > 0:
            self.is_muted = False
        if self.voice_client and isinstance(self.voice_client.source, discord.PCMVolumeTransformer):
            self.voice_client.source.volume = 0.0 if self.is_muted else self.volume
        return self.volume

    def mute(self) -> bool:
        """Mute playback without losing the configured volume level."""
        if self.is_muted:
            return False
        self.is_muted = True
        if self.voice_client and isinstance(self.voice_client.source, discord.PCMVolumeTransformer):
            self.voice_client.source.volume = 0.0
        return True

    def unmute(self) -> int:
        """Unmute playback and restore the previous volume percentage."""
        self.is_muted = False
        if self.voice_client and isinstance(self.voice_client.source, discord.PCMVolumeTransformer):
            self.voice_client.source.volume = self.volume
        return int(round(self.volume * 100))

    def toggle_mute(self) -> bool:
        """Toggle mute state and return the new is_muted value."""
        if self.is_muted:
            self.unmute()
        else:
            self.mute()
        return self.is_muted

    def volume_up(self, step_percent: int = 10) -> int:
        """Increase volume by step_percent (default 10%), unmuting if muted."""
        current_pct = int(round(self.volume * 100))
        new_pct = min(200, current_pct + max(1, step_percent))
        self.is_muted = False
        self.set_volume(new_pct)
        return new_pct

    def volume_down(self, step_percent: int = 10) -> int:
        """Decrease volume by step_percent (default 10%)."""
        current_pct = int(round(self.volume * 100))
        new_pct = max(0, current_pct - max(1, step_percent))
        self.set_volume(new_pct)
        return new_pct

    def set_loop_mode(self, mode: LoopMode) -> LoopMode:
        """Set the loop mode."""
        self.loop_mode = mode
        return self.loop_mode

    def remove(self, one_based_index: int) -> Track:
        """Remove and return a track at a 1-based queue position."""
        idx = one_based_index - 1
        if idx < 0 or idx >= len(self.queue):
            raise IndexError(f"Position {one_based_index} is out of range (1–{len(self.queue)}).")
        items = list(self.queue)
        removed = items.pop(idx)
        self.queue = deque(items)
        return removed

    def move(self, from_pos: int, to_pos: int) -> Track:
        """Move a track from one 1-based queue position to another."""
        total = len(self.queue)
        if from_pos < 1 or from_pos > total or to_pos < 1 or to_pos > total:
            raise IndexError(f"Positions must be between 1 and {total}.")
        items = list(self.queue)
        track = items.pop(from_pos - 1)
        items.insert(to_pos - 1, track)
        self.queue = deque(items)
        return track

    def shuffle(self) -> int:
        """Shuffle the queued tracks in place and return the count."""
        items = list(self.queue)
        random.shuffle(items)
        self.queue = deque(items)
        return len(items)

    def clear(self) -> int:
        """Clear all queued tracks (keeps current track playing) and return count removed."""
        count = len(self.queue)
        self.queue.clear()
        self._enqueue_history.clear()
        return count

    def clear_positions(self, spec: str) -> list[Track]:
        """Remove queued tracks matching a 1-based position or range spec (e.g. '3' or '3-5')."""
        total = len(self.queue)
        if total == 0:
            raise IndexError("The queue is empty.")

        positions: set[int] = set()
        for raw_part in spec.split(","):
            part = raw_part.strip()
            if not part:
                continue
            range_match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
            if range_match:
                start, end = int(range_match.group(1)), int(range_match.group(2))
                if start > end:
                    raise ValueError(f"Invalid range `{start}-{end}`: start must be <= end.")
                if start < 1 or end > total:
                    raise IndexError(f"Range `{start}-{end}` is out of range (1–{total}).")
                positions.update(range(start, end + 1))
            elif part.isdigit():
                pos = int(part)
                if pos < 1 or pos > total:
                    raise IndexError(f"Position `{pos}` is out of range (1–{total}).")
                positions.add(pos)
            else:
                raise ValueError("Invalid format. Use a position like `3` or a range like `3-5`.")

        if not positions:
            raise ValueError("Invalid format. Use a position like `3` or a range like `3-5`.")

        items = list(self.queue)
        removed = [track for idx, track in enumerate(items, start=1) if idx in positions]
        self.queue = deque(track for idx, track in enumerate(items, start=1) if idx not in positions)
        return removed

    async def undo(self) -> tuple[int, Track | None]:
        """Undo the most recent enqueue batch. Returns (queued_removed_count, skipped_current_track)."""
        skip_current = False
        async with self._lock:
            if not self._enqueue_history:
                return 0, None

            batch = self._enqueue_history.pop()
            batch_ids = {id(t) for t in batch}

            before_len = len(self.queue)
            self.queue = deque(t for t in self.queue if id(t) not in batch_ids)
            removed_count = before_len - len(self.queue)

            if self.current is not None and id(self.current) in batch_ids:
                skip_current = True

        skipped_track: Track | None = None
        if skip_current:
            skipped_track = await self.skip()
        return removed_count, skipped_track

    def get_page(self, page: int = 1, per_page: int = 10) -> tuple[list[Track], int, int]:
        """Return (tracks_on_page, clamped_page, total_pages) for the queue."""
        total_pages = max(1, math.ceil(len(self.queue) / per_page))
        clamped = max(1, min(page, total_pages))
        start = (clamped - 1) * per_page
        end = start + per_page
        items = list(self.queue)[start:end]
        return items, clamped, total_pages

    def total_queue_duration(self) -> str:
        """Return total formatted duration of all queued tracks with known durations."""
        total = sum(t.duration for t in self.queue if t.duration)
        return format_duration(total) if total > 0 else "Unknown"

    def schedule_idle_disconnect(self, reason: str = "Inactive in voice channel.") -> None:
        """Public helper to start the idle disconnect countdown."""
        self._schedule_idle_disconnect(reason)

    def cancel_idle_disconnect(self) -> None:
        """Public helper to cancel any pending idle disconnect countdown."""
        self._cancel_idle_disconnect()

    def _schedule_idle_disconnect(self, reason: str) -> None:
        """Start an async timer that disconnects the bot if still idle."""
        self._cancel_idle_disconnect()
        if self.idle_timeout_seconds <= 0:
            return
        self._idle_task = asyncio.create_task(self._idle_worker(reason))

    def _cancel_idle_disconnect(self) -> None:
        """Cancel the idle disconnect timer if running (never cancelling the current task)."""
        current_task = asyncio.current_task()
        if self._idle_task and not self._idle_task.done() and self._idle_task is not current_task:
            self._idle_task.cancel()
        self._idle_task = None

    async def _idle_worker(self, reason: str) -> None:
        """Wait for idle_timeout_seconds and disconnect if nothing is playing."""
        try:
            await asyncio.sleep(self.idle_timeout_seconds)
            if self.voice_client and self.voice_client.is_connected() and not self.is_playing:
                await self.stop(disconnect=True)
                if self.on_idle_disconnect:
                    await self.on_idle_disconnect(self, reason)
        except asyncio.CancelledError:
            return
