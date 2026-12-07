"""Discord UI embeds, interactive Now Playing controls, queue paginator, and search picker."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from bot.models import Track, format_duration

if TYPE_CHECKING:
    from bot.player import GuildPlayer


def _truncate(text: str, limit: int) -> str:
    """Truncate text to at most `limit` characters with an ellipsis."""
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def build_now_playing_embed(player: GuildPlayer, track: Track) -> discord.Embed:
    """Build the Now Playing embed for the currently active track."""
    status = "Paused" if player.is_paused else "Now Playing"
    embed = discord.Embed(
        title=_truncate(f"{status}: {track.display_title}", 256),
        url=track.webpage_url or None,
        color=discord.Color.blurple(),
    )
    embed.add_field(name="Duration", value=track.duration_str, inline=True)
    embed.add_field(name="Source", value=track.source.value, inline=True)
    embed.add_field(name="Loop", value=player.loop_mode.label, inline=True)
    vol_pct = int(round(player.volume * 100))
    vol_text = f"Muted ({vol_pct}%)" if player.is_muted else f"{vol_pct}%"
    embed.add_field(name="Volume", value=vol_text, inline=True)
    embed.add_field(name="Queued", value=str(len(player.queue)), inline=True)
    embed.add_field(name="Requested by", value=track.requester_name, inline=True)
    if track.thumbnail:
        embed.set_thumbnail(url=track.thumbnail)
    return embed


def build_queue_embed(player: GuildPlayer, page: int = 1, per_page: int = 10) -> tuple[discord.Embed, int, int]:
    """Build a paginated Songs List embed and return (embed, current_page, total_pages)."""
    items, current_page, total_pages = player.get_page(page=page, per_page=per_page)
    embed = discord.Embed(
        title="Songs List / Queue",
        color=discord.Color.green(),
    )

    if player.current:
        now_playing_val = (
            f"**[{player.current.display_title}]({player.current.webpage_url})** "
            f"`[{player.current.duration_str}]` — {player.current.requester_name}"
            if player.current.webpage_url
            else f"**{player.current.display_title}** `[{player.current.duration_str}]` — {player.current.requester_name}"
        )
        embed.add_field(
            name="Now Playing",
            value=_truncate(now_playing_val, 1024),
            inline=False,
        )
    else:
        embed.add_field(name="Now Playing", value="Nothing is currently playing.", inline=False)

    if items:
        start_idx = (current_page - 1) * per_page + 1
        lines = []
        for offset, track in enumerate(items):
            pos = start_idx + offset
            lines.append(
                f"`{pos}.` **{track.display_title}** `[{track.duration_str}]` "
                f"({track.source.value}) — *{track.requester_name}*"
            )
        embed.description = "\n".join(lines)
    else:
        embed.description = "The queue is empty. Use `/play <link or query>` to add songs!"

    embed.set_footer(
        text=(
            f"Page {current_page}/{total_pages} • {len(player.queue)} queued "
            f"• Total: {player.total_queue_duration()} • Loop: {player.loop_mode.label}"
        )
    )
    return embed, current_page, total_pages


async def _ensure_same_voice(interaction: discord.Interaction, player: GuildPlayer) -> bool:
    """Verify the user is in the same voice channel as the bot."""
    if not isinstance(interaction.user, discord.Member) or not interaction.user.voice:
        await interaction.response.send_message(
            "Join a voice channel first to control playback.", ephemeral=True
        )
        return False
    if player.voice_client and player.voice_client.channel != interaction.user.voice.channel:
        await interaction.response.send_message(
            "You must be in the same voice channel as the bot.", ephemeral=True
        )
        return False
    return True


class NowPlayingView(discord.ui.View):
    """Interactive control buttons attached to Now Playing messages."""

    def __init__(self, player: GuildPlayer) -> None:
        super().__init__(timeout=None)
        self.player = player

    @discord.ui.button(label="Pause / Resume", style=discord.ButtonStyle.primary, emoji="⏯️")
    async def pause_resume(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        if self.player.is_paused:
            self.player.resume()
        elif self.player.is_playing:
            self.player.pause()
        else:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
            return

        if self.player.current:
            embed = build_now_playing_embed(self.player, self.player.current)
            await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="⏭️")
    async def skip_track(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        skipped = await self.player.skip()
        if skipped:
            await interaction.response.send_message(f"Skipped **{skipped.display_title}**.", ephemeral=True)
        else:
            await interaction.response.send_message("Nothing to skip.", ephemeral=True)

    @discord.ui.button(label="Loop", style=discord.ButtonStyle.secondary, emoji="🔁")
    async def cycle_loop(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        new_mode = self.player.set_loop_mode(self.player.loop_mode.next_mode())
        if self.player.current:
            embed = build_now_playing_embed(self.player, self.player.current)
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.send_message(f"Loop mode set to **{new_mode.label}**.", ephemeral=True)

    @discord.ui.button(label="Songs List", style=discord.ButtonStyle.secondary, emoji="📜")
    async def show_queue(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        embed, page, total_pages = build_queue_embed(self.player, page=1)
        view = QueuePaginatorView(self.player, page=page, total_pages=total_pages)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, emoji="⏹️", row=0)
    async def stop_playback(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        await self.player.stop(disconnect=True)
        await interaction.response.send_message("Stopped playback, cleared the queue, and disconnected.")

    @discord.ui.button(label="Vol -10%", style=discord.ButtonStyle.secondary, emoji="🔉", row=1)
    async def volume_down(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        new_pct = self.player.volume_down(10)
        if self.player.current:
            embed = build_now_playing_embed(self.player, self.player.current)
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.send_message(f"Volume: **{new_pct}%**.", ephemeral=True)

    @discord.ui.button(label="Mute", style=discord.ButtonStyle.secondary, emoji="🔇", row=1)
    async def toggle_mute(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        muted = self.player.toggle_mute()
        button.label = "Unmute" if muted else "Mute"
        button.style = discord.ButtonStyle.danger if muted else discord.ButtonStyle.secondary
        if self.player.current:
            embed = build_now_playing_embed(self.player, self.player.current)
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            state = "Muted" if muted else f"Unmuted ({int(round(self.player.volume * 100))}%)"
            await interaction.response.send_message(state, ephemeral=True)

    @discord.ui.button(label="Vol +10%", style=discord.ButtonStyle.secondary, emoji="🔊", row=1)
    async def volume_up(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        new_pct = self.player.volume_up(10)
        if self.player.current:
            embed = build_now_playing_embed(self.player, self.player.current)
            await interaction.response.edit_message(embed=embed, view=self)
        else:
            await interaction.response.send_message(f"Volume: **{new_pct}%**.", ephemeral=True)

    async def _seek(self, interaction: discord.Interaction, seconds: int) -> None:
        if not await _ensure_same_voice(interaction, self.player):
            return
        track, new_pos, skipped = await self.player.seek_forward(seconds)
        if not track:
            await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
            return
        if skipped:
            await interaction.response.send_message(
                f"Skipped past the end of **{track.display_title}**.", ephemeral=True
            )
            return
        pos_str = format_duration(int(new_pos or 0))
        await interaction.response.send_message(
            f"Skipped forward **+{seconds}s** to `{pos_str}`.", ephemeral=True
        )

    @discord.ui.button(label="+10s", style=discord.ButtonStyle.secondary, emoji="⏩", row=1)
    async def forward_10s(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._seek(interaction, 10)

    @discord.ui.button(label="+30s", style=discord.ButtonStyle.secondary, emoji="⏩", row=1)
    async def forward_30s(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._seek(interaction, 30)


class QueuePaginatorView(discord.ui.View):
    """Pagination buttons for navigating the Songs List (/queue)."""

    def __init__(self, player: GuildPlayer, page: int = 1, total_pages: int = 1) -> None:
        super().__init__(timeout=120)
        self.player = player
        self.page = page
        self.total_pages = total_pages
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_page.disabled = self.page <= 1
        self.next_page.disabled = self.page >= self.total_pages

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, emoji="◀️")
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        embed, self.page, self.total_pages = build_queue_embed(self.player, page=self.page - 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, emoji="▶️")
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        embed, self.page, self.total_pages = build_queue_embed(self.player, page=self.page + 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=embed, view=self)


class SearchSelectView(discord.ui.View):
    """Dropdown menu for selecting a track from /search results."""

    def __init__(self, tracks: list[Track], player: GuildPlayer, requester_id: int) -> None:
        super().__init__(timeout=60)
        self.tracks = tracks
        self.player = player
        self.requester_id = requester_id

        options = [
            discord.SelectOption(
                label=track.display_title[:100],
                description=f"{track.duration_str} • {track.source.value}"[:100],
                value=str(idx),
            )
            for idx, track in enumerate(tracks[:5])
        ]
        select = discord.ui.Select(placeholder="Choose a song to play...", options=options)
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "Only the user who ran `/search` can pick from this menu.", ephemeral=True
            )
            return

        selected_idx = int(interaction.data["values"][0])  # type: ignore[index]
        chosen = self.tracks[selected_idx]
        started = await self.player.enqueue([chosen])
        if started:
            await interaction.response.edit_message(
                content=f"Playing **{chosen.display_title}** `[{chosen.duration_str}]`.",
                view=None,
            )
        else:
            await interaction.response.edit_message(
                content=f"Added **{chosen.display_title}** `[{chosen.duration_str}]` to the queue.",
                view=None,
            )
