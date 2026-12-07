"""Music slash commands, voice channel lifecycle, and user /help guide."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import Config
from bot.models import LoopMode, Track, format_duration
from bot.player import GuildPlayer
from bot.sources import SourceResolutionError, SourceResolver
from bot.views import (
    NowPlayingView,
    QueuePaginatorView,
    SearchSelectView,
    build_now_playing_embed,
    build_queue_embed,
)

logger = logging.getLogger(__name__)


class MusicCog(commands.Cog):
    """Slash commands and voice event handlers for multi-source music playback."""

    def __init__(self, bot: commands.Bot, config: Config, resolver: SourceResolver) -> None:
        self.bot = bot
        self.config = config
        self.resolver = resolver
        self.players: dict[int, GuildPlayer] = {}

    def get_player(self, guild_id: int) -> GuildPlayer:
        """Retrieve or create the GuildPlayer for a guild."""
        if guild_id not in self.players:
            self.players[guild_id] = GuildPlayer(
                guild_id=guild_id,
                bot=self.bot,
                resolver=self.resolver,
                idle_timeout_seconds=self.config.idle_timeout_seconds,
                default_volume=self.config.default_volume,
                on_track_start=self._handle_track_start,
                on_idle_disconnect=self._handle_idle_disconnect,
            )
        return self.players[guild_id]

    async def _handle_track_start(self, player: GuildPlayer, track: Track) -> None:
        """Send an interactive Now Playing embed whenever a new track starts."""
        if not player.text_channel:
            return
        embed = build_now_playing_embed(player, track)
        view = NowPlayingView(player)
        player.now_playing_message = await player.text_channel.send(embed=embed, view=view)

    async def _handle_idle_disconnect(self, player: GuildPlayer, reason: str) -> None:
        """Notify the text channel when the bot auto-disconnects due to inactivity."""
        if player.text_channel:
            await player.text_channel.send(
                f"Disconnected from voice ({reason} Idle timeout: {self.config.idle_timeout_seconds}s)."
            )

    async def _ensure_voice(self, interaction: discord.Interaction) -> GuildPlayer | None:
        """Ensure the user is in a voice channel and connect/move the bot there."""
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "This command can only be used inside a Discord server.", ephemeral=True
            )
            return None

        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message(
                "Please join a voice channel first!", ephemeral=True
            )
            return None

        target_channel = interaction.user.voice.channel
        player = self.get_player(interaction.guild.id)
        if interaction.channel and isinstance(interaction.channel, discord.abc.Messageable):
            player.text_channel = interaction.channel

        vc = interaction.guild.voice_client
        if vc and isinstance(vc, discord.VoiceClient) and vc.is_connected():
            if vc.channel != target_channel:
                if player.is_playing:
                    await interaction.response.send_message(
                        f"I am already playing in **{vc.channel.name}**. Join that channel to control playback.",
                        ephemeral=True,
                    )
                    return None
                await vc.move_to(target_channel)
            player.voice_client = vc
        else:
            if vc and isinstance(vc, discord.VoiceClient):
                try:
                    await vc.disconnect(force=True)
                except Exception:
                    logger.debug("Ignoring error disconnecting stale VoiceClient", exc_info=True)
            player.voice_client = await target_channel.connect(self_deaf=True)

        return player

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        """Handle bot disconnects and auto-disconnect when left alone in a voice channel."""
        guild = member.guild
        player = self.players.get(guild.id)
        if not player:
            return

        if member.id == self.bot.user.id and before.channel and not after.channel:  # type: ignore[union-attr]
            await player.stop(disconnect=False)
            player.voice_client = None
            return

        vc = guild.voice_client
        if not vc or not isinstance(vc, discord.VoiceClient) or not vc.is_connected():
            return

        non_bot_members = [m for m in vc.channel.members if not m.bot]
        if not non_bot_members:
            player.schedule_idle_disconnect("Voice channel is empty.")
        else:
            if player.is_playing:
                player.cancel_idle_disconnect()

    async def _resolve_and_enqueue(
        self, interaction: discord.Interaction, query: str, *, front: bool = False
    ) -> None:
        """Resolve a link or query and add it to the queue (at the front when `front=True`)."""
        player = await self._ensure_voice(interaction)
        if not player:
            return

        await interaction.response.defer(thinking=True)
        try:
            tracks = await self.resolver.resolve(
                query,
                requester_id=interaction.user.id,
                requester_name=interaction.user.display_name,
            )
        except SourceResolutionError as exc:
            await interaction.followup.send(f"Could not load `{query}`: {exc}")
            return
        except Exception as exc:
            logger.exception("Unexpected error resolving query %s", query)
            await interaction.followup.send(f"Unexpected error while loading `{query}`: {exc}")
            return

        started = await player.enqueue(tracks, front=front)
        if len(tracks) == 1:
            track = tracks[0]
            if started:
                action = "Playing"
            elif front:
                action = "Playing next"
            else:
                action = "Queued"
            await interaction.followup.send(
                f"{action} **{track.display_title}** `[{track.duration_str}]` ({track.source.value})."
            )
        else:
            if front and not started:
                await interaction.followup.send(
                    f"Queued **{len(tracks)} tracks** at the front of the songs list ({tracks[0].source.value})."
                )
            else:
                await interaction.followup.send(
                    f"Added **{len(tracks)} tracks** to the songs list ({tracks[0].source.value})."
                )

    @app_commands.command(name="play", description="Play or queue a song/playlist from YouTube, Spotify, SoundCloud, etc.")
    @app_commands.describe(query="A link (YouTube, YT Music, Spotify, SoundCloud, etc.) or search keywords")
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        await self._resolve_and_enqueue(interaction, query, front=False)

    @app_commands.command(name="firstplay", description="Play a song next right after the current song")
    @app_commands.describe(query="A link (YouTube, YT Music, Spotify, SoundCloud, etc.) or search keywords")
    async def firstplay(self, interaction: discord.Interaction, query: str) -> None:
        await self._resolve_and_enqueue(interaction, query, front=True)

    @app_commands.command(name="search", description="Search for a song and pick from the top 5 results")
    @app_commands.describe(query="Song name or artist to search for")
    async def search(self, interaction: discord.Interaction, query: str) -> None:
        player = await self._ensure_voice(interaction)
        if not player:
            return

        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            tracks = await self.resolver.search_top(
                query,
                limit=5,
                requester_id=interaction.user.id,
                requester_name=interaction.user.display_name,
            )
        except SourceResolutionError as exc:
            await interaction.followup.send(f"Search failed: {exc}", ephemeral=True)
            return

        if not tracks:
            await interaction.followup.send("No results found.", ephemeral=True)
            return

        view = SearchSelectView(tracks, player, requester_id=interaction.user.id)
        await interaction.followup.send(
            f"Top results for **{query}**:", view=view, ephemeral=True
        )

    @app_commands.command(name="queue", description="Show the current songs list / queue")
    @app_commands.describe(page="Page number to view (default: 1)")
    async def queue(self, interaction: discord.Interaction, page: int = 1) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Use this command in a server.", ephemeral=True)
            return
        player = self.get_player(interaction.guild.id)
        embed, clamped_page, total_pages = build_queue_embed(player, page=page)
        view = QueuePaginatorView(player, page=clamped_page, total_pages=total_pages)
        await interaction.response.send_message(embed=embed, view=view)

    @app_commands.command(name="nowplaying", description="Show the currently playing song and controls")
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if not player.current:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
            return
        embed = build_now_playing_embed(player, player.current)
        await interaction.response.send_message(embed=embed, view=NowPlayingView(player))

    @app_commands.command(name="pause", description="Pause the current song")
    async def pause(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if player.pause():
            await interaction.response.send_message("Paused playback.")
        else:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)

    @app_commands.command(name="resume", description="Resume paused playback")
    async def resume(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if player.resume():
            await interaction.response.send_message("Resumed playback.")
        else:
            await interaction.response.send_message("Playback is not paused.", ephemeral=True)

    @app_commands.command(name="skip", description="Skip the current song")
    async def skip(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        skipped = await player.skip()
        if skipped:
            await interaction.response.send_message(f"Skipped **{skipped.display_title}**.")
        else:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)

    @app_commands.command(name="forward", description="Skip forward 10s or 30s in the currently playing song")
    @app_commands.describe(seconds="Number of seconds to skip forward (default: 10)")
    @app_commands.choices(
        seconds=[
            app_commands.Choice(name="10 seconds", value=10),
            app_commands.Choice(name="30 seconds", value=30),
        ]
    )
    async def forward(self, interaction: discord.Interaction, seconds: int = 10) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        track, new_pos, skipped = await player.seek_forward(seconds)
        if not track:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
            return
        if skipped:
            await interaction.response.send_message(f"Skipped past the end of **{track.display_title}**.")
            return
        pos_str = format_duration(int(new_pos or 0))
        await interaction.response.send_message(
            f"Skipped forward **+{seconds}s** on **{track.display_title}** (`{pos_str}`)."
        )

    @app_commands.command(name="stop", description="Stop playback, clear the queue, and disconnect")
    async def stop(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        await player.stop(disconnect=True)
        await interaction.response.send_message("Stopped playback, cleared the songs list, and disconnected.")

    @app_commands.command(name="leave", description="Disconnect the bot from the voice channel")
    async def leave(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        await player.stop(disconnect=True)
        await interaction.response.send_message("Disconnected from voice channel.")

    @app_commands.command(name="remove", description="Remove a song from the queue by its position")
    @app_commands.describe(position="1-based position in /queue")
    async def remove(self, interaction: discord.Interaction, position: int) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        try:
            removed = player.remove(position)
        except IndexError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(f"Removed `{position}.` **{removed.display_title}** from the queue.")

    @app_commands.command(name="move", description="Move a song to a new position in the queue")
    @app_commands.describe(from_pos="Current 1-based position", to_pos="Target 1-based position")
    async def move(self, interaction: discord.Interaction, from_pos: int, to_pos: int) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        try:
            moved = player.move(from_pos, to_pos)
        except IndexError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Moved **{moved.display_title}** from position `{from_pos}` to `{to_pos}`."
        )

    @app_commands.command(name="shuffle", description="Shuffle the upcoming songs in the queue")
    async def shuffle(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        count = player.shuffle()
        if count == 0:
            await interaction.response.send_message("The queue is empty.", ephemeral=True)
        else:
            await interaction.response.send_message(f"Shuffled **{count}** songs in the queue.")

    @app_commands.command(name="clear", description="Clear all queued songs, or specific position(s) like '3' or '3-5'")
    @app_commands.describe(positions="Optional queue position or range to clear (e.g. 3 or 3-5). Leave empty to clear all.")
    async def clear(self, interaction: discord.Interaction, positions: str | None = None) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if not positions or not positions.strip():
            count = player.clear()
            await interaction.response.send_message(f"Cleared **{count}** queued songs.")
            return

        spec = positions.strip()
        try:
            removed = player.clear_positions(spec)
        except (IndexError, ValueError) as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return

        if len(removed) == 1:
            await interaction.response.send_message(
                f"Cleared **{removed[0].display_title}** (position `{spec}`) from the queue."
            )
        else:
            await interaction.response.send_message(
                f"Cleared **{len(removed)}** queued songs (positions `{spec}`)."
            )

    @app_commands.command(name="undo", description="Undo adding the last queued song or playlist")
    async def undo(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        removed_count, skipped = await player.undo()
        if removed_count == 0 and skipped is None:
            await interaction.response.send_message("Nothing to undo.", ephemeral=True)
            return

        if skipped and removed_count > 0:
            msg = (
                f"Undid last add: skipped **{skipped.display_title}** "
                f"and removed **{removed_count}** queued song(s)."
            )
        elif skipped:
            msg = f"Undid last add: skipped **{skipped.display_title}**."
        else:
            msg = f"Undid last add: removed **{removed_count}** queued song(s)."
        await interaction.response.send_message(msg)

    @app_commands.command(name="loop", description="Set the loop mode (off, track, or queue)")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Off", value="off"),
            app_commands.Choice(name="Track (repeat current song)", value="track"),
            app_commands.Choice(name="Queue (repeat entire songs list)", value="queue"),
        ]
    )
    async def loop(self, interaction: discord.Interaction, mode: app_commands.Choice[str]) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        new_mode = player.set_loop_mode(LoopMode(mode.value))
        await interaction.response.send_message(f"Loop mode set to **{new_mode.label}**.")

    @app_commands.command(name="volume", description="Set the playback volume (0% to 200%)")
    @app_commands.describe(percent="Volume percentage between 0 and 200")
    async def volume(self, interaction: discord.Interaction, percent: app_commands.Range[int, 0, 200]) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        player.set_volume(percent)
        await interaction.response.send_message(f"Volume set to **{percent}%**.")

    @app_commands.command(name="volume_up", description="Increase playback volume (default +10%)")
    @app_commands.describe(amount="Percentage to increase (default: 10)")
    async def volume_up(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100] = 10) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        new_pct = player.volume_up(amount)
        await interaction.response.send_message(f"Volume increased to **{new_pct}%**.")

    @app_commands.command(name="volume_down", description="Decrease playback volume (default -10%)")
    @app_commands.describe(amount="Percentage to decrease (default: 10)")
    async def volume_down(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100] = 10) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        new_pct = player.volume_down(amount)
        await interaction.response.send_message(f"Volume decreased to **{new_pct}%**.")

    @app_commands.command(name="mute", description="Mute or unmute the bot's audio playback")
    async def mute(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        muted = player.toggle_mute()
        if muted:
            await interaction.response.send_message("Muted playback.")
        else:
            await interaction.response.send_message(
                f"Unmuted playback (volume: **{int(round(player.volume * 100))}%**)."
            )

    @app_commands.command(name="unmute", description="Unmute the bot's audio playback")
    async def unmute(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        player = self.get_player(interaction.guild.id)
        if not player.is_muted:
            await interaction.response.send_message("Playback is not muted.", ephemeral=True)
            return
        vol_pct = player.unmute()
        await interaction.response.send_message(f"Unmuted playback (volume: **{vol_pct}%**).")

    @app_commands.command(name="help", description="Show all music bot commands, supported sources, and tips")
    async def help(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="Music Bot — User Guide",
            description=(
                "Play music from **YouTube**, **YouTube Music**, **Spotify**, **SoundCloud**, "
                "and more directly in your voice channel."
            ),
            color=discord.Color.blurple(),
        )
        embed.add_field(
            name="Playback Commands",
            value=(
                "`/play <link or query>` — Play or queue a song/playlist\n"
                "`/firstplay <link or query>` — Play a song next after the current song\n"
                "`/search <query>` — Pick from the top 5 search results\n"
                "`/nowplaying` — Show current song & interactive buttons\n"
                "`/pause` / `/resume` — Pause or resume playback\n"
                "`/skip` — Skip to the next song\n"
                "`/forward [10|30]` — Skip forward 10s or 30s in the current song\n"
                "`/stop` / `/leave` — Stop playback and disconnect"
            ),
            inline=False,
        )
        embed.add_field(
            name="Songs List & Queue Management",
            value=(
                "`/queue [page]` — View the paginated songs list\n"
                "`/undo` — Undo adding the last song or playlist\n"
                "`/remove <position>` — Remove a song by its queue number\n"
                "`/move <from> <to>` — Reorder a song in the queue\n"
                "`/shuffle` — Shuffle upcoming songs\n"
                "`/clear [positions]` — Clear the queue, or e.g. `3` or `3-5` (keeps current song playing)"
            ),
            inline=False,
        )
        embed.add_field(
            name="Audio & Behavior",
            value=(
                "`/loop <off|track|queue>` — Repeat off, current song, or whole list\n"
                "`/volume <0-200>` — Set exact playback volume\n"
                "`/volume_up [amount]` / `/volume_down [amount]` — Adjust volume by 10% (or custom)\n"
                "`/mute` / `/unmute` — Mute or unmute playback\n"
                f"**Auto-Disconnect:** Leaves automatically after `{self.config.idle_timeout_seconds}s` "
                "of inactivity or when everyone leaves the voice channel."
            ),
            inline=False,
        )
        embed.add_field(
            name="Supported Sources",
            value=(
                "• **YouTube & YouTube Music** (tracks & playlists)\n"
                "• **Spotify** (tracks, albums, playlists, artist top tracks)\n"
                "• **SoundCloud** (tracks & sets)\n"
                "• **Direct / Other `yt-dlp` links** & text searches"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
