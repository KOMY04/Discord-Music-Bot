"""Multi-source metadata and stream resolution for YouTube, YT Music, SoundCloud, Spotify, etc."""

from __future__ import annotations

import asyncio
import atexit
import logging
import re
from concurrent.futures import ProcessPoolExecutor
from urllib.parse import urlparse

import aiohttp
import spotipy
import yt_dlp
from spotipy.oauth2 import SpotifyClientCredentials

from bot.models import SourceType, Track

logger = logging.getLogger(__name__)

_SPOTIFY_URL_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(track|album|playlist|artist)/([A-Za-z0-9]+)"
)
_URL_RE = re.compile(r"^https?://", re.IGNORECASE)

YTDL_FLAT_OPTIONS: dict = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "skip_download": True,
    "ignoreerrors": True,
    "default_search": "ytsearch",
    "source_address": "0.0.0.0",
}

YTDL_STREAM_OPTIONS: dict = {
    "format": "bestaudio[acodec!=none]/bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "skip_download": True,
    "default_search": "ytsearch",
    "source_address": "0.0.0.0",
    "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
}

YTDL_STREAM_FALLBACK_OPTIONS: dict = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "skip_download": True,
    "default_search": "ytsearch",
    "source_address": "0.0.0.0",
}


class SourceResolutionError(Exception):
    """Raised when a URL or query cannot be resolved into playable tracks."""


_YTDLP_POOL: ProcessPoolExecutor | None = None


def _get_ytdlp_pool() -> ProcessPoolExecutor:
    """Return a lazily-initialized process pool so yt-dlp never contends for the voice GIL."""
    global _YTDLP_POOL
    if _YTDLP_POOL is None:
        _YTDLP_POOL = ProcessPoolExecutor(max_workers=2)
        atexit.register(_YTDLP_POOL.shutdown, wait=False, cancel_futures=True)
    return _YTDLP_POOL


async def _run_ytdlp(fn, *args):
    """Run a blocking yt-dlp function in a separate process (or thread when mocked in tests)."""
    if getattr(yt_dlp.YoutubeDL, "__module__", "") != "yt_dlp.YoutubeDL":
        return await asyncio.to_thread(fn, *args)
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(_get_ytdlp_pool(), fn, *args)
    except Exception:
        logger.debug("ProcessPoolExecutor unavailable, falling back to thread", exc_info=True)
        return await asyncio.to_thread(fn, *args)


def _resolve_ytdlp_worker(
    query: str,
    source_type: SourceType,
    requester_id: int,
    requester_name: str,
    max_playlist_items: int,
) -> list[Track]:
    """Worker function to extract metadata for a URL, playlist, or search query using yt-dlp."""
    target = query if is_url(query) or query.startswith("ytsearch") else f"ytsearch1:{query}"
    opts = dict(YTDL_FLAT_OPTIONS)
    opts["playlistend"] = max_playlist_items

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
    except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError) as exc:
        raise SourceResolutionError(f"Failed to resolve '{query}': {exc}") from exc

    if not info:
        raise SourceResolutionError(f"No results found for '{query}'.")

    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise SourceResolutionError(f"No playable entries found for '{query}'.")
        return [
            SourceResolver._entry_to_track(entry, source_type, requester_id, requester_name)
            for entry in entries[:max_playlist_items]
        ]

    return [SourceResolver._entry_to_track(info, source_type, requester_id, requester_name)]


def _extract_stream_worker(target: str) -> dict | None:
    """Worker function to extract a single playable stream info dict with yt-dlp."""
    info = None
    last_exc: Exception | None = None
    for opts in (YTDL_STREAM_OPTIONS, YTDL_STREAM_FALLBACK_OPTIONS):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False)
            break
        except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError) as exc:
            last_exc = exc
    else:
        raise SourceResolutionError(f"Failed to extract audio stream: {last_exc}") from last_exc

    if not info:
        return None
    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        return entries[0] if entries else None
    return info


def is_url(value: str) -> bool:
    """Return True if the string starts with http:// or https://."""
    return bool(_URL_RE.match(value.strip()))


def classify_source(query: str) -> SourceType:
    """Classify a URL or query into a SourceType."""
    if not is_url(query):
        return SourceType.YOUTUBE

    host = urlparse(query.strip()).netloc.lower()
    if "music.youtube.com" in host:
        return SourceType.YOUTUBE_MUSIC
    if "youtube.com" in host or "youtu.be" in host:
        return SourceType.YOUTUBE
    if "soundcloud.com" in host or "snd.sc" in host:
        return SourceType.SOUNDCLOUD
    if "open.spotify.com" in host or "spotify.link" in host:
        return SourceType.SPOTIFY
    return SourceType.OTHER


