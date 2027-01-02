"""events.py — receives state-change events from the game over UDP and dispatches them.

the game fires `send_event(name, **kwargs)` from `server.notify`. we bind a port,
listen, and shove every payload into the asyncio loop as a task. handlers live here.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading

import discord
from discord.ext import commands

from discord_bot.ui import (
    TeamInvitationView,
    allowed_mentions_for,
    create_team_role,
    create_team_thread,
    refresh_register_panel,
)
from discord_bot.ui import BenchPanelView, SwapVoteView
from server import config
from server.db import db
from tournament import seasons
from tournament.match_threads import match_threads
from tournament.registration import Registration


class EventReceiver(threading.Thread):
    """Drains durable SQLite event_outbox rows and listens on UDP as a wake-up doorbell."""

    POLL_INTERVAL_SECONDS = 15.0

    def __init__(self, bot: commands.Bot, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(daemon=True)
        self.bot = bot
        self.loop = loop
        self.running = True
        self.enabled = False
        self._tasks: set = set()
        self._draining = False
        self._in_flight_ids: set[int] = set()
        try:
            self.port = int(config.discord.get("bot_port", 9002))
        except (TypeError, ValueError):
            self.port = 9002
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.sock.bind(("127.0.0.1", self.port))
            self.sock.settimeout(self.POLL_INTERVAL_SECONDS)
            self.enabled = True
        except OSError as e:
            print(f"Discord: could not bind event port {self.port}: {e}")
            try:
                self.sock.close()
            except OSError:
                pass

    def run(self) -> None:
        if not self.enabled:
            return
        # Drain any events queued while the bot was down.
        self._schedule_drain()
        while self.running:
            try:
                data, _ = self.sock.recvfrom(8192)
            except socket.timeout:
                self._schedule_drain()
                continue
            except OSError:
                break
            try:
                payload = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._schedule_drain()
                continue
            name = payload.get("event")
            if name == "__doorbell__":
                self._schedule_drain()
                continue
            handler = HANDLERS.get(name)
            if handler is None:
                continue
            try:
                self.loop.call_soon_threadsafe(self._dispatch, handler, payload, None)
            except RuntimeError:
                break

    def _schedule_drain(self) -> None:
        if not self.running or self._draining:
            return
        try:
            self.loop.call_soon_threadsafe(self._start_drain)
        except RuntimeError:
            pass

    def _start_drain(self) -> None:
        if self._draining:
            return
        self._draining = True
        task = self.loop.create_task(self._drain_outbox())
        self._tasks.add(task)
        task.add_done_callback(self._on_done)

    async def _drain_outbox(self) -> None:
        try:
            rows = await asyncio.to_thread(db.pending_events, 50)
            for row in rows:
                eid = row["id"]
                if eid in self._in_flight_ids:
                    continue
                handler = HANDLERS.get(row["event"])
                if handler is None:
                    await asyncio.to_thread(db.mark_event_processed, eid)
                    continue
                self._in_flight_ids.add(eid)
                self._dispatch(handler, row["payload"], eid)
        except Exception as exc:
            print(f"Discord: outbox drain failed: {exc}")
        finally:
            self._draining = False

    def _dispatch(self, handler, payload: dict, outbox_id: int | None = None) -> None:
        async def _runner() -> None:
            try:
                await handler(self.bot, payload)
            except Exception as exc:
                if outbox_id is not None:
                    await asyncio.to_thread(db.mark_event_failed, outbox_id, str(exc))
                raise
            else:
                if outbox_id is not None:
                    await asyncio.to_thread(db.mark_event_processed, outbox_id)
            finally:
                if outbox_id is not None:
                    self._in_flight_ids.discard(outbox_id)

        try:
            task = self.loop.create_task(_runner())
        except RuntimeError:
            if outbox_id is not None:
                self._in_flight_ids.discard(outbox_id)
            return
        self._tasks.add(task)
        task.add_done_callback(self._on_done)

    def _on_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            print(f"Discord: event handler failed: {exc}")

    def shutdown(self) -> None:
        if not self.running:
            return
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


# ---- shared cleanups ----


async def _delete_thread(bot: commands.Bot, thread_id: int) -> None:
    """deletes one thread by id, silent on any failure."""
    if not thread_id:
        return
    try:
        thread = bot.get_channel(thread_id) or await bot.fetch_channel(thread_id)
        await thread.delete()
    except Exception:
        pass


def _find_role(bot: commands.Bot, role_id: int):
    """finds a role by id across the bot's guilds, or returns None."""
    if not role_id:
        return None
    for guild in bot.guilds:
        role = guild.get_role(role_id)
        if role is not None:
            return role
    return None


async def _delete_role(bot: commands.Bot, role_id: int) -> None:
    """deletes a role by id, silent on any failure."""
    role = _find_role(bot, role_id)
    if role is None:
        return
    try:
        await role.delete()
    except discord.HTTPException:
        pass


