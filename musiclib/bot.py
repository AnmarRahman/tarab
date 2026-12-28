"""Discord bot: send a YouTube / YouTube Music link from your phone, pick a playlist, confirm.

Runs on the PC that holds the music (Tarab.exe --bot). Only one Discord channel and
one Discord user (set with /link) can use it. Nothing changes in the library until the owner
presses "Add"; every change is a normal undoable batch (also listed in the desktop app).
"""
from __future__ import annotations

import asyncio
import logging
import logging.handlers
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass, field

import discord
from discord import app_commands

from . import botconfig
from . import downloader as dl
from . import jellyfin
from .covers import prepare_cover
from .ops import LibraryBusy
from .service import MusicService, PlaylistRef, Proposal, Removal, SongPick, is_file_path, parse_song_list

log = logging.getLogger("musicbot")
VIEW_TIMEOUT = 24 * 3600
MAX_SONGS = 20           # songs in one message (a Discord menu holds 25 options)
MAX_COVER_MB = 25
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif")
COLOR = 0x1DB954


def is_picture(a: discord.Attachment) -> bool:
    return (a.content_type or "").startswith("image/") or a.filename.lower().endswith(IMAGE_EXTS)


def _setup_logging():
    h = logging.handlers.RotatingFileHandler(botconfig.log_path(), maxBytes=1_000_000, backupCount=2,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)
    if sys.stderr:
        root.addHandler(logging.StreamHandler())
    logging.getLogger("discord.gateway").setLevel(logging.WARNING)


def _chunks(lines: list[str], size: int = 1900) -> list[str]:
    out, cur = [], ""
    for l in lines:
        if len(cur) + len(l) + 1 > size:
            out.append(cur); cur = ""
        cur += l + "\n"
    if cur:
        out.append(cur)
    return out or ["(empty)"]


