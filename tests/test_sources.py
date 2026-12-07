"""Unit tests for source classification, duration formatting, and URL parsing."""

from unittest.mock import MagicMock, patch

import pytest
import yt_dlp

from bot.models import SourceType, Track, format_duration
from bot.sources import SourceResolutionError, SourceResolver, classify_source, parse_spotify_url


def test_classify_source() -> None:
    assert classify_source("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == SourceType.YOUTUBE
    assert classify_source("https://youtu.be/dQw4w9WgXcQ") == SourceType.YOUTUBE
    assert classify_source("https://music.youtube.com/watch?v=dQw4w9WgXcQ") == SourceType.YOUTUBE_MUSIC
    assert classify_source("https://soundcloud.com/artist/track") == SourceType.SOUNDCLOUD
    assert classify_source("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC") == SourceType.SPOTIFY
    assert classify_source("never gonna give you up") == SourceType.YOUTUBE
    assert classify_source("https://example.com/audio.mp3") == SourceType.OTHER


def test_parse_spotify_url() -> None:
    assert parse_spotify_url("https://open.spotify.com/track/123abc") == ("track", "123abc")
    assert parse_spotify_url("https://open.spotify.com/intl-ja/playlist/PL999?si=xyz") == ("playlist", "PL999")
    assert parse_spotify_url("https://open.spotify.com/album/ALB123") == ("album", "ALB123")
    assert parse_spotify_url("https://youtube.com/watch?v=123") is None


def test_format_duration() -> None:
    assert format_duration(None) == "Live"
    assert format_duration(0) == "Live"
    assert format_duration(65) == "01:05"
    assert format_duration(3661) == "1:01:01"


@pytest.mark.asyncio
async def test_resolve_empty_query_raises() -> None:
    resolver = SourceResolver()
    with pytest.raises(SourceResolutionError):
        await resolver.resolve("   ")


@pytest.mark.asyncio
async def test_resolve_spotify_playlist_without_keys_raises() -> None:
    resolver = SourceResolver(spotify_client_id=None, spotify_client_secret=None)
    with pytest.raises(SourceResolutionError, match="SPOTIFY_CLIENT_ID"):
        await resolver.resolve("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")


@pytest.mark.asyncio
async def test_resolve_ytdlp_single_track() -> None:
    resolver = SourceResolver()
    fake_info = {
        "title": "Test Song",
        "uploader": "Test Artist",
        "duration": 210,
        "webpage_url": "https://www.youtube.com/watch?v=abc",
        "thumbnail": "https://img.example.com/1.jpg",
    }
    mock_ydl = MagicMock()
    mock_ydl.__enter__.return_value.extract_info.return_value = fake_info

    with patch("bot.sources.yt_dlp.YoutubeDL", return_value=mock_ydl):
        tracks = await resolver.resolve("https://www.youtube.com/watch?v=abc", requester_id=1, requester_name="User")

    assert len(tracks) == 1
    assert isinstance(tracks[0], Track)
    assert tracks[0].title == "Test Song"
    assert tracks[0].artist == "Test Artist"
    assert tracks[0].duration == 210
    assert tracks[0].source == SourceType.YOUTUBE


@pytest.mark.asyncio
async def test_resolve_stream_fallback_on_download_error() -> None:
    resolver = SourceResolver()
    track = Track(
        title="Fallback Song",
        artist="Artist",
        duration=180,
        webpage_url="https://www.youtube.com/watch?v=abc",
        source=SourceType.YOUTUBE,
    )

    failing_ydl = MagicMock()
    failing_ydl.__enter__.return_value.extract_info.side_effect = yt_dlp.utils.DownloadError(
        "Requested format is not available"
    )
    fallback_ydl = MagicMock()
    fallback_ydl.__enter__.return_value.extract_info.return_value = {
        "url": "https://cdn.example.com/audio.webm",
        "http_headers": {"User-Agent": "Test"},
    }

    with patch("bot.sources.yt_dlp.YoutubeDL", side_effect=[failing_ydl, fallback_ydl]):
        resolved = await resolver.resolve_stream(track)

    assert resolved.stream_url == "https://cdn.example.com/audio.webm"


@pytest.mark.asyncio
async def test_resolve_stream_raises_source_resolution_error_when_all_fail() -> None:
    resolver = SourceResolver()
    track = Track(
        title="Broken Song",
        artist="Artist",
        duration=180,
        webpage_url="https://www.youtube.com/watch?v=broken",
        source=SourceType.YOUTUBE,
    )

    failing_ydl = MagicMock()
    failing_ydl.__enter__.return_value.extract_info.side_effect = yt_dlp.utils.DownloadError(
        "Requested format is not available"
    )

    with patch("bot.sources.yt_dlp.YoutubeDL", return_value=failing_ydl):
        with pytest.raises(SourceResolutionError, match="Failed to extract audio stream"):
            await resolver.resolve_stream(track)