async def cleanup_expired_team(bot: commands.Bot, team, season) -> None:
    """removes a team's discord traces: participant role, team role, thread."""
    channel = None
    if team.thread_id:
        try:
            channel = bot.get_channel(team.thread_id) or await bot.fetch_channel(team.thread_id)
        except discord.HTTPException:
            channel = None

    guild = getattr(channel, "guild", None) if channel else None
    if guild is None and bot.guilds:
        guild = bot.guilds[0]

    if season is not None and season.participant_role_id and guild is not None:
        role = guild.get_role(season.participant_role_id)
        if role is not None:
            for member in team.members:
                try:
                    user = guild.get_member(int(member.discord_id))
                except (TypeError, ValueError):
                    continue
                if user and role in user.roles:
                    try:
                        await user.remove_roles(role)
                    except discord.HTTPException:
                        pass

    if team.role_id and guild is not None:
        team_role = guild.get_role(team.role_id)
        if team_role:
            try:
                await team_role.delete()
            except discord.HTTPException:
                pass

    if channel is not None:
        try:
            await channel.delete()
        except discord.HTTPException:
            pass


async def cleanup_expired_teams(bot: commands.Bot, season_id: str) -> list:
    """expires every team past its deadline, cleans up, promotes waitlist."""
    registration = Registration(season_id=season_id)
    season = seasons.get_season(season_id)
    removed = []
    for candidate in registration.expired_teams():
        team = registration.expire_team(candidate.id)
        if team is None:
            continue
        try:
            await cleanup_expired_team(bot, team, season)
        except Exception:
            pass
        removed.append(team)
        try:
            await promote_waitlist_one(bot, season_id)
        except Exception:
            pass
    return removed


async def cleanup_season(bot: commands.Bot, season_id: str) -> None:
    """deletes every discord trace of a season: roles, threads, match threads."""
    try:
        season = seasons.get_season(season_id)
    except Exception:
        season = None
    if season:
        await _delete_role(bot, season.participant_role_id)

    try:
        from tournament.brackets import Brackets
        gs = Brackets(season_id=season_id).read_gs()
        for group in gs.groups.values():
            await _delete_role(bot, group.role_id)
    except Exception:
        pass

    try:
        registration = Registration(season_id=season_id).read()
    except Exception:
        registration = None
    if registration:
        for team in registration.teams.values():
            await _delete_thread(bot, team.thread_id)
            await _delete_role(bot, team.role_id)

    for tid in match_threads.get(season_id).values():
        await _delete_thread(bot, tid)
    match_threads.clear()


# ---- waitlist ----


async def announce_waitlist_promotion(bot: commands.Bot, season_id: str, info: dict) -> None:
    """sets up discord presence for a team that just left the waitlist."""
    team_id = info.get("team_id")
    captain_id = info.get("captain_discord_id")
    if not team_id or not captain_id:
        return

    registration = Registration(season_id=season_id)
    team = registration.get_team(team_id)
    if not team:
        return

    season = seasons.get_season(season_id)
    if not season:
        return

    guild = None
    captain = None
    for g in bot.guilds:
        member = g.get_member(int(captain_id))
        if member:
            guild = g
            captain = member
            break
    if guild is None or captain is None:
        return

    if season.participant_role_id:
        participant = guild.get_role(season.participant_role_id)
        if participant:
            try:
                await captain.add_roles(participant)
            except discord.HTTPException:
                pass

    member_ids = []
    for m in team.members:
        try:
            member_ids.append(int(m.discord_id))
        except (TypeError, ValueError):
            pass
    team_role_id = await create_team_role(guild, team_id, member_ids)
    if team_role_id:
        registration.set_role(team_id, team_role_id)

    channel_id, _ = seasons.get_panel()
    if not channel_id:
        return
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    except Exception:
        return

    invited_users = []
    for m in team.members:
        if m.discord_id == str(captain_id):
            continue
        member = guild.get_member(int(m.discord_id))
        if member:
            invited_users.append(member)

    thread = await create_team_thread(
        channel, team_id, season_id, captain, invited_users
    )
    if thread is None:
        return
    registration.set_thread(team_id, thread.id)

    invite_text = (
        f"{' '.join(u.mention for u in invited_users) or 'Welcome'}, "
        f"your team **{team_id}** was moved from the waitlist into the tournament. "
        f"Please accept the invitation."
    )
    view = TeamInvitationView(team_id=team_id, invite_text=invite_text, season_id=season_id)
    try:
        message = await thread.send(
            view=view,
            allowed_mentions=allowed_mentions_for(captain, *invited_users),
        )
        registration.set_invitation_message(team_id, message.id)
    except Exception:
        pass

    await refresh_register_panel(bot)


async def promote_waitlist_one(bot: commands.Bot, season_id: str) -> None:
    """promotes one waitlisted team and announces it."""
    try:
        promoted = Registration(season_id=season_id).promote_from_waitlist(slots=1)
    except Exception as e:
        print(f"Discord: waitlist promotion failed: {e}")
        return
    for info in promoted:
        try:
            await announce_waitlist_promotion(bot, season_id, info)
        except Exception as e:
            print(f"Discord: could not announce waitlist promotion: {e}")


# ---- thread content ----


def _match_header(payload_match: dict) -> str:
    """first message body of a match thread. group matches show standings, knockout show the round."""
    stage = payload_match.get("stage")
    team1 = payload_match.get("team1") or "TBD"
    team2 = payload_match.get("team2") or "TBD"

    if stage == "group":
        group = payload_match.get("group_id") or ""
        standings = payload_match.get("standings") or {}
        lines = []
        for name in (team1, team2):
            s = standings.get(name)
            if s:
                lines.append(
                    f"{name} · {s['wins']}W-{s.get('losses', s.get('loses', 0))}L · {s['points']} pts · "
                    f"{'+' if s['diff'] >= 0 else ''}{s['diff']} diff"
                )
            else:
                lines.append(f"{name} · no standing")
        header = f"**Group {group}**\n" if group else ""
        return header + "Standings:\n" + "\n".join(lines)

    label = payload_match.get("round_label")
    deadline = int(payload_match.get("deadline_at") or 0)
    dl_txt = f"\nDeadline: <t:{deadline}:R> (<t:{deadline}:f>)" if deadline else ""
    if label:
        return f"**{team1} vs {team2}** — {label}\nCoordinate your match timings here.{dl_txt}"
    return f"**{team1} vs {team2}**\nCoordinate your match timings here.{dl_txt}"


