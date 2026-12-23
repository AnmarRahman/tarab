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
import sys
import time
import traceback

import discord
from discord import app_commands

from . import botconfig
from . import downloader as dl
from . import jellyfin
from .ops import LibraryBusy
from .service import MusicService, PlaylistRef, Proposal, Removal

log = logging.getLogger("musicbot")
VIEW_TIMEOUT = 24 * 3600
COLOR = 0x1DB954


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
        chunks = [pls[i:i + 25] for i in range(0, len(pls), 25)][:4]
        for n, refs in enumerate(chunks):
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
        self.add_item(self.cancel_btn)
        self._sync()

    def _sync(self):
        """Tick the chosen playlists in the menus (Discord forgets them otherwise) and set the buttons."""
        chosen = {r.key for r in self.prop.playlists}
        for sel, refs in self.menus:
            for opt, ref in zip(sel.options, refs):
                opt.default = ref.key in chosen
        self.add_btn.disabled = not self.prop.playlists and not self.prop.items
        self.clear_btn.disabled = not self.prop.playlists

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.bot.cfg.get("owner_id"):
            await interaction.response.send_message("Only the owner can do that.", ephemeral=True)
            return False
        return True

    def embed(self) -> discord.Embed:
        p = self.prop
        e = discord.Embed(title=p.title[:250], url=p.link.url, color=COLOR,
                          description="\n".join(self.bot.service.describe(p))[:3900])
        target = ", ".join(r.name + (" (new)" if r.path is None else "") for r in p.playlists) or "— library only —"
        e.add_field(name="Playlists" if len(p.playlists) > 1 else "Playlist", value=target[:1000], inline=False)
        if self.result:
            e.add_field(name="Result", value=self.result[:1000], inline=False)
            e.set_footer(text="Done · /undo reverses it" if self.result.startswith("✅") else "Nothing was changed.")
            return e
        e.add_field(name="What happens when you press Add", value=self.bot.service.playlist_effect(p)[:1000],
                    inline=False)
        e.set_footer(text="Nothing has changed yet. You can pick several playlists below.")
        return e

    def _make_select(self, sel: discord.ui.Select, refs: list[PlaylistRef]):
        async def cb(interaction: discord.Interaction):
            here = {r.key for r in refs}      # this menu's choice replaces only its own playlists
            self.prop.playlists = [r for r in self.prop.playlists if r.key not in here] + \
                [refs[int(v)] for v in sel.values]
            self._sync()
            await interaction.response.edit_message(embed=self.embed(), view=self)
        return cb

    async def _clear(self, interaction: discord.Interaction):
        self.prop.playlists = []
        self._sync()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    def _finish(self):
        for c in self.children:
            c.disabled = True
        self.stop()

    async def _new_playlist(self, interaction: discord.Interaction):
        view = self
        suggested = self.bot.service.suggested_playlist_name(self.prop)
        if any(r.path is None for r in self.prop.playlists):
            suggested = ""      # the suggested name is taken by the first new playlist: this is another one

        class NameModal(discord.ui.Modal, title="New playlist"):
            name = discord.ui.TextInput(label="Playlist name", default=suggested[:100] or None,
                                        max_length=100, placeholder="e.g. Gym Mix")

            async def on_submit(self, modal_interaction: discord.Interaction):
                n = str(self.name.value).strip()
                svc = view.bot.service
                exact = [p for p in svc.playlists() if p.name.casefold() == n.casefold()]
                ref = exact[0] if exact else svc.new_playlist_ref(n)
                if n and ref.key not in {r.key for r in view.prop.playlists}:
                    view.prop.playlists.append(ref)
                view._sync()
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
            if p.playlists:
                counts = {r.name.casefold(): r.count for r in self.bot.service.playlists()}
                lines = []
                for r in p.playlists:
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
        self.result = "✖️ Cancelled: nothing was added and the download was thrown away."
        self._finish()
        await interaction.response.edit_message(content="✖️ Cancelled. Nothing was changed and the download "
                                                        "was thrown away.", embed=self.embed(), view=None)

    async def on_timeout(self):
        self.bot.service.cancel(self.prop.id)
        if self.message:
            try:
                await self.message.edit(content="⌛ Expired, nothing was changed. Send the link again.", view=None)
            except discord.HTTPException:
                pass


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
                                             emoji="🎵" if r.source == "YouTube Music" else "▶️"))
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
            tag = "🎵 **YouTube Music**" if r.source == "YouTube Music" else "▶️ YouTube"
            lines.append(f"**{i}.** [{r.title[:80]}]({r.url})" + (f" — {r.artist[:40]}" if r.artist else "") +
                         f"\n   {tag}{extra}")
        e = discord.Embed(title=f"🔍 {self.query[:200]}", description="\n".join(lines)[:3900], color=COLOR)
        e.set_footer(text="🎵 YouTube Music results download with clean title/artist/album tags."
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
        await self.bot.run_add(r.url, self.playlist, status)

    async def _cancel(self, interaction: discord.Interaction):
        self.stop()
        await interaction.response.edit_message(content="✖️ Search cancelled.", embed=self.embed(), view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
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
        link = dl.parse_link(text)
        if not link:
            if "http" in text:
                if self.message_content or (self.user and self.user.mentioned_in(message)):
                    await message.reply("I only take YouTube and YouTube Music links.", mention_author=False)
                return
            query = " ".join(text.split())
            if len(query) >= 2 and not query.startswith(("/", "!")):   # a song name: search for it
                await self.run_search(query, "", message.channel)
            return
        status = await message.reply("⏳ Looking the link up…", mention_author=False)
        await self.run_add(text, link.rest, status)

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

    async def run_add(self, text: str, playlist_name: str, status: discord.Message | discord.WebhookMessage):
        svc = self.service
        loop = asyncio.get_running_loop()
        last = {"t": 0.0, "msg": ""}

        def progress(msg: str):
            now = time.monotonic()
            if msg == last["msg"] or now - last["t"] < 2.5:
                return
            last.update(t=now, msg=msg)
            asyncio.run_coroutine_threadsafe(status.edit(content=f"⏳ {msg}"), loop)

        refs, close, notes = svc.resolve_playlists(playlist_name)
        note = "\n".join(notes)[:1000]
        if self.job_lock.locked():
            await status.edit(content="⏳ Waiting for the previous request to finish…")
        try:
            async with self.job_lock:
                prop = await asyncio.to_thread(svc.prepare, text, refs, progress)
        except dl.DownloadError as e:
            await status.edit(content=f"⚠️ {str(e)[:1800]}")
            return
        except Exception as e:
            log.exception("prepare failed")
            await status.edit(content=f"⚠️ Something went wrong: {type(e).__name__}: {str(e)[:1500]}")
            return
        view = ProposalView(self, prop, close)
        if not prop.playlists:
            sug = svc.suggested_playlist_name(prop)
            ask = "Where should the songs go? Choose one or more playlists below, or press **➕ New playlist**" + \
                  (f" (it suggests “{sug}”)" if sug else "") + ", then press **Add**."
            note = (note + "\n" if note else "") + ask
        await status.edit(content=note or None, embed=view.embed(), view=view)
        view.message = status if isinstance(status, discord.Message) else None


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
            "🎵 This is now the music channel. Type a song name to search for it, or paste a YouTube or YouTube "
            "Music link (a song or a whole playlist, optionally followed by a playlist name). Or use `/search` "
            "and `/add`. Also: `/newplaylist`, "
            "`/remove`, `/playlists`, `/show`, `/scan`, `/undo`, `/update`.")

    @tree.command(name="add", description="Download a YouTube / YouTube Music song or playlist into your library")
    @app_commands.describe(link="YouTube or YouTube Music link", playlist="Playlist to add it to (optional; several: separate with commas)")
    @app_commands.autocomplete(playlist=playlist_autocomplete)
    async def add_cmd(interaction: discord.Interaction, link: str, playlist: str | None = None):
        if await deny(interaction):
            return
        if not dl.parse_link(link):
            return await interaction.response.send_message("That isn't a YouTube or YouTube Music link.",
                                                           ephemeral=True)
        # a normal channel message (an interaction reply can only be edited for 15 minutes)
        await interaction.response.send_message(f"🔗 {link}" + (f"  →  {playlist}" if playlist else ""))
        status = await interaction.channel.send("⏳ Looking the link up…")
        await bot.run_add(link, playlist or "", status)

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
        bot.loop.create_task(bot.follow_scan(jf, status, what))

    @tree.command(name="search", description="Search YouTube Music / YouTube by song name, then pick one to download")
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

    async def existing_playlist_autocomplete(interaction: discord.Interaction, current: str):
        cur = current.strip().casefold()
        return [app_commands.Choice(name=f"{p.name} ({p.count})"[:100], value=p.name[:100])
                for p in bot.service.playlists() if not cur or cur in p.name.casefold()][:25]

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