# ====================================================================== proposal message
class ProposalView(discord.ui.View):
    def __init__(self, bot: "MusicBot", prop: Proposal, close: list[PlaylistRef] | None = None):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.bot, self.prop = bot, prop
        self.message: discord.Message | None = None
        self.result: str | None = None      # set once Add or Cancel was pressed
        pls = bot.service.playlists()
        # put close matches (for a typed name that matched several) first
        if close:
            keys = {p.name for p in close}
            pls = close + [p for p in pls if p.name not in keys]
        # Discord allows 25 options per menu: split into up to 4 menus. Each takes several choices, and the
        # choices of all menus (and new playlists) add up.
        self.menus: list[tuple[discord.ui.Select, list[PlaylistRef]]] = []
        self.scope: int | None = None       # song list: which song the menus are for (None: all of them)
        self.scope_sel: discord.ui.Select | None = None
        first_row = 0
        if prop.songs:
            first_row = 1
            self.scope_sel = discord.ui.Select(row=0, options=[
                discord.SelectOption(label="Choosing for: all songs", value="all", emoji="🎶")] + [
                discord.SelectOption(label=f"Choosing for: {i}. {s.entry.title}"[:100], value=str(i - 1),
                                     description=(s.entry.artist or None) and s.entry.artist[:100])
                for i, s in enumerate(prop.songs, 1)])
            self.scope_sel.callback = self._pick_scope
            self.add_item(self.scope_sel)
        chunks = [pls[i:i + 25] for i in range(0, len(pls), 25)][:4 - first_row]
        for n, refs in enumerate(chunks, first_row):
            ph = "Choose playlists (one or more)…" if len(chunks) == 1 else \
                f"{refs[0].name[:18]} … {refs[-1].name[:18]} (pick one or more)"
            sel = discord.ui.Select(placeholder=ph, row=n, min_values=0, max_values=len(refs), options=[
                discord.SelectOption(label=p.name[:100] or "?", value=str(i), description=f"{p.count} songs")
                for i, p in enumerate(refs)])
            sel.callback = self._make_select(sel, refs)
            self.menus.append((sel, refs))
            self.add_item(sel)
        self.add_btn = discord.ui.Button(label="Add", style=discord.ButtonStyle.success, emoji="✅", row=4)
        self.add_btn.callback = self._add
        self.new_btn = discord.ui.Button(label="New playlist", style=discord.ButtonStyle.primary, emoji="➕", row=4)
        self.new_btn.callback = self._new_playlist
        self.clear_btn = discord.ui.Button(label="Clear playlists", style=discord.ButtonStyle.secondary, row=4)
        self.clear_btn.callback = self._clear
        self.cancel_btn = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="✖️", row=4)
        self.cancel_btn.callback = self._cancel
        self.add_item(self.add_btn)
        self.add_item(self.new_btn)
        self.add_item(self.clear_btn)
        self.rename_btn = discord.ui.Button(label="Rename song", style=discord.ButtonStyle.secondary, emoji="✏️",
                                            row=4, disabled=not prop.items)
        self.rename_btn.callback = self._rename
        if prop.link.kind != "library":     # a song you already have keeps its name
            self.add_item(self.rename_btn)
        self.add_item(self.cancel_btn)
        self._sync()

    def _sync(self):
        """Tick the chosen playlists in the menus (Discord forgets them otherwise) and set the buttons."""
        chosen = self._chosen()
        for sel, refs in self.menus:
            for opt, ref in zip(sel.options, refs):
                opt.default = ref.key in chosen
        if self.scope_sel:
            for opt in self.scope_sel.options:
                opt.default = opt.value == ("all" if self.scope is None else str(self.scope))
        everything = self.prop.songs or [self.prop]
        self.add_btn.disabled = not self.prop.items and not any(h.playlists for h in everything)
        self.clear_btn.disabled = not any(h.playlists for h in self._holders())

    # what the menus act on: the download itself, or (song list) all songs / the one picked at the top
    def _holders(self) -> list:
        if not self.prop.songs:
            return [self.prop]
        return self.prop.songs if self.scope is None else [self.prop.songs[self.scope]]

    def _chosen(self) -> set[str]:
        """Playlists ticked in the menus: the ones every song in question goes to."""
        return set.intersection(*({r.key for r in h.playlists} for h in self._holders()))

    def _change(self, add: list[PlaylistRef] = (), remove: set[str] = frozenset()):
        for h in self._holders():
            h.playlists = [r for r in h.playlists if r.key not in remove]
            h.playlists += [r for r in add if r.key not in {x.key for x in h.playlists}]
        self._sync()

    async def _pick_scope(self, interaction: discord.Interaction):
        v = self.scope_sel.values[0]
        self.scope = None if v == "all" else int(v)
        self._sync()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    def embed(self) -> discord.Embed:
        p = self.prop
        e = discord.Embed(title=p.title[:250], url=p.link.url or None, color=COLOR, description="\n".join(
            self.bot.service.describe_songs(p) if p.songs else self.bot.service.describe(p))[:3900])
        target = ", ".join(r.name + (" (new)" if r.path is None else "") for r in p.playlists) or (
            "— none chosen yet —" if p.link.kind == "library" else "— library only —")
        if not p.songs:
            e.add_field(name="Playlists" if len(p.playlists) > 1 else "Playlist", value=target[:1000], inline=False)
        if self.result:
            e.add_field(name="Result", value=self.result[:1000], inline=False)
            e.set_footer(text="Done · /undo reverses it" if self.result.startswith("✅") else "Nothing was changed.")
            return e
        e.add_field(name="What happens when you press Add", value=self.bot.service.playlist_effect(p)[:1000],
                    inline=False)
        e.set_footer(text="Nothing has changed yet. You can pick several playlists below." + (
            " Use “Choosing for” to give one song its own playlists." if p.songs else ""))
        return e

    def _make_select(self, sel: discord.ui.Select, refs: list[PlaylistRef]):
        async def cb(interaction: discord.Interaction):
            before, now = self._chosen(), [refs[int(v)] for v in sel.values]
            # only what was ticked or unticked in this menu changes
            self._change(add=[r for r in now if r.key not in before],
                         remove={r.key for r in refs if r.key in before} - {r.key for r in now})
            await interaction.response.edit_message(embed=self.embed(), view=self)
        return cb

    async def _clear(self, interaction: discord.Interaction):
        for h in self._holders():
            h.playlists = []
        self._sync()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _rename(self, interaction: discord.Interaction):
        if len(self.prop.items) == 1:
            return await interaction.response.send_modal(self._rename_form(self.prop.items[0]))
        # several songs: the card's menus make room for a list of them, until one is renamed or Back is pressed
        await interaction.response.edit_message(content="✏️ Which song do you want to rename?",
                                                view=RenamePicker(self))

    def _rename_form(self, item) -> discord.ui.Modal:
        view, t = self, item.track

        class RenameModal(discord.ui.Modal, title="Rename song"):
            song = discord.ui.TextInput(label="Title", default=(t.title or "")[:200], max_length=200)
            artist = discord.ui.TextInput(label="Artist", default=(t.artist or "")[:200] or None, max_length=200,
                                          required=False)
            album = discord.ui.TextInput(label="Album", default=(t.album or "")[:200] or None, max_length=200,
                                         required=False)

            async def on_submit(self, modal_interaction: discord.Interaction):
                await modal_interaction.response.defer()
                try:
                    it = await asyncio.to_thread(view.bot.service.rename_download, view.prop, item.src,
                                                 str(self.song.value), str(self.artist.value), str(self.album.value))
                    n = it.track
                    note = f"✏️ Renamed to **{n.title}**" + (f" — {n.artist}" if n.artist else "") + "."
                except dl.DownloadError as e:
                    note = f"⚠️ {e}"
                except Exception as e:
                    log.exception("rename failed")
                    note = f"⚠️ The name wasn't changed: {type(e).__name__}: {str(e)[:500]}"
                if view.is_finished():      # added or cancelled meanwhile
                    return await modal_interaction.followup.send(note, ephemeral=True)
                await modal_interaction.edit_original_response(content=note, embed=view.embed(), view=view)

        return RenameModal()

    def _finish(self):
        for c in self.children:
            c.disabled = True
        self.stop()

    async def _new_playlist(self, interaction: discord.Interaction):
        view = self
        suggested = self.bot.service.suggested_playlist_name(self.prop)
        if any(r.path is None for h in self._holders() for r in h.playlists):
            suggested = ""      # the suggested name is taken by the first new playlist: this is another one

        class NameModal(discord.ui.Modal, title="New playlist"):
            name = discord.ui.TextInput(label="Playlist name", default=suggested[:100] or None,
                                        max_length=100, placeholder="e.g. Gym Mix")

            async def on_submit(self, modal_interaction: discord.Interaction):
                n = str(self.name.value).strip()
                svc = view.bot.service
                exact = [p for p in svc.playlists() if p.name.casefold() == n.casefold()]
                ref = exact[0] if exact else svc.new_playlist_ref(n)
                view._change(add=[ref] if n else [])
                note = f"“{exact[0].name}” already exists: the songs are added to it." if exact else None
                await modal_interaction.response.edit_message(content=note, embed=view.embed(), view=view)

        await interaction.response.send_modal(NameModal())

    async def _add(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self._finish()
        await interaction.edit_original_response(content="⏳ Adding…", embed=self.embed(), view=self)
        try:
            async with self.bot.job_lock:
                jid, plan = await asyncio.to_thread(self.bot.service.apply, self.prop.id)
        except LibraryBusy as e:
            await interaction.edit_original_response(content=f"⏸️ {e}", view=self._retry_view())
            return
        except Exception as e:
            log.exception("apply failed")
            await interaction.edit_original_response(content=f"⚠️ That didn't work: {str(e)[:1500]}", view=None)
            return
        p = self.prop
        if not jid:
            msg = "Nothing to change: it was all there already."
            self.result = "Nothing changed: it was all there already."
        else:
            dupes = sum(1 for o in plan.ops if o.category == "quarantine" and o.note.startswith("already in the library"))
            bits = []
            if p.n_new:
                bits.append(f"{p.n_new} new song(s) in the library")
            written = {n.casefold() for n in jellyfin.playlist_names_in(plan)}
            if len(written) == 1:
                bits.append(f"playlist **{jellyfin.playlist_names_in(plan)[0]}** updated")
            elif written:
                bits.append(f"{len(written)} playlists updated")
            if dupes:
                bits.append(f"{dupes} duplicate download(s) set aside (you already had them)")
            msg = "✅ Done: " + ", ".join(bits) + "." + \
                await self.bot.jellyfin_after_change(jellyfin.playlist_names_in(plan)) + \
                  "\nChanged your mind? `/undo`"
            targets = [r for r, _ in p.targets()]
            if targets:
                counts = {r.name.casefold(): r.count for r in self.bot.service.playlists()}
                lines = []
                for r in targets:
                    n = counts.get(r.name.casefold())
                    now = f" (now {n} songs)" if n is not None else ""
                    lines.append(f"✅ Added to **{r.name}**{now}." if r.name.casefold() in written
                                 else f"✅ Already in **{r.name}**{now}.")
                self.result = "\n".join(lines)
            else:
                self.result = "✅ Added to your library (no playlist)."
        await interaction.edit_original_response(content=msg, embed=self.embed(), view=None)

    def _retry_view(self):
        v = discord.ui.View(timeout=VIEW_TIMEOUT)
        b = discord.ui.Button(label="Try again", style=discord.ButtonStyle.primary)

        async def again(interaction: discord.Interaction):
            if interaction.user.id != self.bot.cfg.get("owner_id"):
                return await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            await self._add(interaction)
        b.callback = again
        v.add_item(b)
        return v

    async def _cancel(self, interaction: discord.Interaction):
        self.bot.service.cancel(self.prop.id)
        gone = "" if self.prop.link.kind == "library" else " and the download was thrown away"
        self.result = f"✖️ Cancelled: nothing was added{gone}."
        self._finish()
        await interaction.response.edit_message(content=f"✖️ Cancelled. Nothing was changed{gone}.", embed=self.embed(), view=None)

    async def on_timeout(self):
        self.bot.service.cancel(self.prop.id)
        if self.message:
            try:
                await self.message.edit(content="⌛ Expired, nothing was changed. Send it again.", view=None)
            except discord.HTTPException:
                pass


class RenamePicker(discord.ui.View):
    """Several songs were downloaded: which one gets a new name?"""

    def __init__(self, card: ProposalView):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.card = card
        self.interaction_check = card.interaction_check
        items = card.prop.items[:100]           # Discord: 4 menus of 25
        for row, at in enumerate(range(0, len(items), 25)):
            part = items[at:at + 25]
            sel = discord.ui.Select(row=row, placeholder=f"Songs {at + 1} to {at + len(part)}…", options=[
                discord.SelectOption(label=f"{at + i}. {it.track.title or os.path.basename(it.src)}"[:100],
                                     value=str(at + i - 1), description=(it.track.artist or "")[:100] or None)
                for i, it in enumerate(part, 1)])
            sel.callback = self._make_pick(sel, items)
            self.add_item(sel)
        back = discord.ui.Button(label="Back", emoji="↩️", row=4)
        back.callback = self._back
        self.add_item(back)

    def _make_pick(self, sel, items):
        async def cb(interaction: discord.Interaction):
            await interaction.response.send_modal(self.card._rename_form(items[int(sel.values[0])]))
        return cb

    async def _back(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content=None, embed=self.card.embed(), view=self.card)


class RemoveView(discord.ui.View):
    """Confirm card for /remove: nothing changes until the owner presses Remove."""

    def __init__(self, bot: "MusicBot", rem: Removal):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.bot, self.rem = bot, rem
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    def embed(self) -> discord.Embed:
        r = self.rem
        where = []
        if r.playlist:
            where.append(f"playlist {r.playlist.name}")
        if r.from_library:
            where.append("your library")
        e = discord.Embed(title=f"Remove from {' and '.join(where)}"[:250], color=0xE5534B,
                          description="\n".join(self.bot.service.describe_removal(r))[:3900])
        if getattr(self, "result", None):
            e.add_field(name="Result", value=self.result[:1000], inline=False)
            e.set_footer(text="Done · /undo reverses it" if self.result.startswith("🗑️") else "Nothing was changed.")
            return e
        e.add_field(name="What happens when you press Remove", value=self.bot.service.removal_effect(r)[:1000],
                    inline=False)
        e.set_footer(text="Nothing has changed yet.")
        return e

    def _finish(self):
        for c in self.children:
            c.disabled = True
        self.stop()

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        self._finish()
        await interaction.edit_original_response(content="⏳ Removing…", embed=self.embed(), view=self)
        try:
            async with self.bot.job_lock:
                jid, plan = await asyncio.to_thread(self.bot.service.apply_removal, self.rem.id)
        except LibraryBusy as e:
            self.rem.done = False
            await interaction.edit_original_response(content=f"⏸️ {e} Run `/remove` again in a moment.", view=None)
            return
        except Exception as e:
            log.exception("remove failed")
            await interaction.edit_original_response(content=f"⚠️ That didn't work: {str(e)[:1500]}", view=None)
            return
        if not jid:
            msg = "Nothing to change: it wasn't there any more."
            self.result = "Nothing changed: it wasn't there any more."
        else:
            r = self.rem
            self.result = "🗑️ Removed" + (f" from **{r.playlist.name}**" if r.playlist else "") + \
                (" and from your library (the file is in quarantine)" if r.from_library else "") + "."
            msg = "🗑️ Done." + (" The file is in the quarantine folder." if self.rem.from_library else "") + \
                  await self.bot.jellyfin_after_change(jellyfin.playlist_names_in(plan)) + \
                  "\nChanged your mind? `/undo`"
        await interaction.edit_original_response(content=msg, embed=self.embed(), view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="✖️")
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.bot.service.cancel(self.rem.id)
        self._finish()
        self.result = "✖️ Cancelled: nothing was changed."
        await interaction.response.edit_message(content="✖️ Cancelled. Nothing was changed.", embed=self.embed(),
                                                view=None)

    async def on_timeout(self):
        self.bot.service.cancel(self.rem.id)
        if self.message:
            try:
                await self.message.edit(content="⌛ Expired, nothing was changed.", view=None)
            except discord.HTTPException:
                pass


class SearchView(discord.ui.View):
    """Search results: pick one to download it (then the normal card: playlist, Add)."""

    def __init__(self, bot: "MusicBot", query: str, results: list, playlist: str):
        super().__init__(timeout=3600)
        self.bot, self.query, self.results, self.playlist = bot, query, results, playlist
        self.message: discord.Message | None = None
        opts = []
        for i, r in enumerate(results):
            title = r.title + (f" — {r.artist}" if r.artist else "")
            desc = r.source + (f" · {dl.fmt_secs(r.duration)}" if r.duration else "") + \
                (" · best match" if i == 0 and r.source == "YouTube Music" else "")
            opts.append(discord.SelectOption(label=title[:100], value=str(i), description=desc[:100],
                                             emoji=r.mark))
        self.pick = discord.ui.Select(placeholder="Choose the song to download…", options=opts, row=0)
        self.pick.callback = self._picked
        self.add_item(self.pick)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="✖️", row=1)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    def embed(self) -> discord.Embed:
        lines = []
        for i, r in enumerate(self.results, 1):
            extra = " · " + dl.fmt_secs(r.duration) if r.duration else ""
            tag = f"{r.mark} " + ("**YouTube Music**" if r.source == "YouTube Music" else r.source)
            lines.append(f"**{i}.** [{r.title[:80]}]({r.url})" + (f" — {r.artist[:40]}" if r.artist else "") +
                         f"\n   {tag}{extra}")
        e = discord.Embed(title=f"🔍 {self.query[:200]}", description="\n".join(lines)[:3900], color=COLOR)
        e.set_footer(text="🎵 YouTube Music has the cleanest names. ☁️ SoundCloud is often remixes and edits."
                     + (f"  Playlist: {self.playlist}" if self.playlist else ""))
        return e

    async def _picked(self, interaction: discord.Interaction):
        r = self.results[int(self.pick.values[0])]
        for c in self.children:
            c.disabled = True
        self.stop()
        await interaction.response.edit_message(content=f"✅ Picked: **{r.title}**" +
                                                (f" — {r.artist}" if r.artist else ""), view=None)
        status = await interaction.channel.send("⏳ Looking the song up…")
        await self.bot.run_add(r.url, self.playlist, status, self.query, self.results)

    async def _cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="✖️ Search cancelled.", embed=self.embed(), view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