def parse_spotify_url(url: str) -> tuple[str, str] | None:
    """Extract (entity_type, entity_id) from a Spotify URL, or None if not matched."""
    match = _SPOTIFY_URL_RE.search(url.strip())
    if not match:
        return None
    return match.group(1), match.group(2)


class SourceResolver:
    """Resolves links and text queries into Track objects and playable audio streams."""

    def __init__(
        self,
        spotify_client_id: str | None = None,
        spotify_client_secret: str | None = None,
        max_playlist_items: int = 100,
    ) -> None:
        self.max_playlist_items = max_playlist_items
        self._spotify: spotipy.Spotify | None = None
        if spotify_client_id and spotify_client_secret:
            auth = SpotifyClientCredentials(
                client_id=spotify_client_id,
                client_secret=spotify_client_secret,
            )
            self._spotify = spotipy.Spotify(auth_manager=auth)

    async def resolve(
        self,
        query: str,
        requester_id: int = 0,
        requester_name: str = "Unknown",
    ) -> list[Track]:
        """Resolve a URL or search query into one or more lazy Track objects."""
        cleaned = query.strip()
        if not cleaned:
            raise SourceResolutionError("Please provide a song link or search query.")

        source_type = classify_source(cleaned)
        if source_type == SourceType.SPOTIFY:
            return await self._resolve_spotify(cleaned, requester_id, requester_name)

        return await _run_ytdlp(
            _resolve_ytdlp_worker,
            cleaned,
            source_type,
            requester_id,
            requester_name,
            self.max_playlist_items,
        )

    async def search_top(
        self,
        query: str,
        limit: int = 5,
        requester_id: int = 0,
        requester_name: str = "Unknown",
    ) -> list[Track]:
        """Search YouTube for the top N matching tracks."""
        cleaned = query.strip()
        if not cleaned:
            return []
        search_expr = f"ytsearch{limit}:{cleaned}"
        return await _run_ytdlp(
            _resolve_ytdlp_worker,
            search_expr,
            SourceType.YOUTUBE,
            requester_id,
            requester_name,
            self.max_playlist_items,
        )

    async def resolve_stream(self, track: Track) -> Track:
        """Populate a Track's direct stream_url right before playback."""
        target = track.webpage_url if track.webpage_url and not track.search_query else None
        if not target:
            query = track.search_query or track.display_title
            target = f"ytsearch1:{query}"

        info = await _run_ytdlp(_extract_stream_worker, target)
        if not info or not info.get("url"):
            raise SourceResolutionError(f"Could not extract an audio stream for '{track.title}'.")

        track.stream_url = info["url"]
        track.http_headers = info.get("http_headers")
        if not track.webpage_url and info.get("webpage_url"):
            track.webpage_url = info["webpage_url"]
        if track.duration is None and info.get("duration"):
            track.duration = int(info["duration"])
        if not track.thumbnail and info.get("thumbnail"):
            track.thumbnail = info["thumbnail"]
        return track

    def _resolve_ytdlp_sync(
        self,
        query: str,
        source_type: SourceType,
        requester_id: int,
        requester_name: str,
    ) -> list[Track]:
        """Extract metadata for a URL, playlist, or search query using yt-dlp."""
        return _resolve_ytdlp_worker(
            query, source_type, requester_id, requester_name, self.max_playlist_items
        )

    def _extract_stream_sync(self, target: str) -> dict | None:
        """Extract a single playable stream info dict with yt-dlp."""
        return _extract_stream_worker(target)

    @staticmethod
    def _entry_to_track(
        entry: dict,
        source_type: SourceType,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        """Convert a yt-dlp info dictionary into a Track."""
        webpage_url = entry.get("webpage_url") or entry.get("url") or ""
        if webpage_url and not is_url(webpage_url) and entry.get("id"):
            webpage_url = f"https://www.youtube.com/watch?v={entry['id']}"

        duration_raw = entry.get("duration")
        duration = int(duration_raw) if isinstance(duration_raw, (int, float)) and duration_raw > 0 else None

        thumbnails = entry.get("thumbnails") or []
        thumbnail = entry.get("thumbnail") or (thumbnails[-1].get("url") if thumbnails else None)

        return Track(
            title=entry.get("title") or "Unknown Title",
            artist=entry.get("artist") or entry.get("uploader") or entry.get("channel") or "Unknown Artist",
            duration=duration,
            webpage_url=webpage_url,
            stream_url=entry.get("url") if entry.get("acodec") not in (None, "none") else None,
            thumbnail=thumbnail,
            source=source_type,
            requester_id=requester_id,
            requester_name=requester_name,
        )

    async def _resolve_spotify(
        self,
        url: str,
        requester_id: int,
        requester_name: str,
    ) -> list[Track]:
        """Resolve a Spotify track, album, playlist, or artist URL into Tracks."""
        if "spotify.link" in urlparse(url).netloc.lower():
            url = await self._expand_short_url(url)

        parsed = parse_spotify_url(url)
        if not parsed:
            raise SourceResolutionError("Unsupported Spotify URL format.")

        entity_type, entity_id = parsed
        if self._spotify is not None:
            return await asyncio.to_thread(
                self._resolve_spotify_api_sync,
                entity_type,
                entity_id,
                url,
                requester_id,
                requester_name,
            )

        if entity_type != "track":
            raise SourceResolutionError(
                "Spotify playlists/albums require `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in `.env`. "
                "Single Spotify track links work without API keys."
            )
        return [await self._resolve_spotify_oembed(url, requester_id, requester_name)]

    def _resolve_spotify_api_sync(
        self,
        entity_type: str,
        entity_id: str,
        original_url: str,
        requester_id: int,
        requester_name: str,
    ) -> list[Track]:
        """Resolve Spotify metadata using the official Spotify Web API."""
        assert self._spotify is not None
        tracks: list[Track] = []

        if entity_type == "track":
            item = self._spotify.track(entity_id)
            tracks.append(self._spotify_item_to_track(item, requester_id, requester_name))
        elif entity_type == "album":
            album = self._spotify.album(entity_id)
            album_thumb = (album.get("images") or [{}])[0].get("url")
            results = album.get("tracks", {})
            while results:
                for item in results.get("items", []):
                    tracks.append(
                        self._spotify_item_to_track(item, requester_id, requester_name, fallback_thumb=album_thumb)
                    )
                    if len(tracks) >= self.max_playlist_items:
                        break
                if len(tracks) >= self.max_playlist_items or not results.get("next"):
                    break
                results = self._spotify.next(results)
        elif entity_type == "playlist":
            results = self._spotify.playlist_items(entity_id, additional_types=("track",))
            while results:
                for row in results.get("items", []):
                    item = row.get("track")
                    if not item or item.get("is_local"):
                        continue
                    tracks.append(self._spotify_item_to_track(item, requester_id, requester_name))
                    if len(tracks) >= self.max_playlist_items:
                        break
                if len(tracks) >= self.max_playlist_items or not results.get("next"):
                    break
                results = self._spotify.next(results)
        elif entity_type == "artist":
            top = self._spotify.artist_top_tracks(entity_id)
            for item in top.get("tracks", [])[: self.max_playlist_items]:
                tracks.append(self._spotify_item_to_track(item, requester_id, requester_name))
        else:
            raise SourceResolutionError(f"Unsupported Spotify link type: {entity_type} ({original_url})")

        if not tracks:
            raise SourceResolutionError("No playable tracks found in that Spotify link.")
        return tracks

    @staticmethod
    def _spotify_item_to_track(
        item: dict,
        requester_id: int,
        requester_name: str,
        fallback_thumb: str | None = None,
    ) -> Track:
        """Convert a Spotify track object into a lazy-resolved Track."""
        title = item.get("name") or "Unknown Title"
        artists = ", ".join(a.get("name", "") for a in item.get("artists", []) if a.get("name")) or "Unknown Artist"
        duration_ms = item.get("duration_ms") or 0
        duration = int(duration_ms // 1000) if duration_ms > 0 else None
        images = (item.get("album") or {}).get("images") or []
        thumbnail = images[0].get("url") if images else fallback_thumb
        webpage_url = (item.get("external_urls") or {}).get("spotify") or ""

        return Track(
            title=title,
            artist=artists,
            duration=duration,
            webpage_url=webpage_url,
            thumbnail=thumbnail,
            source=SourceType.SPOTIFY,
            search_query=f"{artists} - {title} audio",
            requester_id=requester_id,
            requester_name=requester_name,
        )

    @staticmethod
    async def _resolve_spotify_oembed(
        url: str,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        """No-key fallback for single Spotify tracks using Spotify's public oEmbed endpoint."""
        oembed_url = "https://open.spotify.com/oembed"
        async with aiohttp.ClientSession() as session:
            async with session.get(oembed_url, params={"url": url}, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    raise SourceResolutionError(
                        "Failed to fetch Spotify track metadata. Check the link or configure Spotify API keys."
                    )
                data = await resp.json()

        raw_title = (data.get("title") or "").strip()
        if not raw_title:
            raise SourceResolutionError("Could not read track title from Spotify.")

        return Track(
            title=raw_title,
            artist="Spotify Track",
            webpage_url=url,
            thumbnail=data.get("thumbnail_url"),
            source=SourceType.SPOTIFY,
            search_query=f"{raw_title} audio",
            requester_id=requester_id,
            requester_name=requester_name,
        )

    @staticmethod
    async def _expand_short_url(url: str) -> str:
        """Follow redirects on shortened spotify.link URLs."""
        async with aiohttp.ClientSession() as session:
            async with session.get(url, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                return str(resp.url)