# ---- handlers ----

def _ready_panel_content(match_key: str, snapshot: dict) -> str:
    teams = snapshot.get("teams") or {}
    names = list(teams.keys())
    title = " vs ".join(names) if names else match_key
    lines = [f"**Ready panel — {title}**", ""]

    for team_name, info in teams.items():
        marks = "  ".join(
            f"<@{m['discord_id']}> {'✓' if m['ready'] else '✗'}"
            for m in info["members"]
        )
        lines.append(f"**{team_name}** {info['ready']}/{info['size']} — {marks}")

    lines.append("")
    total_ready = snapshot.get("total_ready", 0)
    min_total = snapshot.get("min_total", 0)

    if snapshot.get("min_met"):
        lines.append(f"Min met ({total_ready} ready, min {min_total}) — starting.")
    elif not snapshot.get("floor_met"):
        lines.append(f"{total_ready}/{min_total} ready · need ≥1 from each side.")
    else:
        lines.append(
            f"{total_ready}/{min_total} ready · "
            f"{min_total - total_ready} more for auto-start."
        )

    return "\n".join(lines)[:2000]


async def _finalize_ready_panel(
    bot: commands.Bot,
    channel_id: int,
    message_id: int,
    status: str,
    content: str | None = None,
) -> None:
    try:
        channel = bot.get_channel(int(channel_id)) or await bot.fetch_channel(int(channel_id))
        message = await channel.fetch_message(int(message_id))
        # content lets the caller redraw the final snapshot instead of appending
        # a status line to the stale body from the previous /ready.
        base = content if content is not None else (message.content or "")
        await message.edit(content=f"{base}\n\n*{status}*", view=None)
    except Exception:
        pass