@dataclass
class ListedSong:
    """One line of a song list: what was typed, what was found, and which result is taken."""
    query: str
    playlists: list[PlaylistRef]
    results: list = field(default_factory=list)
    pick: int | None = None        # index in results; None: left out
    error: str = ""

    @property
    def chosen(self):
        return self.results[self.pick] if self.pick is not None else None


class SongListView(discord.ui.View):
    """What was found for each song of a list, before anything is downloaded: swap, search again, leave out."""

    def __init__(self, bot: "MusicBot", songs: list[ListedSong], close: list[PlaylistRef]):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.bot, self.songs, self.close = bot, songs, close
        self.message: discord.Message | None = None
        self.current: int | None = None
        self._build()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    def _build(self):
        self.clear_items()
        self.song_sel = discord.ui.Select(placeholder="Wrong match? Pick the song to change…", row=0, options=[
            discord.SelectOption(label=f"{i}. {s.chosen.title if s.chosen else s.query}"[:100], value=str(i - 1),
                                 description=(s.chosen.artist if s.chosen else "not found" if not s.results
                                              else "left out")[:100] or None,
                                 default=self.current == i - 1)
            for i, s in enumerate(self.songs, 1)])
        self.song_sel.callback = self._pick_song
        self.add_item(self.song_sel)
        if self.current is not None:
            s = self.songs[self.current]
            opts = [discord.SelectOption(
                label=(r.title + (f" — {r.artist}" if r.artist else ""))[:100], value=str(i), default=s.pick == i,
                description=(r.source + (f" · {dl.fmt_secs(r.duration)}" if r.duration else ""))[:100],
                emoji=r.mark) for i, r in enumerate(s.results)]
            opts.append(discord.SelectOption(label="Leave this song out", value="none", emoji="❌",
                                             default=s.pick is None))
            self.result_sel = discord.ui.Select(placeholder="Take this result instead…", options=opts, row=1)
            self.result_sel.callback = self._pick_result
            self.add_item(self.result_sel)
        n = sum(s.pick is not None for s in self.songs)
        self.go = discord.ui.Button(label=f"Download {n} song{'s' if n != 1 else ''}", emoji="⬇️", row=2,
                                    style=discord.ButtonStyle.success, disabled=not n)
        self.go.callback = self._download
        self.again = discord.ui.Button(label="Search again", emoji="🔍", row=2, disabled=self.current is None)
        self.again.callback = self._search_again
        cancel = discord.ui.Button(label="Cancel", emoji="✖️", row=2)
        cancel.callback = self._cancel
        for b in (self.go, self.again, cancel):
            self.add_item(b)

    def embed(self) -> discord.Embed:
        lines = []
        for i, s in enumerate(self.songs, 1):
            r = s.chosen
            if r:
                to = ", ".join(p.name + (" (new)" if p.path is None else "") for p in s.playlists)
                lines.append(f"✅ **{i}.** [{r.title[:60]}]({r.url})" + (f" – {r.artist[:40]}" if r.artist else "") +
                             (f" ({dl.fmt_secs(r.duration)})" if r.duration else "") +
                             ("" if r.source in ("YouTube Music", "Link") else f" {r.mark}") + (f" → **{to[:80]}**" if to else ""))
            else:
                lines.append(f"❌ **{i}.** {s.query[:80]}: {s.error[:120] or 'left out'}")
        text = ""
        for line in lines:      # whole lines only: a cut-off link would show as raw text
            if len(text) + len(line) > 3900:
                text += "…"
                break
            text += line + "\n"
        e = discord.Embed(title=f"🔍 {len(self.songs)} songs", description=text, color=COLOR)
        e.set_footer(text="Nothing is downloaded yet. Playlists can still be chosen after the download.")
        return e

    async def _refresh(self, interaction: discord.Interaction):
        self._build()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _pick_song(self, interaction: discord.Interaction):
        self.current = int(self.song_sel.values[0])
        await self._refresh(interaction)

    async def _pick_result(self, interaction: discord.Interaction):
        v = self.result_sel.values[0]
        self.songs[self.current].pick = None if v == "none" else int(v)
        await self._refresh(interaction)

    async def _search_again(self, interaction: discord.Interaction):
        view, song = self, self.songs[self.current]

        class QueryModal(discord.ui.Modal, title="Search again"):
            query = discord.ui.TextInput(label="Song name and artist, or a link", default=song.query[:200],
                                         max_length=200)

            async def on_submit(self, modal_interaction: discord.Interaction):
                await modal_interaction.response.defer()
                song.query = str(self.query.value).strip() or song.query
                await view.bot.find_listed(song)
                view._build()
                await modal_interaction.edit_original_response(embed=view.embed(), view=view)

        await interaction.response.send_modal(QueryModal())

    async def _download(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(embed=self.embed(), view=None)
        status = await interaction.channel.send("⏳ Getting ready to download…")
        picks = [SongPick(dl.Entry(s.chosen.id, s.chosen.title, s.chosen.artist, s.chosen.duration, s.chosen.url),
                          list(s.playlists)) for s in self.songs if s.chosen]
        await self.bot.run_songs(picks, self.close, status, self.songs)

    async def _cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="✖️ Cancelled. Nothing was downloaded.", embed=self.embed(),
                                                view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class CoverView(discord.ui.View):
    """A picture came without a clear playlist name: ask which playlist it is for."""

    def __init__(self, bot: "MusicBot", cover: tuple[bytes, str], first: list[PlaylistRef]):
        super().__init__(timeout=3600)
        self.bot, self.cover = bot, cover
        self.message: discord.Message | None = None
        keys = {p.key for p in first}
        pls = first + [p for p in bot.service.playlists() if p.key not in keys]
        self.more = len(pls) > 100
        chunks = [pls[i:i + 25] for i in range(0, min(len(pls), 100), 25)]
        for n, refs in enumerate(chunks):
            sel = discord.ui.Select(row=n, placeholder="Which playlist?" if len(chunks) == 1 else
                                    f"{refs[0].name[:30]} … {refs[-1].name[:30]}", options=[
                discord.SelectOption(label=p.name[:100] or "?", value=str(i), description=f"{p.count} songs")
                for i, p in enumerate(refs)])
            sel.callback = self._make_pick(sel, refs)
            self.add_item(sel)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="✖️", row=4)
        cancel.callback = self._cancel
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    def _make_pick(self, sel: discord.ui.Select, refs: list[PlaylistRef]):
        async def cb(interaction: discord.Interaction):
            self.stop()
            ref = refs[int(sel.values[0])]
            await interaction.response.edit_message(content=f"⏳ Changing the cover of **{ref.name}**…", view=None)
            await interaction.edit_original_response(content=await self.bot.change_cover(ref, self.cover))
        return cb

    async def _cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. No cover was changed.", view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content="No playlist picked, so no cover was changed.", view=None)
            except discord.HTTPException:
                pass


