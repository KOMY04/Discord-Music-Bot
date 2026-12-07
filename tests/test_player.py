"""Unit tests for GuildPlayer queue operations, loop modes, and idle timer."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from bot.models import LoopMode, SourceType, Track
from bot.player import GuildPlayer, _build_ffmpeg_before_options
from bot.sources import SourceResolver


def make_track(idx: int, duration: int = 120) -> Track:
    return Track(
        title=f"Song {idx}",
        artist=f"Artist {idx}",
        duration=duration,
        webpage_url=f"https://example.com/{idx}",
        source=SourceType.YOUTUBE,
    )


def make_player(idle_timeout: int = 180) -> GuildPlayer:
    bot = MagicMock()
    bot.loop = asyncio.get_event_loop()
    resolver = SourceResolver()
    return GuildPlayer(guild_id=1, bot=bot, resolver=resolver, idle_timeout_seconds=idle_timeout)


def test_loop_mode_cycling() -> None:
    mode = LoopMode.OFF
    mode = mode.next_mode()
    assert mode == LoopMode.TRACK
    mode = mode.next_mode()
    assert mode == LoopMode.QUEUE
    mode = mode.next_mode()
    assert mode == LoopMode.OFF


@pytest.mark.asyncio
async def test_queue_operations() -> None:
    player = make_player()
    player.queue.extend([make_track(1), make_track(2), make_track(3), make_track(4)])

    moved = player.move(1, 3)
    assert moved.title == "Song 1"
    assert [t.title for t in player.queue] == ["Song 2", "Song 3", "Song 1", "Song 4"]

    removed = player.remove(2)
    assert removed.title == "Song 3"
    assert [t.title for t in player.queue] == ["Song 2", "Song 1", "Song 4"]

    page_items, page, total_pages = player.get_page(page=1, per_page=2)
    assert len(page_items) == 2
    assert page == 1
    assert total_pages == 2

    cleared = player.clear()
    assert cleared == 3
    assert len(player.queue) == 0


@pytest.mark.asyncio
async def test_remove_out_of_range_raises() -> None:
    player = make_player()
    player.queue.append(make_track(1))
    with pytest.raises(IndexError):
        player.remove(5)


@pytest.mark.asyncio
async def test_idle_disconnect_triggers_when_not_playing() -> None:
    called_reasons: list[str] = []

    async def on_idle(p: GuildPlayer, reason: str) -> None:
        called_reasons.append(reason)

    bot = MagicMock()
    bot.loop = asyncio.get_event_loop()
    player = GuildPlayer(
        guild_id=1,
        bot=bot,
        resolver=SourceResolver(),
        idle_timeout_seconds=1,
        on_idle_disconnect=on_idle,
    )
    vc = MagicMock()
    vc.is_connected.return_value = True
    vc.is_playing.return_value = False
    vc.is_paused.return_value = False

    async def fake_disconnect(force: bool = False) -> None:
        vc.is_connected.return_value = False

    vc.disconnect = fake_disconnect
    player.voice_client = vc

    player.schedule_idle_disconnect("Idle test")
    await asyncio.sleep(1.2)
    assert called_reasons == ["Idle test"]
    assert player._stopping is False
    assert player.voice_client is None


@pytest.mark.asyncio
async def test_mute_and_volume_controls() -> None:
    player = make_player()
    assert int(round(player.volume * 100)) == 50

    assert player.volume_up() == 60
    assert player.volume_down(25) == 35

    assert player.toggle_mute() is True
    assert player.is_muted is True
    assert player.unmute() == 35
    assert player.is_muted is False

    player.mute()
    assert player.volume_up(15) == 50
    assert player.is_muted is False


@pytest.mark.asyncio
async def test_undo_last_enqueue_batch() -> None:
    player = make_player()
    # Pretend a track is already playing so enqueue doesn't invoke FFmpeg
    player.current = make_track(0)

    await player.enqueue([make_track(1)])
    await player.enqueue([make_track(2), make_track(3), make_track(4)])
    assert [t.title for t in player.queue] == ["Song 1", "Song 2", "Song 3", "Song 4"]

    removed_count, skipped = await player.undo()
    assert removed_count == 3
    assert skipped is None
    assert [t.title for t in player.queue] == ["Song 1"]

    removed_count, skipped = await player.undo()
    assert removed_count == 1
    assert skipped is None
    assert len(player.queue) == 0

    removed_count, skipped = await player.undo()
    assert removed_count == 0
    assert skipped is None


@pytest.mark.asyncio
async def test_enqueue_front_places_tracks_at_front() -> None:
    player = make_player()
    player.current = make_track(0)

    await player.enqueue([make_track(1), make_track(2)])
    started = await player.enqueue([make_track(3), make_track(4)], front=True)

    assert started is False
    assert [t.title for t in player.queue] == ["Song 3", "Song 4", "Song 1", "Song 2"]


@pytest.mark.asyncio
async def test_clear_positions_single_and_range() -> None:
    player = make_player()
    player.queue.extend([make_track(i) for i in range(1, 7)])

    removed_range = player.clear_positions("3-5")
    assert [t.title for t in removed_range] == ["Song 3", "Song 4", "Song 5"]
    assert [t.title for t in player.queue] == ["Song 1", "Song 2", "Song 6"]

    removed_single = player.clear_positions("2")
    assert [t.title for t in removed_single] == ["Song 2"]
    assert [t.title for t in player.queue] == ["Song 1", "Song 6"]

    with pytest.raises(IndexError):
        player.clear_positions("5")
    with pytest.raises(ValueError):
        player.clear_positions("2-1")
    with pytest.raises(ValueError):
        player.clear_positions("abc")


def test_build_ffmpeg_before_options_includes_seek() -> None:
    opts = _build_ffmpeg_before_options("https://example.com/audio.webm", None, start_seconds=30.0)
    assert "-ss 30.000" in opts


@pytest.mark.asyncio
async def test_seek_forward_restarts_at_new_offset_and_skips_past_end() -> None:
    player = make_player()
    track = make_track(1, duration=100)
    track.stream_url = "https://example.com/audio.webm"
    player.current = track
    player._track_base_offset = 10.0

    vc = MagicMock()
    vc.is_connected.return_value = True
    vc.is_playing.return_value = True
    vc.is_paused.return_value = False
    player.voice_client = vc

    with patch.object(player, "_start_ffmpeg_playback") as mock_start:
        res_track, new_pos, skipped = await player.seek_forward(30)

    assert res_track is track
    assert skipped is False
    assert new_pos is not None and new_pos >= 40.0
    vc.stop.assert_called_once()
    mock_start.assert_called_once()

    vc.stop.reset_mock()
    player._track_base_offset = 80.0
    player._play_started_at = None
    res_track2, new_pos2, skipped2 = await player.seek_forward(30)
    assert res_track2 is track
    assert new_pos2 is None
    assert skipped2 is True
    vc.stop.assert_called_once()