async def on_team_verified(bot: commands.Bot, payload: dict) -> None:
    """refreshes the panel and the invitation view after a member verifies."""
    season_id = str(payload.get("season_id") or "")
    team_id = str(payload.get("team_id") or "")
    if not int(season_id or "0") or not team_id:
        return

    await refresh_register_panel(bot)

    try:
        registration = Registration(season_id=season_id)
        team = registration.get_team(team_id)
    except Exception:
        return
    if not team or not team.thread_id:
        return

    try:
        thread = bot.get_channel(team.thread_id) or await bot.fetch_channel(team.thread_id)
    except Exception:
        thread = None
    if thread is None:
        return

    view = TeamInvitationView(team_id=team_id, season_id=season_id)

    if team.invitation_message_id:
        try:
            message = await thread.fetch_message(team.invitation_message_id)
            await message.edit(
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            pass
    else:
        try:
            message = await thread.send(
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            registration.set_invitation_message(team_id, message.id)
        except Exception:
            pass


# serializes thread creation so a boot reconcile can't race an incoming round payload.
_thread_lock = asyncio.Lock()


async def _locked_round_started(bot: commands.Bot, payload: dict) -> None:
    async with _thread_lock:
        await on_round_started(bot, payload)


async def on_round_started(bot: commands.Bot, payload: dict) -> None:
    """creates or refreshes match threads, and pings each team in their own thread."""
    season_id = str(payload.get("season_id") or "")
    if not int(season_id or "0"):
        return

    matches = payload.get("matches") or []
    existing = match_threads.get(season_id)

    # drop threads whose match is no longer live for this season.
    try:
        from tournament.brackets import Brackets
        live = set(Brackets(season_id=season_id).list_matches(include_pending=True).keys())
    except Exception:
        live = None
    if live is not None:
        for key in list(existing.keys()):
            if key not in live:
                await _delete_thread(bot, existing.pop(key))

    if not matches:
        match_threads.set(season_id, existing)
        return

    try:
        channel_id = int(config.discord.get("brackets_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        match_threads.set(season_id, existing)
        return

    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    except Exception:
        match_threads.set(season_id, existing)
        return

    registration = Registration(season_id=season_id).read()
    created_keys: set[str] = set()

    for match in matches:
        key = str(match.get("key") or "")
        team1_name = match.get("team1") or "TBD"
        team2_name = match.get("team2") or "TBD"
        if not key or team1_name == "TBD" or team2_name == "TBD":
            continue
        if key in existing:
            continue

        member_ids: list[int] = []
        role_ids: list[int] = []
        for tname in (team1_name, team2_name):
            team = registration.teams.get(tname)
            if not team:
                continue
            if team.role_id:
                role_ids.append(int(team.role_id))
            for m in team.members:
                try:
                    member_ids.append(int(m.discord_id))
                except (TypeError, ValueError):
                    pass

        try:
            thread = await channel.create_thread(
                name=f"{team1_name} vs {team2_name}"[:95],
                type=discord.ChannelType.private_thread,
                invitable=False,
                auto_archive_duration=1440,
            )
        except Exception as e:
            print(f"Discord: could not create match thread: {e}")
            continue

        for mid in member_ids:
            try:
                await thread.add_user(discord.Object(id=mid))
            except Exception:
                pass

        pings = " ".join(f"<@&{rid}>" for rid in role_ids)
        header = f"{pings}\n" if pings else ""
        try:
            await thread.send(
                f"{header}{_match_header(match)}",
                allowed_mentions=discord.AllowedMentions(
                    roles=[discord.Object(id=rid) for rid in role_ids],
                    users=False, everyone=False,
                ),
            )
        except Exception:
            pass

        existing[key] = thread.id
        created_keys.add(key)

    match_threads.set(season_id, existing)

    # ping each team in their own thread about the matches that were just announced.
    if not created_keys:
        return

    # post one grouped Winners / Losers summary to the brackets channel
    groups: dict[str, list[str]] = {}
    deadline_ts = 0
    for match in matches:
        if str(match.get("key") or "") not in created_keys:
            continue
        bracket = match.get("bracket") or ("group" if match.get("stage") == "group" else "main")
        section = {
            "winners": "Winners Bracket",
            "losers": "Losers Bracket",
            "grand-final": "Grand Final",
            "group": "Group Stage",
        }.get(bracket, "Main Stage")
        lbl = match.get("round_label") or f"Group {match.get('group_id', '')}".strip()
        groups.setdefault(section, []).append(
            f"- {match.get('team1')} vs {match.get('team2')}" + (f" ({lbl})" if lbl else "")
        )
        if not deadline_ts and match.get("deadline_at"):
            deadline_ts = int(match["deadline_at"])

    if groups:
        summary = [f"**Season {season_id} — New Matches**"]
        if deadline_ts:
            summary.append(f"Deadline: <t:{deadline_ts}:R> (<t:{deadline_ts}:f>)")
        for sec_name in ("Winners Bracket", "Losers Bracket", "Grand Final", "Main Stage", "Group Stage"):
            items = groups.get(sec_name)
            if items:
                summary.append(f"\n**{sec_name}**\n" + "\n".join(items))
        try:
            await channel.send(
                "\n".join(summary)[:2000],
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:
            pass

    team_matches: dict[str, list[tuple[dict, int]]] = {}
    for match in matches:
        key = str(match.get("key") or "")
        if key not in created_keys:
            continue
        tid = existing.get(key)
        if not tid:
            continue
        for tname in (match.get("team1"), match.get("team2")):
            if tname and tname != "TBD":
                team_matches.setdefault(tname, []).append((match, tid))

    for team_name, entries in team_matches.items():
        team = registration.teams.get(team_name)
        if not team or not team.thread_id:
            continue
        try:
            team_thread = (
                bot.get_channel(team.thread_id)
                or await bot.fetch_channel(team.thread_id)
            )
        except Exception:
            continue
        if team_thread is None:
            continue

        lines = []
        for match, match_thread_id in entries:
            opponent = (
                match.get("team2") if match.get("team1") == team_name
                else match.get("team1")
            )
            label = match.get("round_label") or ""
            if label:
                lines.append(f"**{label}** — vs **{opponent}** <#{match_thread_id}>")
            else:
                lines.append(f"vs **{opponent}** <#{match_thread_id}>")

        body = "Your team has a match:\n" + "\n".join(lines)
        content = f"<@&{team.role_id}> {body}" if team.role_id else body
        mentions = discord.AllowedMentions(
            roles=[discord.Object(id=team.role_id)] if team.role_id else [],
            users=False, everyone=False,
        )
        try:
            await team_thread.send(content, allowed_mentions=mentions)
        except Exception:
            pass


async def reconcile_match_threads(bot: commands.Bot) -> None:
    """rebuilds match threads from disk. the game only announces a round once, so
    a bot restart would otherwise leave a live round without any threads."""
    season_id = str(seasons.active_season)
    if not int(season_id):
        return
    try:
        from tournament.brackets import Brackets

        matches = Brackets(season_id=season_id).round_payload()
    except Exception:
        return
    async with _thread_lock:
        await on_round_started(bot, {"season_id": season_id, "matches": matches})


async def on_match_ended(bot: commands.Bot, payload: dict) -> None:
    """a single match finished. close its thread."""
    season_id = str(payload.get("season_id") or "")
    key = str(payload.get("key") or "")
    if not season_id or not key:
        return

    tid = match_threads.remove(season_id, key)
    if tid is None:
        return

    await _delete_thread(bot, tid)


async def on_tournament_completed(bot: commands.Bot, payload: dict) -> None:
    """the bracket is over. clean up the season's roles and threads, refresh the panel."""
    season_id = str(payload.get("season_id") or "")
    if not season_id:
        return
    await cleanup_season(bot, season_id)
    await refresh_register_panel(bot)
    from tournament.panels import ready_panels

    ready_panels.clear_season(season_id)


async def on_match_announcement(bot: commands.Bot, payload: dict) -> None:
    """a match is going live. post the announcement via the bot publisher."""
    from tournament.publisher import Publisher

    season_id = str(payload.get("season_id") or "")
    role_id = int(payload.get("participant_role_id") or 0)
    team1 = str(payload.get("team1") or "")
    team2 = str(payload.get("team2") or "")
    label = str(payload.get("round_label") or "")
    if not season_id or not team1 or not team2:
        return

    prefix = f"**{label}** — " if label else ""
    message = f"<@&{role_id}> {prefix}**{team1}** vs **{team2}** is live now in the server!"
    publisher = Publisher(season_id)
    try:
        await asyncio.to_thread(
            publisher.send, "announcements", "match-announcement", None, message
        )
    except Exception as e:
        print(f"Discord: match announcement failed: {e}")


async def _update_match_thread_card(
    bot: commands.Bot,
    season_id: str,
    match_key: str,
    state: str,
    snapshot: dict,
) -> None:
    """Maintains one live Components v2 status card inside the match's private thread."""
    from discord_bot.publisher import publish_message

    threads = match_threads.get(season_id)
    thread_id = int(threads.get(match_key) or 0)
    if not thread_id:
        return

    teams = snapshot.get("teams") or {}
    lines = []
    for tname, info in teams.items():
        if isinstance(info, dict):
            ready = info.get("ready") or []
            total = info.get("total") or 0
            mark = "Ready" if len(ready) >= max(1, total - 1) else f"{len(ready)}/{total} ready"
            lines.append(f"**{tname}** — `{mark}`")
        else:
            lines.append(f"**{tname}** — `{info}`")
    if not lines:
        lines.append(_ready_panel_content(match_key, snapshot)[:1500])

    if state == "started":
        title = "MATCH LIVE"
        color = discord.Color.from_rgb(46, 230, 166)
    else:
        title = "READY CHECK"
        color = discord.Color.from_rgb(34, 200, 240)

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.TextDisplay(f"### {title} · `{match_key}`"),
            discord.ui.Separator(),
            discord.ui.TextDisplay("\n".join(lines)),
            accent_color=color,
        )
    )
    try:
        await publish_message(
            bot,
            season_id,
            "match_card",
            match_key,
            thread_id,
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        pass

async def on_ready_panel(bot: commands.Bot, payload: dict) -> None:
    from tournament import posts
    from tournament.panels import ready_panels, bench_panels
    from discord_bot.ui import ReadyPanelView

    season_id = str(payload.get("season_id") or "")
    match_key = str(payload.get("match_key") or "")
    state = payload.get("state") or "waiting"
    snapshot = payload.get("snapshot") or {}
    if not season_id or not match_key:
        return

    if state == "started":
        await _update_match_thread_card(bot, season_id, match_key, state, snapshot)
        entry = ready_panels.get(season_id, match_key)
        if entry:
            content = _ready_panel_content(match_key, snapshot) if snapshot else None
            await _finalize_ready_panel(
                bot,
                entry["channel_id"],
                entry["message_id"],
                "Match started.",
                content,
            )
            ready_panels.remove(season_id, match_key)

        for bkey, bteam, bentry in list(bench_panels.items(season_id)):
            if bkey != match_key:
                continue
            try:
                ch = bot.get_channel(bentry["channel_id"]) or \
                    await bot.fetch_channel(bentry["channel_id"])
                msg = await ch.fetch_message(bentry["message_id"])
                await msg.edit(content=f"{msg.content}\n\n*Match started.*", view=None)
            except Exception:
                pass
            bench_panels.remove(season_id, bkey, bteam)
        return

    if not snapshot:
        return

    total_ready = int(snapshot.get("total_ready") or 0)
    entry = ready_panels.get(season_id, match_key)
    await _update_match_thread_card(bot, season_id, match_key, state, snapshot)

    # panel only exists from the 2nd /ready onwards.
    if total_ready < 2 and not entry:
        return

    channel_id = posts.staff_channel_id()
    if not channel_id:
        return

    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    except Exception:
        return
    if channel is None:
        return

    content = _ready_panel_content(match_key, snapshot)
    can_force = bool(snapshot.get("floor_met"))
    view = ReadyPanelView(season_id, match_key, can_force=can_force)

    if entry and entry.get("channel_id") == channel_id:
        try:
            message = await channel.fetch_message(int(entry["message_id"]))
            await message.edit(content=content, view=view)
            ready_panels.update_can_force(season_id, match_key, can_force)
            return
        except Exception:
            ready_panels.remove(season_id, match_key)

    try:
        message = await channel.send(content, view=view)
    except Exception:
        return
    ready_panels.set(season_id, match_key, message.id, channel_id, can_force)

async def on_bench_activation(bot: commands.Bot, payload: dict) -> None:
    from tournament.panels import bench_panels

    season_id = str(payload.get("season_id") or "")
    match_key = str(payload.get("match_key") or "")
    team = str(payload.get("team") or "")
    out_discord = str(payload.get("out_discord_id") or "")
    in_discord = str(payload.get("in_discord_id") or "")
    team_thread_id = int(payload.get("team_thread_id") or 0)
    if not (season_id and match_key and team and out_discord and in_discord and team_thread_id):
        return

    try:
        thread = bot.get_channel(team_thread_id) or await bot.fetch_channel(team_thread_id)
    except Exception:
        return
    if thread is None:
        return

    content = (
        f"**Substitution request**\n\n"
        f"<@{out_discord}> — your captain wants <@{in_discord}> to stand in for you this match.\n"
        f"Click below. If you don't answer within 6 hours, the substitution goes through.\n"
        f"Once replaced, you're eligible to be activated as a stand-in if another main can't make it."
    )
    view = BenchPanelView(season_id, match_key, team, out_discord)
    try:
        message = await thread.send(
            content,
            view=view,
            allowed_mentions=discord.AllowedMentions(
                users=[discord.Object(id=int(out_discord))],
                roles=False, everyone=False,
            ),
        )
    except Exception:
        return
    bench_panels.set(season_id, match_key, team, message.id, team_thread_id, out_discord)


async def on_bench_activated(bot: commands.Bot, payload: dict) -> None:
    """posts a settled substitution to the match thread so both teams can see it."""
    from tournament.match_threads import match_threads

    season_id = str(payload.get("season_id") or "")
    match_key = str(payload.get("match_key") or "")
    out_discord = str(payload.get("out_discord_id") or "")
    in_discord = str(payload.get("in_discord_id") or "")
    forced = bool(payload.get("forced"))
    if not (season_id and match_key and out_discord and in_discord):
        return

    thread_id = match_threads.get(season_id).get(match_key, 0)
    if not thread_id:
        return
    try:
        thread = bot.get_channel(thread_id) or await bot.fetch_channel(thread_id)
    except Exception:
        return
    if thread is None:
        return

    prefix = "Staff-forced substitution. " if forced else ""
    content = (
        f"{prefix}<@{in_discord}> is standing in for <@{out_discord}> this match. "
        f"<@{out_discord}> is now eligible to be activated as a stand-in if another main can't make it."
    )
    try:
        await thread.send(
            content,
            allowed_mentions=discord.AllowedMentions(
                users=[discord.Object(id=int(in_discord)), discord.Object(id=int(out_discord))],
                roles=False, everyone=False,
            ),
        )
    except Exception:
        return


async def on_swap_vote_opened(bot: commands.Bot, payload: dict) -> None:
    from tournament.votes import Votes

    season_id = str(payload.get("season_id") or "")
    vote_id = str(payload.get("vote_id") or "")
    if not (season_id and vote_id):
        return

    vote = Votes(season_id).get(vote_id)
    if not vote:
        return

    try:
        channel_id = int(config.discord.get("brackets_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        return

    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    except Exception:
        return
    if channel is None:
        return

    content = (
        f"**Roster change vote — Season {season_id}**\n\n"
        f"Team **{vote.team_id}** is asking to replace <@{vote.out_discord_id}> "
        f"with <@{vote.in_discord_id}> for the rest of the season.\n"
        f"Reason: {vote.reason or 'none given.'}\n\n"
        f"Any registered player in this season except {vote.team_id} can vote. "
        f"Closes <t:{int(vote.closes_at)}:R>. Most votes wins, a tie fails."
    )
    view = SwapVoteView(season_id, vote_id, vote.team_id)
    try:
        message = await channel.send(content, view=view)
    except Exception:
        return
    Votes(season_id).set_message(vote_id, message.id, channel_id)


async def on_swap_vote_closed(bot: commands.Bot, payload: dict) -> None:
    from tournament.votes import Votes
    from tournament.registration import Registration

    season_id = str(payload.get("season_id") or "")
    vote_id = str(payload.get("vote_id") or "")
    outcome = str(payload.get("outcome") or "")
    if not (season_id and vote_id and outcome):
        return

    votes_store = Votes(season_id)
    vote = votes_store.get(vote_id)
    if not vote:
        return

    yes = sum(1 for v in vote.votes.values() if v == "yes")
    no = sum(1 for v in vote.votes.values() if v == "no")

    if outcome == "PASSED":
        Registration(season_id).swap_member(
            vote.team_id, vote.out_discord_id, vote.in_discord_id, vote.in_account_id
        )

    try:
        channel = bot.get_channel(vote.channel_id) or await bot.fetch_channel(vote.channel_id)
    except Exception:
        channel = None
    if channel is None:
        return

    try:
        message = await channel.fetch_message(vote.message_id)
    except Exception:
        return

    if outcome == "PASSED":
        footer = (
            f"**Passed.** {vote.team_id} — <@{vote.out_discord_id}> out, "
            f"<@{vote.in_discord_id}> in. {yes} approve, {no} reject.\n"
            f"The new member's device is captured on their first /ready in-game."
        )
    else:
        footer = (
            f"**Failed.** {vote.team_id} — roster unchanged. "
            f"{yes} approve, {no} reject."
        )
    try:
        await message.edit(content=f"{message.content}\n\n{footer}", view=None)
    except Exception:
        pass

async def on_deadline_walkover(bot: commands.Bot, payload: dict) -> None:
    """announces an automated walkover when one team checked in and the other missed deadline."""
    winner = payload.get("winner") or ""
    loser = payload.get("loser") or ""
    key = payload.get("key") or ""
    if not winner or not loser:
        return
    try:
        channel_id = int(config.discord.get("brackets_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        return
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        await channel.send(
            f"**Walkover (`{key}`):** **{loser}** did not check in before the deadline. **{winner}** advances.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        pass


async def on_deadline_warning(bot: commands.Bot, payload: dict) -> None:
    """posts a 6h warning inside the match thread before deadline expires."""
    season_id = str(payload.get("season_id") or "")
    key = str(payload.get("key") or "")
    deadline_at = int(payload.get("deadline_at") or 0)
    t1 = payload.get("team1") or ""
    t2 = payload.get("team2") or ""
    if not season_id or not key:
        return
    tid = match_threads.get(season_id).get(key)
    if not tid:
        return
    role_ids: list[int] = []
    try:
        teams = Registration(season_id).read().teams
        for name in (t1, t2):
            team = teams.get(name)
            if team and team.role_id:
                role_ids.append(int(team.role_id))
    except Exception:
        pass
    pings = " ".join(f"<@&{rid}>" for rid in role_ids)
    header = f"{pings}\n" if pings else ""
    when = f"<t:{deadline_at}:R> (<t:{deadline_at}:f>)" if deadline_at else "soon"
    try:
        thread = bot.get_channel(tid) or await bot.fetch_channel(tid)
        await thread.send(
            f"{header}Reminder: this match deadline is {when}. "
            f"Run `/ready` before it expires to avoid a walkover.",
            allowed_mentions=discord.AllowedMentions(
                roles=[discord.Object(id=rid) for rid in role_ids],
                users=False,
                everyone=False,
            ),
        )
    except Exception:
        pass


async def on_deadline_noshow(bot: commands.Bot, payload: dict) -> None:
    """pings staff when neither team checked in before the round deadline."""
    key = payload.get("key") or ""
    t1 = payload.get("team1") or ""
    t2 = payload.get("team2") or ""
    try:
        channel_id = int(config.discord.get("staff_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        return
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        await channel.send(
            f"**Double no-show (`{key}`):** **{t1}** vs **{t2}** missed the round deadline with neither team ready. Staff decision needed.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception:
        pass


async def on_team_created(bot: commands.Bot, payload: dict) -> None:
    """creates a team thread and roles when a team is registered via the web API."""
    from discord_bot.ui import create_team_role, create_team_thread, participant_role

    season_id = str(payload.get("season_id") or "")
    team_id = str(payload.get("team_id") or "")
    if not season_id or not team_id:
        return
    reg = Registration(season_id)
    team = reg.get_team(team_id)
    if not team or team.thread_id:
        return
    panel_channel_id, _ = seasons.get_panel()
    try:
        channel_id = int(panel_channel_id or config.discord.get("brackets_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        return
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        guild = getattr(channel, "guild", None)
        captain_id = int(team.captain) if str(team.captain).isdigit() else 0
        captain = discord.Object(id=captain_id) if captain_id else None
        member_ids = [int(m.discord_id) for m in team.members if str(m.discord_id).isdigit()]
        invited = [discord.Object(id=mid) for mid in member_ids if mid != captain_id]

        if guild and not team.role_id:
            role_id = await create_team_role(guild, team_id, member_ids)
            if role_id:
                reg.set_role(team_id, role_id)
            p_role = participant_role(guild, season_id)
            if p_role:
                for mid in member_ids:
                    try:
                        member = guild.get_member(mid) or await guild.fetch_member(mid)
                        if member:
                            await member.add_roles(p_role)
                    except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                        pass

        thread = await create_team_thread(channel, team_id, season_id, captain, invited)
        if thread is None:
            return
        reg.set_thread(team_id, thread.id)
        if len(team.mains) > 1:
            msg = await thread.send(
                view=TeamInvitationView(season_id=season_id, team_id=team_id),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            reg.set_invitation_message(team_id, msg.id)
    except Exception:
        pass


async def on_team_dissolved(bot: commands.Bot, payload: dict) -> None:
    """cleans up team thread and role when a team is dissolved via the web API."""
    tid = int(payload.get("thread_id") or 0)
    rid = int(payload.get("role_id") or 0)
    if tid:
        await _delete_thread(bot, tid)
    if rid and bot.guilds:
        try:
            role = bot.guilds[0].get_role(rid)
            if role:
                await role.delete(reason="Team dissolved")
        except Exception:
            pass


async def _on_member_removed(bot: commands.Bot, payload: dict, reason: str) -> None:
    season_id = str(payload.get("season_id") or "")
    team_id = str(payload.get("team_id") or "")
    did = str(payload.get("discord_id") or "")
    if not season_id or not team_id or not did.isdigit():
        return
    team = Registration(season_id).get_team(team_id)
    if not team:
        return
    if team.thread_id:
        try:
            thread = bot.get_channel(team.thread_id) or await bot.fetch_channel(team.thread_id)
            await thread.remove_user(discord.Object(id=int(did)))
            await thread.send(f"<@{did}> {reason}.", allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            pass
    if team.role_id and bot.guilds:
        try:
            member = bot.guilds[0].get_member(int(did))
            role = bot.guilds[0].get_role(team.role_id)
            if member and role:
                await member.remove_roles(role)
        except Exception:
            pass


async def on_member_left(bot: commands.Bot, payload: dict) -> None:
    await _on_member_removed(bot, payload, "left the team")


async def on_member_kicked(bot: commands.Bot, payload: dict) -> None:
    await _on_member_removed(bot, payload, "was removed by the captain")


async def on_uuid_flagged(bot: commands.Bot, payload: dict) -> None:
    """notifies staff when a player's device uuid is flagged or blocked on /ready."""
    try:
        channel_id = int(config.discord.get("staff_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        return
    did = payload.get("discord_id") or ""
    aid = payload.get("account_id") or ""
    team = payload.get("team_name") or ""
    match_key = payload.get("match_key") or ""
    old_uuid = payload.get("old_uuid") or ""
    new_uuid = payload.get("new_uuid") or ""
    count = payload.get("count", 0)
    blocked = bool(payload.get("blocked", False))
    state = "BLOCKED" if blocked else "FLAGGED (48h grace)"
    msg = (
        f"**UUID {state}** — <@{did}> (`{aid}`, team `{team}`, match `{match_key}`)\n"
        f"Change #{count}: `{old_uuid}` -> `{new_uuid}`\n"
        f"Use `/tournament uuid-accept` or `/tournament uuid-reject`."
    )
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        await channel.send(msg, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        pass


_TIER_ROLE_NAMES = {"S": "Tier S", "A": "Tier A", "B": "Tier B", "C": "Tier C", "D": "Tier D"}


async def _sync_tier_role(bot: commands.Bot, account_id: str, new_tier: str) -> None:
    if not config.read().get("tiers", {}).get("role_sync", False):
        return
    if not bot.guilds:
        return
    from tournament.link import link

    did = link.discord_of(account_id)
    if not did or not str(did).isdigit():
        return
    target_name = _TIER_ROLE_NAMES.get(new_tier)
    guild = bot.guilds[0]
    try:
        member = guild.get_member(int(did)) or await guild.fetch_member(int(did))
    except (discord.NotFound, discord.HTTPException):
        return
    try:
        to_remove = [r for r in member.roles if r.name in _TIER_ROLE_NAMES.values() and r.name != target_name]
        if to_remove:
            await member.remove_roles(*to_remove, reason="Cardinal tier sync")
        if target_name:
            role = discord.utils.get(guild.roles, name=target_name)
            if role is None:
                role = await guild.create_role(name=target_name, mentionable=False, reason="Cardinal tier sync")
            if role not in member.roles:
                await member.add_roles(role, reason="Cardinal tier sync")
    except (discord.Forbidden, discord.HTTPException):
        pass


async def on_tier_update(bot: commands.Bot, payload: dict) -> None:
    """syncs tier Discord role and posts a highlight card for calibration/promo/demotion."""
    aid = str(payload.get("account_id") or "")
    new_tier = str(payload.get("new_tier") or "")
    old_tier = str(payload.get("old_tier") or "")
    kind = str(payload.get("kind") or "promoted")
    name = str(payload.get("name") or aid)
    rating = int(float(payload.get("rating") or 0))
    archetype = str(payload.get("archetype") or "")
    season_id = str(payload.get("season_id") or "")

    if aid and new_tier:
        await _sync_tier_role(bot, aid, new_tier)

    try:
        channel_id = int(config.discord.get("highlights_channel_id", 0))
    except (TypeError, ValueError):
        channel_id = 0
    if not channel_id:
        return

    clean = "".join(ch for ch in name if not ("\ue000" <= ch <= "\uf8ff")).strip() or name
    if kind == "calibrated":
        title = f"Calibrated into Tier [{new_tier}]"
        color = discord.Color.from_rgb(34, 200, 240)
    elif kind == "promoted":
        title = f"Promoted [{old_tier}] → [{new_tier}]"
        color = discord.Color.from_rgb(46, 230, 166)
    else:
        title = f"Moved [{old_tier}] → [{new_tier}]"
        color = discord.Color.from_rgb(255, 107, 134)

    body = f"**{clean}** · Rating `{rating}`"
    if archetype:
        body += f" · *{archetype}*"
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.TextDisplay(f"### {title}\n-# Tier Season {season_id}"),
            discord.ui.Separator(),
            discord.ui.TextDisplay(body),
            accent_color=color,
        )
    )
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        pass


async def on_publish_post(bot: commands.Bot, payload: dict) -> None:
    """Publishes or edits a bot-native tournament post/image from event_outbox."""
    from pathlib import Path
    from discord_bot.publisher import publish_message

    season_id = str(payload.get("season_id") or "0")
    kind = str(payload.get("kind") or "dashboard")
    key = str(payload.get("key") or "")
    channel_id = int(payload.get("channel_id") or 0)
    content = payload.get("content")
    filename = payload.get("filename")
    image_path = payload.get("image_path")
    if not key or not channel_id:
        return

    image_bytes = None
    p = Path(image_path) if image_path else None
    if p and p.exists():
        image_bytes = p.read_bytes()
    try:
        await publish_message(
            bot,
            season_id,
            kind,
            key,
            channel_id,
            content=content,
            filename=filename,
            image=image_bytes,
        )
    finally:
        if p and p.exists():
            try:
                p.unlink()
            except OSError:
                pass


async def on_delete_post(bot: commands.Bot, payload: dict) -> None:
    """Deletes a tracked bot-native tournament post."""
    from discord_bot.publisher import delete_message

    season_id = str(payload.get("season_id") or "0")
    kind = str(payload.get("kind") or "dashboard")
    key = str(payload.get("key") or "")
    if not key:
        return
    await delete_message(bot, season_id, kind, key)


HANDLERS = {
    "team_verified": on_team_verified,
    "team_created": on_team_created,
    "team_dissolved": on_team_dissolved,
    "member_left": on_member_left,
    "member_kicked": on_member_kicked,
    "uuid_flagged": on_uuid_flagged,
    "tier_update": on_tier_update,
    "publish_post": on_publish_post,
    "delete_post": on_delete_post,
    "round_started": _locked_round_started,
    "match_ended": on_match_ended,
    "tournament_completed": on_tournament_completed,
    "match_announcement": on_match_announcement,
    "ready_panel": on_ready_panel,
    "bench_activation": on_bench_activation,
    "bench_activated": on_bench_activated,
    "swap_vote_opened": on_swap_vote_opened,
    "swap_vote_closed": on_swap_vote_closed,
    "deadline_warning": on_deadline_warning,
    "deadline_walkover": on_deadline_walkover,
    "deadline_noshow": on_deadline_noshow,
}