class UndoView(discord.ui.View):
    def __init__(self, bot: "MusicBot", batch: dict):
        super().__init__(timeout=600)
        self.bot, self.batch = bot, batch

    async def interaction_check(self, interaction):
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Undo it", style=discord.ButtonStyle.danger)
    async def undo(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="⏳ Undoing…", view=None)
        try:
            async with self.bot.job_lock:
                problems = await asyncio.to_thread(self.bot.service.undo, self.batch["id"])
        except Exception as e:
            await interaction.edit_original_response(content=f"⚠️ Undo failed: {str(e)[:1500]}")
            return
        if problems:
            await interaction.edit_original_response(
                content="Undone, except:\n" + "\n".join(f"• {p}" for p in problems[:10])[:1800])
        else:
            note = await self.bot.jellyfin_after_change("all")
            await interaction.edit_original_response(content=f"↩️ Undone: {self.batch.get('title', '')}{note}")

    @discord.ui.button(label="Keep it", style=discord.ButtonStyle.secondary)
    async def keep(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="OK, nothing undone.", view=None)


# ====================================================================== bot
class MusicBot(discord.Client):
    def __init__(self, cfg: dict, message_content: bool):
        intents = discord.Intents.default()
        intents.message_content = message_content
        super().__init__(intents=intents)
        self.cfg = cfg
        self.message_content = message_content
        self.tree = app_commands.CommandTree(self)
        self.service = MusicService(cfg["library_root"], cfg.get("ytdlp_path") or None)
        self.job_lock = asyncio.Lock()
        self.restarting = False
        register_commands(self)

    async def setup_hook(self):
        self._scan_loop = asyncio.get_running_loop()
        jellyfin.SCHEDULER.on_started = self._auto_scan_started
        await asyncio.to_thread(self.service.rescan)
        n = await asyncio.to_thread(self.service.clean_old_staging)
        if n:
            log.info("removed %d unconfirmed download folder(s)", n)
        self._covers_task = asyncio.create_task(self.covers_at_start())

    async def covers_at_start(self):
        """Bring the playlist covers in Jellyfin up to date (e.g. right after an update of Tarab)."""
        if not self.cfg.get("jellyfin_autoscan", True) or not jellyfin.configured():
            return
        await self.wait_until_ready()
        await self.send_covers()

    async def send_covers(self):
        """Send Jellyfin the covers it doesn't show yet, and say so in the channel."""
        try:
            done = await asyncio.to_thread(jellyfin.sync_covers, self.service.root)
        except jellyfin.JellyfinError as e:
            log.warning("couldn't send the covers: %s", e)
            return
        except Exception:
            log.exception("sending the covers failed")
            return
        ch = self.get_channel(self.cfg.get("channel_id") or 0)
        if done and ch:
            names = ", ".join(f"**{n}**" for n in done[:30]) + ("…" if len(done) > 30 else "")
            await ch.send(f"🖼️ Updated {len(done)} playlist cover(s) in Jellyfin: {names}"[:1900])

    async def on_ready(self):
        for g in self.guilds:   # per-server sync: commands show up at once
            self.tree.copy_global_to(guild=g)
            await self.tree.sync(guild=g)
        log.info("online as %s in %d server(s); library %s; message content %s", self.user, len(self.guilds),
                 self.service.root, "on" if self.message_content else "off (paste links with @mention or /add)")

    async def on_guild_join(self, guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    # -------------------------------------------------------------- jellyfin
    async def follow_scan(self, jf, status, what, playlists: str = ""):
        """Edit the status message with the scan's progress until Jellyfin is done (max 1 hour)."""
        seen_running, last = False, ""
        await asyncio.sleep(3)
        for i in range(720):
            try:
                st = await asyncio.to_thread(jf.state)
            except jellyfin.JellyfinError as e:
                await status.edit(content=f"⚠️ Lost contact with Jellyfin while scanning {what}: {e}")
                return
            if st.running:
                seen_running = True
                text = f"🔄 Jellyfin is scanning {what}… " + (f"{st.percent:.0f}%" if st.percent is not None else "")
                if text != last:
                    last = text
                    try:
                        await status.edit(content=text)
                    except discord.HTTPException:
                        pass
            elif seen_running or i > 2:
                if playlists:
                    await status.edit(content=f"✅ Jellyfin finished scanning {what}. Updating playlist(s) "
                                              f"{playlists} in Jellyfin…")
                    await asyncio.sleep(jellyfin.PLAYLIST_SETTLE_SECONDS * 2 + 5)
                await status.edit(content=f"✅ Jellyfin finished scanning {what}" +
                                  (f" and updated playlist(s) {playlists}" if playlists else "") +
                                  ". New and changed songs are in Finamp now (pull down to refresh).")
                return
            await asyncio.sleep(5)
        await status.edit(content=f"🔄 Jellyfin is still scanning {what}; check its dashboard for progress.")

    def _auto_scan_started(self, jf, name: str, playlists=None):
        """Called from the scheduler's thread when the automatic music scan starts: tell the channel."""
        if playlists == "all":
            pl_text = "**all playlists**"
        else:
            pl_text = ", ".join(f"**{p}**" for p in (playlists or [])[:6]) + ("…" if len(playlists or []) > 6 else "")

        async def post():
            ch = self.get_channel(self.cfg.get("channel_id") or 0)
            if ch is None:
                return
            status = await ch.send(f"🔄 Jellyfin started scanning **{name}** for your new music…")
            await self.follow_scan(jf, status, f"**{name}**", pl_text)
        try:
            asyncio.run_coroutine_threadsafe(post(), self._scan_loop)
        except (RuntimeError, AttributeError):
            pass

    async def jellyfin_after_change(self, playlists=None) -> str:
        """Ask Jellyfin to scan the music library after a change (if set up); returns a note.
        playlists: names of playlists that changed (re-read in Jellyfin after the scan), or "all"."""
        note = await asyncio.to_thread(jellyfin.autoscan_music, self.service.root, playlists)
        if note:
            return "\n🔄 Jellyfin will scan your music about a minute after your last change; I'll post here when " \
                   "it starts and when it's done."
        return "\nJellyfin shows it after its next library scan (or use `/scan`)."

    # -------------------------------------------------------------- checks
    def allowed(self, user_id: int, channel_id: int) -> str | None:
        """None if allowed, else the reason."""
        if not self.cfg.get("channel_id"):
            return "Type `/link` in the channel you want to use for music first."
        if user_id != self.cfg.get("owner_id"):
            return "Only the owner can use this bot."
        if channel_id != self.cfg.get("channel_id"):
            return f"Use <#{self.cfg['channel_id']}> for music."
        return None

    # -------------------------------------------------------------- pasted links
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.channel.id != self.cfg.get("channel_id"):
            return
        if message.author.id != self.cfg.get("owner_id"):
            return
        text = message.content or ""
        if self.user:
            text = text.replace(f"<@{self.user.id}>", "").replace(f"<@!{self.user.id}>", "")
        songs = parse_song_list(text)
        pictures = [a for a in message.attachments if is_picture(a)]
        if pictures and not any(dl.parse_link(s) for s, _ in songs):     # a picture: a playlist's new cover
            return await self.run_cover(pictures[0], text, message.channel)
        if len(songs) > 1:
            return await self.run_song_list(songs, message.channel)
        if not songs:
            return
        text, playlists = songs[0]
        link = dl.parse_link(text)
        if not link:
            if is_file_path(text):          # a song's file, pasted: it's in the library already
                return await self.run_add_existing(text, playlists, message.channel)
            if "http" in text:
                if self.message_content or (self.user and self.user.mentioned_in(message)):
                    await message.reply("I only take YouTube, YouTube Music and SoundCloud links (a song or a playlist).", mention_author=False)
                return
            if len(text) >= 2 and not text.startswith(("/", "!")):   # a song name: search for it
                await self.run_search(text, playlists, message.channel)
            return
        status = await message.reply("⏳ Looking the link up…", mention_author=False)
        await self.run_add(text, playlists or link.rest, status)

    # -------------------------------------------------------------- playlist covers
    async def read_cover(self, picture: discord.Attachment) -> tuple[bytes, str]:
        """Download a sent picture, ready to be used as a cover. ValueError (for the user) if it can't be."""
        if picture.size > MAX_COVER_MB * 1024 * 1024:
            raise ValueError(f"That picture is too big (the limit is {MAX_COVER_MB} MB).")
        try:
            data = await picture.read()
        except discord.HTTPException as e:
            raise ValueError("I couldn't download that picture from Discord. Send it again.") from e
        try:
            return await asyncio.to_thread(prepare_cover, data)
        except ValueError:
            raise ValueError("I can't read that picture. Send it as a JPG, PNG or WebP (a screenshot of it "
                             "works too).") from None

    async def change_cover(self, ref: PlaylistRef, cover: tuple[bytes, str] | None) -> str:
        """Set (or with None remove) a playlist's cover; returns the text to show."""
        try:
            async with self.job_lock:
                await asyncio.to_thread(self.service.set_cover, ref, cover)
        except (dl.DownloadError, LibraryBusy) as e:
            return f"⚠️ {e}"
        except Exception as e:
            log.exception("changing a cover failed")
            return f"⚠️ The cover wasn't changed: {str(e)[:500]}"
        done = f"🖼️ **{ref.name}** has a new cover." if cover else f"🖼️ Removed the cover of **{ref.name}**."
        return f"{done} `/undo` puts it back how it was.{await self.jellyfin_after_change([ref.name])}"

    async def run_cover(self, picture: discord.Attachment, text: str, channel):
        """A picture sent in the channel, with (hopefully) a playlist's name as its text."""
        status = await channel.send("⏳ Getting the picture…")
        try:
            cover = await self.read_cover(picture)
        except ValueError as e:
            return await status.edit(content=f"⚠️ {e}")
        await self.ask_cover(cover, text, status)

    async def ask_cover(self, cover: tuple[bytes, str], text: str, status):
        """Set the cover when the text names a playlist exactly, else let the owner pick the playlist."""
        text = " ".join(text.split())
        short = re.sub(r"^(new )?cover( for)?\b\s*[:>]?\s*|^>\s*", "", text, flags=re.I)
        for name in dict.fromkeys((text, short)):
            ref = self.service.exact_playlist(name) if name else None
            if ref:
                return await status.edit(content=await self.change_cover(ref, cover))
        ref, close = self.service.find_playlist(short)
        view = CoverView(self, cover, [ref] if ref else close)
        if len(view.children) == 1:
            view.stop()
            return await status.edit(content="You have no playlists yet, so there's nothing to give a cover.")
        ask = f"I have no playlist called exactly “{short[:100]}”. " if short else ""
        more = " (Only 100 fit here: for another one, send the picture with its exact name.)" if view.more else ""
        view.message = status
        await status.edit(content=f"🖼️ {ask}Which playlist is this cover for?{more}", view=view)

    async def find_listed(self, song: ListedSong):
        """Search for one line of a song list and take the best match."""
        song.results, song.pick, song.error = [], None, ""
        try:
            song.results = await asyncio.to_thread(self.service.find_song, song.query)
            song.pick = 0
        except dl.DownloadError as e:
            song.error = str(e).splitlines()[0]
        except Exception as e:
            log.exception("search failed")
            song.error = f"search failed ({type(e).__name__})"

    async def run_song_list(self, songs: list[tuple[str, str]], channel):
        """Several songs in one message: search for all of them, then let the owner check the matches."""
        notes = []
        if len(songs) > MAX_SONGS:
            notes.append(f"⚠️ I took the first {MAX_SONGS} of {len(songs)} songs. For more, send a YouTube Music "
                         "playlist link, or a second message.")
            songs = songs[:MAX_SONGS]
        status = await channel.send(f"🔍 Searching for {len(songs)} songs…")
        listed, close = [], []
        for query, names in songs:
            link = dl.parse_link(query)
            refs, near, said = await asyncio.to_thread(self.service.resolve_playlists,
                                                       names or (link.rest if link else ""))
            listed.append(ListedSong(query[:200], refs))
            close += [p for p in near if p.key not in {c.key for c in close}]
            notes += [n for n in said if n not in notes]
        few = asyncio.Semaphore(3)      # a few at a time: YouTube blocks bursts
        done = 0

        async def one(song):
            nonlocal done
            async with few:
                await self.find_listed(song)
            done += 1
            if done % 3 == 0 and done < len(listed):
                try:
                    await status.edit(content=f"🔍 Searching for {len(listed)} songs… {done} done")
                except discord.HTTPException:
                    pass
        await asyncio.gather(*(one(s) for s in listed))
        view = SongListView(self, listed, close)
        notes.append("Check the matches, then press **Download**.")
        await status.edit(content="\n".join(notes)[:1900], embed=view.embed(), view=view)
        view.message = status

    async def run_songs(self, picks: list[SongPick], close: list[PlaylistRef], status: discord.Message,
                        listed: list[ListedSong] | None = None):
        refused, _ = await self._download_and_ask(lambda progress: self.service.prepare_songs(picks, progress),
                                                  close, "", status)
        by_id = {p.video_id: p for p in refused}
        again = [s for s in listed or [] if s.chosen and s.chosen.id in by_id]
        for s in again[:5]:
            await self.offer_versions(by_id[s.chosen.id], s.query, s.results,
                                      ", ".join(p.name for p in s.playlists), status.channel)

    async def offer_versions(self, problem: dl.Problem, query: str, results: list, playlist: str, channel):
        """YouTube refused one version of a song: let the owner pick another (nothing is picked for them)."""
        rest = dl.other_versions(results, problem)
        if not rest and query:
            try:
                tools = await asyncio.to_thread(self.service.tools)
                rest = dl.other_versions(await asyncio.to_thread(dl.search, query, tools), problem)
            except Exception as e:
                log.warning("no other versions: %s", e)
        if not rest:
            await channel.send("I found no other version to offer. Try `/search` with the song and artist, "
                               "adding “audio” or “lyrics”.")
            return
        view = SearchView(self, query, rest, playlist)
        why = {dl.AGE: "is age-restricted", dl.BOT: "was blocked by YouTube's bot check"}.get(
            problem.kind, "can't be downloaded from SoundCloud")
        text = f"🔁 That version of **{query[:150]}** {why}. Pick another one:"
        if rest[-1].id == problem.video_id:
            text += "\n(The last one is the same version again, for trying later.)"
        view.message = await channel.send(text, embed=view.embed(), view=view)

    async def run_search(self, query: str, playlist: str, channel):
        status = await channel.send(f"🔍 Searching for **{query[:200]}**…")
        try:
            tools = await asyncio.to_thread(self.service.tools)
            if not tools.ok:
                return await status.edit(content="⚠️ This PC is missing: " + "; ".join(tools.missing()))
            results = await asyncio.to_thread(dl.search, query, tools)
        except dl.DownloadError as e:
            return await status.edit(content=f"⚠️ {str(e)[:1800]}")
        except Exception as e:
            log.exception("search failed")
            return await status.edit(content=f"⚠️ Search failed: {type(e).__name__}: {str(e)[:1500]}")
        view = SearchView(self, query, results, playlist)
        await status.edit(content="Pick the right one below:", embed=view.embed(), view=view)
        view.message = status

    async def run_add_existing(self, song: str, playlist_name: str, channel):
        """/addto, or a pasted file path: put a song you already have into playlists (after pressing Add)."""
        svc = self.service
        status = await channel.send("⏳ Looking in your library…")
        try:
            path, close = await asyncio.to_thread(svc.resolve_song, song, None)
            if not path and not close:      # added a moment ago?
                await asyncio.to_thread(svc.rescan)
                path, close = await asyncio.to_thread(svc.resolve_song, song, None)
            if not path:
                name = "that song" if song.startswith("s:") else f"“{song[:300]}”"
                if not close:
                    return await status.edit(content=f"⚠️ I can't find {name} in your library.")
                lines = [f"Several songs match {name}. Use `/addto` and pick one from the list while typing:"]
                return await status.edit(content="\n".join(lines + [f"• {label}" for label, _ in close[:10]])[:1900])
            refs, near, notes = await asyncio.to_thread(svc.resolve_playlists, playlist_name)
            prop = await asyncio.to_thread(svc.prepare_existing, path, refs)
        except dl.DownloadError as e:
            return await status.edit(content=f"⚠️ {str(e)[:1800]}")
        except Exception as e:
            log.exception("addto failed")
            return await status.edit(content=f"⚠️ That didn't work: {type(e).__name__}: {str(e)[:1500]}")
        view = ProposalView(self, prop, near)
        if not refs and not notes:
            notes = ["Choose one or more playlists below, then press **Add**."]
        await status.edit(content="\n".join(notes)[:1900] or None, embed=view.embed(), view=view)
        view.message = status

    async def run_add(self, text: str, playlist_name: str, status: discord.Message | discord.WebhookMessage,
                      query: str = "", results: list | None = None):
        svc = self.service
        refs, close, notes = svc.resolve_playlists(playlist_name)
        refused, song = await self._download_and_ask(lambda progress: svc.prepare(text, refs, progress), close,
                                                     "\n".join(notes)[:1000], status)
        link = dl.parse_link(text)
        song = song or (link.name if link else "")
        if refused and link and link.kind == "video" and (query or song):
            refused[0].video_id = refused[0].video_id or link.video_id
            await self.offer_versions(refused[0], query or song, results or [], playlist_name, status.channel)

    async def _download_and_ask(self, prepare, close: list[PlaylistRef], note: str, status):
        """Download (showing progress), then show the card where the owner chooses playlists and confirms.
        Returns the videos YouTube refused, and (for a single song that failed) its name."""
        svc = self.service
        loop = asyncio.get_running_loop()
        last = {"t": 0.0, "msg": ""}

        def progress(msg: str):
            now = time.monotonic()
            if msg == last["msg"] or now - last["t"] < 2.5:
                return
            last.update(t=now, msg=msg)
            asyncio.run_coroutine_threadsafe(status.edit(content=f"⏳ {msg}"), loop)

        if self.job_lock.locked():
            await status.edit(content="⏳ Waiting for the previous request to finish…")
        try:
            async with self.job_lock:
                prop = await asyncio.to_thread(prepare, progress)
        except dl.DownloadError as e:
            await status.edit(content=f"⚠️ {str(e)[:1800]}")
            return dl.problems_of(e), getattr(e, "song", "")
        except Exception as e:
            log.exception("prepare failed")
            await status.edit(content=f"⚠️ Something went wrong: {type(e).__name__}: {str(e)[:1500]}")
            return [], ""
        view = ProposalView(self, prop, close)
        if prop.songs:
            if not all(s.playlists for s in prop.songs):
                note = "Where should they go? Tick playlists for **all songs**, or pick one song in the first menu " \
                       "to give it its own. Then press **Add**."
        elif not prop.playlists:
            sug = svc.suggested_playlist_name(prop)
            ask = "Where should the songs go? Choose one or more playlists below, or press **➕ New playlist**" + \
                  (f" (it suggests “{sug}”)" if sug else "") + ", then press **Add**."
            note = (note + "\n" if note else "") + ask
        await status.edit(content=note or None, embed=view.embed(), view=view)
        view.message = status if isinstance(status, discord.Message) else None
        return [p for p in prop.failed if getattr(p, "kind", "")], ""


def register_commands(bot: MusicBot):
    tree = bot.tree

    async def playlist_autocomplete(interaction: discord.Interaction, current: str):
        pls = bot.service.playlists()
        # several playlists: "Gym Mix, Road" completes the last name and keeps the ones before it
        before, _, last = current.rpartition(",")
        prefix = before.strip() + ", " if before.strip() else ""
        cur = last.strip().casefold()
        used = {n.strip().casefold() for n in before.split(",")}
        hits = [p for p in pls if cur in p.name.casefold() and p.name.casefold() not in used]
        out = [app_commands.Choice(name=f"{prefix}{p.name} ({p.count})"[-100:], value=prefix + p.name)
               for p in hits if len(prefix + p.name) <= 100][:24]
        if prefix:      # a playlist whose own name contains the comma
            out = [app_commands.Choice(name=f"{p.name} ({p.count})"[:100], value=p.name) for p in pls
                   if current.strip().casefold() in p.name.casefold() and len(p.name) <= 100] + out
        if cur and not any(p.name.casefold() == cur for p in pls) and len(prefix + last.strip()) <= 100:
            out.insert(0, app_commands.Choice(name=f"{prefix}➕ New playlist: {last.strip()}"[-100:],
                                              value=prefix + last.strip()))
        return out[:25]

    async def existing_playlist_autocomplete(interaction: discord.Interaction, current: str):
        cur = current.strip().casefold()
        return [app_commands.Choice(name=f"{p.name} ({p.count})"[:100], value=p.name[:100])
                for p in bot.service.playlists() if not cur or cur in p.name.casefold()][:25]

    async def deny(interaction: discord.Interaction) -> bool:
        why = bot.allowed(interaction.user.id, interaction.channel_id)
        if why:
            await interaction.response.send_message(why, ephemeral=True)
            return True
        return False

    @tree.command(name="link", description="Use this channel for music (the first person to run it becomes the owner)")
    async def link_cmd(interaction: discord.Interaction):
        owner = bot.cfg.get("owner_id")
        if owner and owner != interaction.user.id:
            return await interaction.response.send_message("Only the owner can move the bot.", ephemeral=True)
        bot.cfg.update(botconfig.update(channel_id=interaction.channel_id, owner_id=interaction.user.id))
        await interaction.response.send_message(
            "🎵 This is now the music channel. Type a song name to search for it (several songs: one per "
            "line, `song > playlist` to say where each goes), or paste a YouTube, SoundCloud or YouTube "
            "Music link (a song or a whole playlist, optionally followed by a playlist name). Or use `/search` "
            "and `/add`. Also: `/newplaylist`, "
            "`/addto`, `/remove`, `/playlists`, `/show`, `/cover`, `/rename`, `/move`, `/scan`, `/undo`, `/update`. Send a picture with a "
            "playlist's name to make it that playlist's cover.")

    @tree.command(name="add", description="Download a song or playlist from YouTube, YouTube Music or SoundCloud")
    @app_commands.describe(link="YouTube, YouTube Music or SoundCloud link", playlist="Playlist to add it to (optional; several: separate with commas)")
    @app_commands.autocomplete(playlist=playlist_autocomplete)
    async def add_cmd(interaction: discord.Interaction, link: str, playlist: str | None = None):
        if await deny(interaction):
            return
        if not dl.parse_link(link):
            return await interaction.response.send_message("That isn't a YouTube, YouTube Music or SoundCloud link.",
                                                           ephemeral=True)
        # a normal channel message (an interaction reply can only be edited for 15 minutes)
        await interaction.response.send_message(f"🔗 {link}" + (f"  →  {playlist}" if playlist else ""))
        status = await interaction.channel.send("⏳ Looking the link up…")
        await bot.run_add(link, playlist or "", status)

    async def library_song_autocomplete(interaction: discord.Interaction, current: str):
        from .service import song_key
        hits = await asyncio.to_thread(bot.service.search_songs, current, None, 25)
        return [app_commands.Choice(name=label[:100] or "?", value=song_key(p)) for label, p in hits]

    @tree.command(name="addto", description="Put a song you already have into a playlist")
    @app_commands.describe(song="Start typing its name and pick it (or paste the file's path)",
                           playlist="Playlist to add it to (optional; several: separate with commas)")
    @app_commands.autocomplete(song=library_song_autocomplete, playlist=playlist_autocomplete)
    async def addto_cmd(interaction: discord.Interaction, song: str, playlist: str | None = None):
        if await deny(interaction):
            return
        await interaction.response.send_message("🎵 Add a song from your library" +
                                                (f"  →  {playlist}" if playlist else ""))
        await bot.run_add_existing(song, playlist or "", interaction.channel)

    @tree.command(name="newplaylist", description="Create a new, empty playlist")
    @app_commands.describe(name="Name of the new playlist")
    async def newplaylist_cmd(interaction: discord.Interaction, name: str):
        if await deny(interaction):
            return
        await interaction.response.defer()
        try:
            async with bot.job_lock:
                jid, ref = await asyncio.to_thread(bot.service.create_playlist, name)
        except (dl.DownloadError, LibraryBusy) as e:
            return await interaction.followup.send(f"⚠️ {e}")
        note = await bot.jellyfin_after_change()
        await interaction.followup.send(f"➕ Created the playlist **{ref.name}** (empty). Add songs with "
                                        f"`/add` and pick it, or paste a link followed by `{ref.name}`.{note}")

    @tree.command(name="rename", description="Rename a playlist (its songs and cover stay)")
    @app_commands.describe(playlist="The playlist", new_name="Its new name")
    @app_commands.autocomplete(playlist=existing_playlist_autocomplete)
    async def rename_cmd(interaction: discord.Interaction, playlist: str, new_name: str):
        if await deny(interaction):
            return
        ref = bot.service.exact_playlist(playlist)
        if not ref:
            return await interaction.response.send_message(
                f"No playlist called “{playlist[:200]}”. Pick one from the list while typing.", ephemeral=True)
        await interaction.response.defer()
        try:
            async with bot.job_lock:
                _, new = await asyncio.to_thread(bot.service.rename_playlist, ref, new_name)
        except (dl.DownloadError, LibraryBusy) as e:
            return await interaction.followup.send(f"⚠️ {e}")
        except Exception as e:
            log.exception("renaming a playlist failed")
            return await interaction.followup.send(f"⚠️ Not renamed: {str(e)[:500]}")
        note = await bot.jellyfin_after_change([new.name])
        await interaction.followup.send(
            f"✏️ Renamed **{ref.name}** to **{new.name}**. `/undo` changes it back.\nJellyfin sees it as a new "
            f"playlist: if you downloaded it in Finamp or marked it as a favourite, do that again.{note}")

    async def library_autocomplete(interaction: discord.Interaction, current: str):
        out = [app_commands.Choice(name="All libraries", value="__all__")]
        try:
            libs = await asyncio.to_thread(lambda: jellyfin.Jellyfin().libraries())
        except jellyfin.JellyfinError:
            return out
        cur = current.strip().casefold()
        out += [app_commands.Choice(name=f"{l.name} ({l.kind or 'mixed'})"[:100], value=l.id)
                for l in libs if not cur or cur in l.name.casefold()]
        return out[:25]

    @tree.command(name="scan", description="Ask Jellyfin to scan for new and changed files (all libraries or one)")
    @app_commands.describe(library="Which library (default: all of them)")
    @app_commands.autocomplete(library=library_autocomplete)
    async def scan_cmd(interaction: discord.Interaction, library: str | None = None):
        if await deny(interaction):
            return
        await interaction.response.defer()
        jellyfin.SCHEDULER.cancel()   # a waiting automatic scan: this one replaces it
        try:
            jf = jellyfin.Jellyfin()
            st = await asyncio.to_thread(jf.state)
            if st.running:   # don't queue a second scan behind the one that's running
                pct = f" ({st.percent:.0f}%)" if st.percent is not None else ""
                status = await interaction.channel.send(f"🔄 Jellyfin is already scanning{pct}; following that one.")
                await interaction.followup.send("A scan is already running, so I didn't start another.",
                                                ephemeral=True)
                bot.loop.create_task(bot.follow_scan(jf, status, "your libraries"))
                return
            if library and library != "__all__":
                lib = await asyncio.to_thread(jf.find_library, library)
                if not lib:
                    return await interaction.followup.send(f"Jellyfin has no library called “{library}”.")
                await asyncio.to_thread(jf.scan, lib)
                what = f"**{lib.name}**"
            else:
                await asyncio.to_thread(jf.scan_all)
                what = "**all libraries**"
        except jellyfin.JellyfinError as e:
            return await interaction.followup.send(f"⚠️ {e}")
        status = await interaction.channel.send(f"🔄 Jellyfin is scanning {what}…")
        await interaction.followup.send(f"Started a scan of {what}.", ephemeral=True)

        async def follow():
            await bot.follow_scan(jf, status, what)
            await bot.send_covers()
        bot.loop.create_task(follow())

    @tree.command(name="search", description="Search YouTube Music, YouTube and SoundCloud by song name, then pick one")
    @app_commands.describe(query="Song name (add the artist for a better match)",
                           playlist="Playlist(s), separated by commas (optional; you can also choose after the download)")
    @app_commands.autocomplete(playlist=playlist_autocomplete)
    async def search_cmd(interaction: discord.Interaction, query: str, playlist: str | None = None):
        if await deny(interaction):
            return
        await interaction.response.send_message(f"🔍 {query}" + (f"  →  {playlist}" if playlist else ""))
        await bot.run_search(query, playlist or "", interaction.channel)

    @tree.command(name="playlists", description="List your playlists")
    async def playlists_cmd(interaction: discord.Interaction):
        if await deny(interaction):
            return
        await interaction.response.defer()
        pls = await asyncio.to_thread(bot.service.playlists, True)
        lines = [f"**{p.name}** — {p.count} songs" for p in pls] or ["No playlists yet."]
        parts = _chunks(lines)
        await interaction.followup.send(parts[0])
        for p in parts[1:]:
            await interaction.followup.send(p)

    @tree.command(name="show", description="Show the songs in a playlist")
    @app_commands.autocomplete(playlist=playlist_autocomplete)
    async def show_cmd(interaction: discord.Interaction, playlist: str):
        if await deny(interaction):
            return
        ref, close = bot.service.find_playlist(playlist)
        if not ref:
            names = ", ".join(p.name for p in close[:10])
            return await interaction.response.send_message(
                f"No playlist called “{playlist}”." + (f" Did you mean: {names}?" if names else ""), ephemeral=True)
        await interaction.response.defer()
        songs = await asyncio.to_thread(bot.service.playlist_songs, ref)
        lines = [f"**{ref.name}** — {len(songs)} songs"] + [f"{i}. {s}" for i, s in enumerate(songs, 1)]
        for p in _chunks(lines)[:5]:
            await interaction.followup.send(p)

    async def song_autocomplete(interaction: discord.Interaction, current: str):
        ref = None
        pl_name = getattr(interaction.namespace, "playlist", None)
        if pl_name:
            ref, _ = bot.service.find_playlist(pl_name)
            if not ref:
                return []
        hits = await asyncio.to_thread(bot.service.search_songs, current, ref, 25)
        from .service import song_key
        return [app_commands.Choice(name=label[:100], value=song_key(p)) for label, p in hits]

    @tree.command(name="remove", description="Remove a song from a playlist, or from your whole library")
    @app_commands.describe(
        playlist="Playlist to take it out of (leave empty to pick from the whole library)",
        song="The song (start typing to search)",
        from_library="Also remove it from the library: out of every playlist, file moved to quarantine")
    @app_commands.autocomplete(playlist=existing_playlist_autocomplete, song=song_autocomplete)
    async def remove_cmd(interaction: discord.Interaction, song: str, playlist: str | None = None,
                         from_library: bool = False):
        if await deny(interaction):
            return
        svc = bot.service
        ref = None
        if playlist:
            ref, close = svc.find_playlist(playlist)
            if not ref:
                names = ", ".join(p.name for p in close[:10])
                return await interaction.response.send_message(
                    f"No playlist called “{playlist}”." + (f" Did you mean: {names}?" if names else ""),
                    ephemeral=True)
        elif not from_library:
            from_library = True   # no playlist given: the song comes out of the library
        await interaction.response.defer()
        path, close = await asyncio.to_thread(svc.resolve_song, song, ref)
        if not path:
            where = f"in **{ref.name}**" if ref else "in your library"
            if close:
                lines = [f"Several songs match “{song}” {where}; pick one from the list while typing:"]
                lines += [f"• {label}" for label, _ in close[:10]]
                return await interaction.followup.send("\n".join(lines)[:1900])
            return await interaction.followup.send(f"I can't find “{song}” {where}.")
        try:
            rem = await asyncio.to_thread(svc.prepare_removal, [path], ref, from_library)
        except dl.DownloadError as e:
            return await interaction.followup.send(f"⚠️ {e}")
        view = RemoveView(bot, rem)
        view.message = await interaction.followup.send(embed=view.embed(), view=view, wait=True)

    @tree.command(name="cover", description="Change a playlist's cover picture (or remove it)")
    @app_commands.describe(playlist="The playlist", picture="The new cover (square looks best)",
                           remove="Remove the playlist's cover instead")
    @app_commands.autocomplete(playlist=existing_playlist_autocomplete)
    async def cover_cmd(interaction: discord.Interaction, playlist: str, picture: discord.Attachment | None = None,
                        remove: bool = False):
        if await deny(interaction):
            return
        if bool(picture) == remove:
            return await interaction.response.send_message(
                "Attach a picture, or set `remove` to True (one of the two).", ephemeral=True)
        await interaction.response.defer()
        if remove:
            ref = bot.service.exact_playlist(playlist)
            return await interaction.followup.send(await bot.change_cover(ref, None) if ref else
                                                   f"No playlist called “{playlist[:200]}”.")
        try:
            cover = await bot.read_cover(picture)
        except ValueError as e:
            return await interaction.followup.send(f"⚠️ {e}")
        # show the picture: Discord doesn't display the one attached to a command
        import io
        status = await interaction.followup.send(f"🖼️ New cover for **{playlist[:200]}**…", wait=True,
                                                 file=discord.File(io.BytesIO(cover[0]), "cover" + cover[1]))
        await bot.ask_cover(cover, playlist, status)

    @tree.command(name="move", description="Change the order of a playlist: put a song at another position")
    @app_commands.describe(playlist="The playlist", song="The song to move (start typing to search)",
                           position="Its new number in the playlist (1 = first; a big number = last)")
    @app_commands.autocomplete(playlist=existing_playlist_autocomplete, song=song_autocomplete)
    async def move_cmd(interaction: discord.Interaction, playlist: str, song: str,
                       position: app_commands.Range[int, 1, 100000]):
        if await deny(interaction):
            return
        svc = bot.service
        ref = svc.exact_playlist(playlist)
        if not ref:
            return await interaction.response.send_message(
                f"No playlist called “{playlist[:200]}”. Pick one from the list while typing.", ephemeral=True)
        await interaction.response.defer()
        path, close = await asyncio.to_thread(svc.resolve_song, song, ref)
        if not path:
            if close:
                lines = [f"Several songs match “{song[:200]}” in **{ref.name}**; pick one from the list while typing:"]
                return await interaction.followup.send("\n".join(lines + [f"• {l}" for l, _ in close[:10]])[:1900])
            return await interaction.followup.send(f"I can't find “{song[:200]}” in **{ref.name}**.")
        try:
            async with bot.job_lock:
                old, new, songs = await asyncio.to_thread(svc.move_song, ref, path, position)
        except (dl.DownloadError, LibraryBusy) as e:
            return await interaction.followup.send(f"⚠️ {e}")
        except Exception as e:
            log.exception("moving a song failed")
            return await interaction.followup.send(f"⚠️ Not moved: {str(e)[:500]}")
        note = await bot.jellyfin_after_change([ref.name])
        first = max(0, new - 3)
        around = [f"**{i}. {s[:120]}** ⬅️" if i == new else f"{i}. {s[:120]}"
                  for i, s in enumerate(songs[first:new + 2], first + 1)]
        await interaction.followup.send(f"↕️ Moved from number {old} to {new} in **{ref.name}**:\n" +
                                        "\n".join(around) + f"\n`/undo` puts it back.{note}")

    @tree.command(name="undo", description="Undo the last change the bot made")
    async def undo_cmd(interaction: discord.Interaction):
        if await deny(interaction):
            return
        b = await asyncio.to_thread(bot.service.last_batch)
        if not b:
            return await interaction.response.send_message("There's nothing from the bot to undo.")
        await interaction.response.send_message(
            f"Undo **{b.get('title', b['id'])}** (from {b.get('created', '?').replace('T', ' ')})? "
            "Everything that batch changed goes back to how it was.",
            view=UndoView(bot, b))

    @tree.command(name="status", description="Is everything set up? (library, yt-dlp, ffmpeg, Deno)")
    async def status_cmd(interaction: discord.Interaction):
        if await deny(interaction):
            return
        await interaction.response.defer()
        t = await asyncio.to_thread(bot.service.tools)
        lib = await asyncio.to_thread(bot.service.library)
        v = await asyncio.to_thread(dl.tool_version, t.ytdlp) if t.ytdlp else "missing"
        lines = [f"📁 Library: `{bot.service.root}` — {len(lib.tracks)} songs, {len(lib.playlist_files)} playlists",
                 f"⬇️ yt-dlp: {v}",
                 f"🎞️ ffmpeg: {'found' if t.ffmpeg else 'missing'}",
                 f"🟨 JavaScript runtime: {t.js_name or 'missing'}"]
        if t.missing():
            lines.append("Missing: " + "; ".join(t.missing()))
        await interaction.followup.send("\n".join(lines))

    @tree.command(name="update", description="Update Tarab itself and yt-dlp (also try this when downloads fail)")
    async def update_cmd(interaction: discord.Interaction):
        if await deny(interaction):
            return
        await interaction.response.defer()
        from . import __version__, updater
        out = await asyncio.to_thread(dl.self_update, bot.service.tools())
        await interaction.followup.send(f"**yt-dlp**\n```\n{out[:1700]}\n```")
        if not updater.is_frozen():
            return await interaction.followup.send("Tarab runs from source code here: update it with git.")
        try:
            newer, rel = await asyncio.to_thread(updater.check)
        except updater.UpdateError as e:
            return await interaction.followup.send(f"⚠️ {e}")
        if not newer:
            return await interaction.followup.send(f"✅ Tarab {__version__} is the newest version.")
        status = await interaction.channel.send(f"⏳ Updating Tarab {__version__} → {rel.version}…")
        if bot.job_lock.locked():
            await status.edit(content="⏳ Waiting for the current request to finish before updating…")
        async with bot.job_lock:
            try:
                await asyncio.to_thread(updater.install, rel)
            except updater.UpdateError as e:
                return await status.edit(content=f"⚠️ {e}")
            notes = f"\n>>> {rel.notes[:1200]}" if rel.notes else ""
            await status.edit(content=f"✅ Updated to Tarab {rel.version}. Restarting the bot, back in a few "
                                      f"seconds. (Restart the app on the PC too if it's open.){notes}")
            updater.launch(["--bot", "--after-update"])
            log.info("updated to %s, restarting", rel.version)
            await asyncio.to_thread(jellyfin.SCHEDULER.flush)
            bot.restarting = True
            await bot.close()


# ====================================================================== entry point
def _single_instance(wait: float = 0) -> bool:
    """True if this is the only bot. After an update the old bot may still be closing: wait for it."""
    if os.name != "nt":
        return True
    import ctypes
    k = ctypes.windll.kernel32
    deadline = time.monotonic() + wait
    while True:
        h = k.CreateMutexW(None, False, "Local\\MusicLibraryTidyDiscordBot")
        if k.GetLastError() != 183:   # ERROR_ALREADY_EXISTS
            _single_instance.h = h
            return True
        k.CloseHandle(h)
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)


def run_bot() -> int:
    _setup_logging()
    from . import updater
    updater.cleanup_old()
    if not _single_instance(wait=60 if "--after-update" in sys.argv else 0):
        log.info("the bot is already running")
        return 0
    cfg = botconfig.load()
    token = botconfig.load_token()
    if not token:
        log.error("no Discord bot token saved: open the app, Settings → Discord bot")
        return 2
    if not cfg.get("library_root") or not os.path.isdir(cfg["library_root"]):
        log.error("no music folder set (or it doesn't exist): open the app, Settings → Discord bot")
        return 2
    with open(os.path.join(botconfig.config_dir(), "bot.pid"), "w") as f:
        f.write(str(os.getpid()))

    async def main():
        backoff = 5
        message_content = True
        while True:
            bot = MusicBot(cfg, message_content)
            try:
                await bot.start(token)   # returns when the bot is closed (e.g. restarting after /update)
                return 0
            except discord.PrivilegedIntentsRequired:
                log.warning("Message Content intent is off in the Discord developer portal: pasting plain links "
                            "won't work, use /add or @mention the bot. (Turn it on under Bot → Privileged "
                            "Gateway Intents to paste links directly.)")
                message_content = False
            except discord.LoginFailure:
                log.error("Discord rejected the bot token. Save a new one in the app.")
                return 3
            except Exception:
                log.error("bot stopped: %s", traceback.format_exc())
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 300)
            finally:
                if not bot.is_closed():
                    await bot.close()

    try:
        return asyncio.run(main())
    except KeyboardInterrupt:
        return 0
