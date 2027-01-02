"""tournament slash commands."""

from __future__ import annotations

import asyncio
import math
import time

import discord
from discord import Interaction, app_commands
from discord.ext import commands

from discord_bot.client import GameClient
from discord_bot.events import cleanup_season, cleanup_expired_teams, promote_waitlist_one
from discord_bot.helpers import require
from discord_bot.ui import (
    CaptainRegistrationModal,
    ConfirmView,
    RegisterView,
    SoloRegistrationModal,
    _expiry_label,
    allowed_mentions_for,
    invitation_view,
    participant_role,
    refresh_register_panel,
)
from server import config
from server.enums import (
    Authority,
    SeriesType,
    TeamStatus,
    TournamentMode,
    TournamentStage,
    TournamentType,
)
from tournament import posts, seasons
from tournament.brackets import round_label
from tournament.link import link
from tournament.registration import Registration
from tournament.schema import SeasonSchema


class TournamentCommands(
    commands.GroupCog,
    group_name="tournament",
    group_description="Commands to manage tournaments.",
):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._report_cooldowns: dict = {}
        super().__init__()

    async def _get_thread(self, thread_id: int):
        """returns the thread if reachable, otherwise None."""
        if not thread_id:
            return None
        try:
            return self.bot.get_channel(thread_id) or await self.bot.fetch_channel(thread_id)
        except discord.HTTPException:
            return None

    @app_commands.command(name="create")
    @app_commands.describe(
        type="Tournament Type",
        series="Series Type",
        mode="Single or double elimination (default: single)",
    )
    @require(authority=Authority.LEADER)
    async def create_season(
        self,
        interaction: Interaction,
        type: TournamentType,
        series: SeriesType,
        mode: TournamentMode = TournamentMode.SINGLE,
    ) -> None:
        """creates a tournament season"""
        if int(seasons.active_season):
            await interaction.response.send_message(
                "Cannot create! a season is going on."
            )
            return

        from datetime import datetime, timedelta, timezone

        ist = timezone(timedelta(hours=5, minutes=30))

        schema = SeasonSchema(
            series=series,
            type=type,
            mode=mode,
            created_at=datetime.now(ist).isoformat(),
        )
        seasons.create_season(schema=schema)
        await interaction.response.send_message(
            f"The {type.lower()} season has been created with series: {series.lower()}, "
            f"mode: {mode.lower().replace('_', ' ')}.\n"
            f"Run `/tournament registrations open` to start accepting signups."
        )
        role = discord.utils.get(interaction.guild.roles, name="Participant")
        if role:
            await role.delete()
        role = await interaction.guild.create_role(
            name="Participant", mentionable=True,
        )
        season = seasons.get_season(season_id=seasons.active_season)
        season.participant_role_id = role.id
        seasons.update_season(season_id=seasons.active_season, season=season)

        await refresh_register_panel(self.bot)

    @app_commands.command(name="register-panel")
    @require(Authority.LEADER)
    async def register_panel(self, interaction: Interaction) -> None:
        """posts the registration panel here (cleans up the previous one)."""
        await interaction.response.defer(ephemeral=True)

        old_channel_id, old_message_id = seasons.get_panel()
        if old_channel_id and old_message_id:
            try:
                old_channel = self.bot.get_channel(old_channel_id) or await self.bot.fetch_channel(old_channel_id)
                old_message = await old_channel.fetch_message(old_message_id)
                await old_message.delete()
            except discord.HTTPException:
                pass

        message = await interaction.channel.send(view=RegisterView())
        seasons.set_panel(interaction.channel.id, message.id)
        await interaction.followup.send("Registration panel posted.", ephemeral=True)

    @app_commands.command(name="cancel")
    @require(Authority.LEADER)
    async def cancel_tournament(self, interaction: Interaction) -> None:
        """cancels the active tournament"""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        season = seasons.get_season(season_id)

        async def confirmed(confirm_interaction: Interaction) -> None:
            if seasons.active_season != season_id:
                await confirm_interaction.response.edit_message(
                    content="That tournament was already cancelled.", view=None
                )
                return
            await confirm_interaction.response.edit_message(
                content="Cancelling the tournament...", view=None
            )

            await cleanup_season(self.bot, season_id)
            
            from tournament.panels import bench_panels, ready_panels

            ready_panels.clear_season(season_id)
            bench_panels.clear_season(season_id)

            seasons.cancel_season(season_id)
            cancelled = await asyncio.to_thread(posts.cancel_season, season_id)
            staff = self.bot.get_cog("HeldPosts")
            if staff:
                for record in cancelled:
                    await staff.update_staff_message(
                        record, "cancelled (the tournament was cancelled)"
                    )
            await GameClient().send_action("tournament_cancel")

            await confirm_interaction.followup.send(
                f"Tournament season {season_id} has been cancelled by {confirm_interaction.user.mention}."
            )
            await refresh_register_panel(self.bot)

        view = ConfirmView(
            interaction.user.id,
            confirmed,
            confirm_label="Yes, cancel it",
            abort_text="The tournament goes on.",
        )
        await interaction.response.send_message(
            f"Cancel the active tournament (season {season_id}: {season.type.lower()}, "
            f"{season.mode.lower().replace('_', ' ')}, stage {season.stage.lower().replace('_', ' ')})?\n"
            "Registrations close, the held posts are thrown away and a match that is being played is stopped. "
            "This cannot be undone.",
            view=view,
            ephemeral=True,
        )

    @app_commands.command(name="invite")
    @app_commands.describe(user="The user to invite to your team.")
    async def invite_member(self, interaction: Interaction, user: discord.Member) -> None:
        """invites a new member to your team (captain only)."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        if user.bot:
            await interaction.response.send_message(
                "You cannot invite bots.", ephemeral=True
            )
            return
        if user.id == interaction.user.id:
            await interaction.response.send_message(
                "You cannot invite yourself.", ephemeral=True
            )
            return

        registration = Registration(season_id=season_id)
        team = registration.team_of(str(interaction.user.id))
        if not team:
            await interaction.response.send_message(
                "You are not in a team.", ephemeral=True
            )
            return
        if team.captain != str(interaction.user.id):
            await interaction.response.send_message(
                "Only the captain can invite members.", ephemeral=True
            )
            return
        if team.status != TeamStatus.IN_INVITATION:
            await interaction.response.send_message(
                "Your team is not accepting invitations anymore.", ephemeral=True
            )
            return
        if registration.is_expired(team):
            await interaction.response.send_message(
                "The invitation has expired.", ephemeral=True
            )
            return
        if any(str(user.id) == member.discord_id for member in team.members):
            await interaction.response.send_message(
                "This user is already on your team.", ephemeral=True
            )
            return

        remaining = registration.cooldown_remaining(team.id, str(user.id))
        if remaining > 0:
            minutes = int(remaining // 60) + 1
            await interaction.response.send_message(
                f"This user declined a recent invite. You can try again in about {minutes} minute(s).",
                ephemeral=True,
            )
            return

        if not link.is_linked(str(user.id)):
            await interaction.response.send_message(
                "This user hasn't linked their game account yet.", ephemeral=True
            )
            return
        if registration.is_registered(str(user.id)):
            await interaction.response.send_message(
                "This user is already registered.", ephemeral=True
            )
            return

        season = seasons.get_season(season_id)
        if season and len(team.members) >= season.type.count:
            await interaction.response.send_message(
                "Your team is already full.", ephemeral=True
            )
            return

        if not registration.add_member(team.id, str(user.id)):
            await interaction.response.send_message(
                "Could not invite this user.", ephemeral=True
            )
            return

        if team.role_id:
            try:
                team_role = interaction.guild.get_role(team.role_id)
                if team_role:
                    await user.add_roles(team_role)
            except discord.HTTPException:
                pass

        await interaction.response.send_message(
            f"Invited {user.mention} to team **{team.id}**.", ephemeral=True
        )

        updated = registration.get_team(team.id)
        if not updated:
            return

        invite_text = (
            f"{user.mention}, you have been invited to join **{updated.id}** "
            f"by <@{updated.captain}>."
        )
        view = invitation_view(updated, season_id, invite_text=invite_text)

        thread = await self._get_thread(updated.thread_id)
        if thread is not None:
            try:
                await thread.add_user(user)
            except discord.HTTPException:
                pass
            try:
                message = await thread.send(
                    view=view,
                    allowed_mentions=allowed_mentions_for(user),
                )
                registration.set_invitation_message(team.id, message.id)
            except discord.HTTPException:
                pass

    @app_commands.command(name="leave")
    async def leave_team(self, interaction: Interaction) -> None:
        """leaves your team. if you're the captain, the whole team is dissolved."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return

        registration = Registration(season_id=season_id)
        team = registration.team_of(str(interaction.user.id))
        if not team:
            await interaction.response.send_message(
                "You're not on a team.", ephemeral=True
            )
            return

        season = seasons.get_season(season_id)
        if season and season.stage not in (
            TournamentStage.NONE,
            TournamentStage.REGISTRATION,
        ):
            await interaction.response.send_message(
                "The tournament has already started, you can't leave now.",
                ephemeral=True,
            )
            return

        is_captain = team.captain == str(interaction.user.id)
        if is_captain:
            prompt = (
                f"You're the captain of **{team.id}**. Leaving will dissolve the whole "
                f"team and remove every member. Are you sure?"
            )
        else:
            prompt = f"Leave **{team.id}**?"

        async def confirmed(confirm_interaction: Interaction) -> None:
            current = Registration(season_id=season_id).get_team(team.id)
            if not current:
                await confirm_interaction.response.edit_message(
                    content="That team is no longer there.", view=None
                )
                return

            await confirm_interaction.response.edit_message(
                content="Working...", view=None
            )

            role = participant_role(interaction.guild, season_id)
            thread = await self._get_thread(current.thread_id)

            if is_captain:
                members = list(current.members)
                Registration(season_id=season_id).delete(team.id)

                for member in members:
                    try:
                        user = interaction.guild.get_member(int(member.discord_id))
                    except (TypeError, ValueError):
                        continue
                    if user is None:
                        continue
                    if role and role in user.roles:
                        try:
                            await user.remove_roles(role)
                        except discord.HTTPException:
                            pass

                if current.role_id:
                    try:
                        team_role = interaction.guild.get_role(current.role_id)
                        if team_role:
                            await team_role.delete()
                    except discord.HTTPException:
                        pass

                if thread is not None:
                    try:
                        await thread.send(
                            f"**{team.id}** was dissolved by the captain."
                        )
                        await thread.edit(archived=True, locked=True)
                    except discord.HTTPException:
                        pass

                await confirm_interaction.followup.send(
                    f"Team **{team.id}** dissolved.", ephemeral=True
                )

                await promote_waitlist_one(self.bot, season_id)
            else:
                updated = Registration(season_id=season_id).leave(
                    str(interaction.user.id)
                )

                if role and role in interaction.user.roles:
                    try:
                        await interaction.user.remove_roles(role)
                    except discord.HTTPException:
                        pass

                if current.role_id:
                    try:
                        team_role = interaction.guild.get_role(current.role_id)
                        if team_role and team_role in interaction.user.roles:
                            await interaction.user.remove_roles(team_role)
                    except discord.HTTPException:
                        pass

                if thread is not None and updated is not None:
                    try:
                        await thread.send(
                            f"<@{updated.captain}> {interaction.user.mention} left the team."
                        )
                    except discord.HTTPException:
                        pass

                await confirm_interaction.followup.send(
                    f"You left **{team.id}**.", ephemeral=True
                )

            await refresh_register_panel(self.bot)

        view = ConfirmView(
            interaction.user.id,
            confirmed,
            confirm_label="Yes, leave",
            abort_text="You're still on the team.",
        )
        await interaction.response.send_message(prompt, view=view, ephemeral=True)

    async def _match_autocomplete(
        self, interaction: Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        sid = seasons.active_season
        if not int(sid):
            return []
        try:
            from tournament.brackets import Brackets
            matches = Brackets(season_id=sid).list_matches()
        except Exception:
            return []
        q = current.lower().strip()
        choices: list[app_commands.Choice[int]] = []
        for idx, (_key, match) in enumerate(matches.items(), start=1):
            t1 = match.teams[0].name or "TBD"
            t2 = match.teams[1].name or "TBD"
            label = f"#{idx} {t1} vs {t2} ({round_label(match)})"[:100]
            if q and q not in label.lower():
                continue
            choices.append(app_commands.Choice(name=label, value=idx))
            if len(choices) >= 25:
                break
        return choices

    @app_commands.command(name="start-match")
    @app_commands.describe(match_index="The match to start")
    @app_commands.autocomplete(match_index=_match_autocomplete)
    @require(Authority.LEADER)
    async def start_match(self, interaction: Interaction, match_index: int) -> None:
        """starts a match by index. requires one ready player per team."""
        if not int(seasons.active_season):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        from tournament.brackets import Brackets

        brackets = Brackets(season_id=seasons.active_season)
        matches = brackets.list_matches()
        match_ids = list(matches.keys())
        if match_index < 1 or match_index > len(match_ids):
            await interaction.response.send_message(
                f"Invalid match index. Must be 1-{len(match_ids)}.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            result = await GameClient().send_action(
                "force_start_match",
                match_key=match_ids[match_index - 1],
                response=True,
            )
        except Exception as e:
            await interaction.followup.send(f"Failed to send: {e}", ephemeral=True)
            return

        if result is None:
            await interaction.followup.send(
                "The game didn't respond. It may have started anyway — check `/tournament list`.",
                ephemeral=True,
            )
            return
        if result.get("started"):
            await interaction.followup.send("Match started.", ephemeral=True)
            return
        await interaction.followup.send(
            f"Could not start: {result.get('error', 'unknown')}.", ephemeral=True
        )

    @app_commands.command(name="extend")
    @app_commands.describe(hours="How many hours to add to the invitation expiry (1-168)")
    @require(Authority.LEADER)
    async def extend_expiry(self, interaction: Interaction, hours: int) -> None:
        """extends the invitation expiry for the season and every team. leader only."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        if hours <= 0 or hours > 168:
            await interaction.response.send_message(
                "Hours must be between 1 and 168.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        current = config.discord.get("invite_expire_hours", 24)
        try:
            current = float(current)
        except (TypeError, ValueError):
            current = 24.0
        new_hours = current + hours
        config.set_nested(["discord", "invite_expire_hours"], new_hours)

        registration = Registration(season_id=season_id)
        extended = registration.extend_all_expiries(hours)

        expired = await cleanup_expired_teams(self.bot, season_id)
        for team in expired:
            print(
                f"Discord: expired team {team.id} after extension "
                f"(status={team.status.value}, expires_at={int(team.expires_at)})"
            )

        print(
            f"[leader] extend: +{hours}h by {interaction.user.name} "
            f"(config now {new_hours}h, extended {extended} team(s), "
            f"expired {len(expired)} team(s))"
        )

        msg = (
            f"Extended invitation expiry by **{hours}h**. "
            f"Config is now **{int(new_hours) if new_hours.is_integer() else new_hours}h**. "
            f"Updated **{extended}** team(s)."
        )
        if expired:
            msg += f" Expired **{len(expired)}** team(s) that were still past deadline."
        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name="release")
    @require(Authority.LEADER)
    async def release_round(self, interaction: Interaction) -> None:
        """releases a pending round start immediately, bypassing the night window."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        from tournament.brackets import Brackets
        brackets = Brackets(season_id=season_id)
        if not brackets.read_meta().pending_round_start:
            await interaction.response.send_message(
                "No pending round to release.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            result = await GameClient().send_action(
                "release_pending_rounds", response=True
            )
        except Exception as e:
            await interaction.followup.send(f"Failed to send: {e}", ephemeral=True)
            return

        if result is None:
            await interaction.followup.send(
                "The game didn't respond in time. It may have released — "
                "check `/tournament list` in a moment.",
                ephemeral=True,
            )
            return
        if isinstance(result, dict) and result.get("released"):
            await interaction.followup.send("Round released.", ephemeral=True)
            return
        await interaction.followup.send(
            "Could not release — a match may be currently running.",
            ephemeral=True,
        )

    @app_commands.command(name="registrations")
    @app_commands.describe(option="Open or close the registrations")
    @require(Authority.LEADER)
    async def registrations(self, interaction: Interaction, option: bool) -> None:
        """open/close the registrations"""
        if not int(seasons.active_season):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        if option:
            if seasons.are_registrations_open:
                await interaction.response.send_message(
                    "Cannot open the registrations! they are already open.",
                    ephemeral=True,
                )
                return
            if not seasons.open_registrations():
                await interaction.response.send_message(
                    "Cannot open — the season is not in a state that allows it.",
                    ephemeral=True,
                )
                return
        else:
            if not seasons.are_registrations_open:
                await interaction.response.send_message(
                    "Cannot close the registrations! they are already closed.",
                    ephemeral=True,
                )
                return
            if not seasons.close_registrations():
                await interaction.response.send_message(
                    "Failed to close registrations.",
                    ephemeral=True,
                )
                return

        await interaction.response.send_message(
            f"{'Opened' if option else 'closed'} the registrations."
        )
        await refresh_register_panel(self.bot)

    @app_commands.command(name="win")
    @app_commands.describe(match_index="The match to award")
    @app_commands.autocomplete(match_index=_match_autocomplete)
    @require(Authority.LEADER)
    async def give_win(self, interaction: Interaction, match_index: int, team_index: int) -> None:
        """ gives win to the team"""
        if not int(seasons.active_season):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        from tournament.brackets import Brackets
        from server.db import db
        brackets = Brackets(season_id=seasons.active_season)
        response = brackets.give_win_to_team(match_index=match_index, team_index=team_index)
        try:
            db.enqueue_game_command("sync", {"source": "discord_win"})
        except Exception:
            pass
        await interaction.response.send_message(response, ephemeral=True)

    @app_commands.command(name="list")
    @require(Authority.LEADER)
    async def list_matches(self, interaction: Interaction) -> None:
        """lists all the matches in active round."""
        from tournament.brackets import Brackets
        brackets = Brackets(season_id=seasons.active_season)
        matches = brackets.list_matches()
        if not matches:
            await interaction.response.send_message("There are no matches in the round.")
            return

        lines = ["**Round matches:**\n"]
        for match_index, (key, match) in enumerate(matches.items(), start=1):
            team1 = match.teams[0].name or "BYE"
            team2 = match.teams[1].name or "BYE"
            label = round_label(match)
            status = match.status
            line = (
                f"`Match #{match_index}` | "
                f"**{label}** | "
                f"**(1)** `{team1}` vs **(2)** `{team2}` | "
                f"Status: `{status}`"
            )
            lines.append(line)
        message_text = "\n".join(lines)
        await interaction.response.send_message(message_text, ephemeral=True)

    @app_commands.command(name="teams")
    async def list_teams(self, interaction: Interaction) -> None:
        """lists the registered teams of the active season."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        registration = Registration(season_id=season_id).read()
        if not registration.teams:
            await interaction.response.send_message(
                "No teams registered yet.", ephemeral=True
            )
            return

        total = len(registration.teams)
        registered = sum(
            1 for t in registration.teams.values() if t.status == TeamStatus.REGISTERED
        )

        lines = [f"**Teams** — {total} total ({registered} registered)\n"]

        for team in registration.teams.values():
            joined = sum(1 for m in team.members if m.accepted)
            total_members = len(team.members)

            if team.status == TeamStatus.REGISTERED:
                status = "registered"
            else:
                status = f"invitation · {joined}/{total_members} joined"

            parts = [f"**{team.id}**", f"`{status}`"]

            if team.expires_at > 0 and team.status != TeamStatus.REGISTERED:
                parts.append(_expiry_label(team.expires_at))

            if team.role_id:
                parts.append(f"<@&{team.role_id}>")

            lines.append(" — ".join(parts))

        chunks = []
        current = ""
        for line in lines:
            if len(current) + len(line) + 1 > 1900:
                chunks.append(current)
                current = line
            else:
                current += ("\n" if current else "") + line
        if current:
            chunks.append(current)

        allowed = discord.AllowedMentions.none()
        if len(chunks) == 1:
            await interaction.response.send_message(chunks[0], allowed_mentions=allowed)
            return

        await interaction.response.send_message(chunks[0], allowed_mentions=allowed)
        for chunk in chunks[1:]:
            await interaction.followup.send(chunk, allowed_mentions=allowed)

    @app_commands.command(name="waitlist")
    @require(Authority.LEADER)
    async def show_waitlist(self, interaction: Interaction) -> None:
        """lists the teams queued for the active season."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        from tournament.waitlist import Waitlist
        wl = Waitlist(season_id)
        entries = wl.read().entries
        if not entries:
            await interaction.response.send_message(
                "The waitlist is empty.", ephemeral=True
            )
            return

        lines = [f"**Waitlist for season {season_id}:**\n"]
        for idx, entry in enumerate(entries, start=1):
            lines.append(
                f"`{idx}.` **{entry.team_name}** — <@{entry.captain_discord_id}>"
            )
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="start")
    @require(Authority.LEADER)
    async def start_tournament(self, interaction: Interaction) -> None:
        """starts the tournament"""
        if not int(seasons.active_season):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        if seasons.are_registrations_open:
            await interaction.response.send_message(
                "Cannot start the tournament! registrations are still open.",
                ephemeral=True,
            )
            return

        from tournament.brackets import Brackets

        brackets = Brackets(season_id=seasons.active_season)
        if brackets.read_meta().started:
            await interaction.response.send_message(
                "The tournament is already started.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)

        registration = Registration(season_id=brackets.season_id).read()
        teams = [
            team_id
            for team_id, team in registration.teams.items()
            if team.status == TeamStatus.REGISTERED
        ]
        skipped = [team_id for team_id in registration.teams if team_id not in teams]
        if skipped:
            await interaction.followup.send(
                f"The following teams have not registered yet: {', '.join(skipped)}",
                ephemeral=True,
            )
            return
        mode = seasons.get_season(seasons.active_season).mode
        is_groupstage = False
        try:
            if mode == TournamentMode.DOUBLE:
                brackets.generate_double_elimination(teams=teams)
            else:
                is_groupstage = brackets.generate_group_stage(teams=teams)
        except (AssertionError, ValueError):
            message = (
                "Double elimination needs at least 4 teams."
                if mode == TournamentMode.DOUBLE
                else "The number of teams are either less than 4 or not divisible by 4."
            )
            await interaction.followup.send(
                f"{message} The tournament cannot be started.", ephemeral=True
            )
            return

        from tournament.waitlist import Waitlist

        Waitlist(brackets.season_id).clear()
        if is_groupstage:
            guild = interaction.guild
            gs = brackets.read_gs()
            for group_name in gs.groups:
                role_name = f"Group {group_name}"
                role = discord.utils.get(guild.roles, name=role_name)
                if role:
                    await role.delete()
                role = await guild.create_role(
                    name=role_name, mentionable=True,
                )
                gs.groups[group_name].role_id = role.id
            brackets.commit_gs(gs)
            brackets.send_groupstage_brackets()
        await interaction.followup.send(
            "The tournament has been started!", ephemeral=True
        )
        await asyncio.sleep(30)
        pings = "### These are the registered players/team captains:\n"
        for index, team in enumerate(teams, start=1):
            pings += f"{index}. `{team}`: <@{registration.teams[team].captain}>\n"

        if posts.hold_enabled():
            await asyncio.to_thread(
                posts.announce_lines,
                seasons.active_season,
                pings.rstrip("\n").split("\n"),
                "Team captains list",
                "captains",
            )
        else:
            await interaction.followup.send(pings)

        season = seasons.get_season(seasons.active_season)
        season.stage = TournamentStage.IN_PROGRESS
        seasons.update_season(season_id=seasons.active_season, season=season)

        await refresh_register_panel(self.bot)

    @app_commands.command(name="bench-add")
    @app_commands.describe(user="The user to add to your team's bench")
    async def bench_add(self, interaction: Interaction, user: discord.Member) -> None:
        """adds a bench member to your team. captain only."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        registration = Registration(season_id=season_id)
        team = registration.team_of(str(interaction.user.id))
        if not team or team.captain != str(interaction.user.id):
            await interaction.response.send_message(
                "Only the captain can add bench members.", ephemeral=True
            )
            return
        if user.bot:
            await interaction.response.send_message("Bots can't play.", ephemeral=True)
            return
        result = registration.add_bench(team.id, str(user.id))
        if result is True:
            await interaction.response.send_message(
                f"Added {user.mention} to {team.id}'s bench. Their device is captured on their first /ready in-game.",
                ephemeral=True,
            )
            thread = await self._get_thread(team.thread_id)
            if thread:
                try:
                    await thread.send(
                        f"{user.mention} was added to the bench by {interaction.user.mention}. "
                        f"They can be activated to stand in for a main during a match.",
                        allowed_mentions=discord.AllowedMentions(
                            users=[user, interaction.user], roles=False, everyone=False
                        ),
                    )
                except discord.HTTPException:
                    pass
            return
        await interaction.response.send_message(
            f"Could not add: {result}.", ephemeral=True
        )

    @app_commands.command(name="bench-remove")
    @app_commands.describe(user="The bench member to remove")
    async def bench_remove(self, interaction: Interaction, user: discord.Member) -> None:
        """removes a bench member. captain only."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        registration = Registration(season_id=season_id)
        team = registration.team_of(str(interaction.user.id))
        if not team or team.captain != str(interaction.user.id):
            await interaction.response.send_message(
                "Only the captain can remove bench members.", ephemeral=True
            )
            return
        ok = registration.remove_bench(team.id, str(user.id))
        await interaction.response.send_message(
            "Removed." if ok else "Could not remove.", ephemeral=True
        )
        if ok:
            thread = await self._get_thread(team.thread_id)
            if thread:
                try:
                    await thread.send(
                        f"{user.mention} was removed from the bench by {interaction.user.mention}.",
                        allowed_mentions=discord.AllowedMentions(
                            users=[user, interaction.user], roles=False, everyone=False
                        ),
                    )
                except discord.HTTPException:
                    pass

    @app_commands.command(name="bench-activate")
    @app_commands.describe(
        out_member="The main being replaced",
        bench_member="The bench member stepping in",
        reason="Optional reason",
    )
    async def bench_activate(
        self,
        interaction: Interaction,
        out_member: discord.Member,
        bench_member: discord.Member,
        reason: str = "",
    ) -> None:
        """requests a bench activation for your team's current match. captain only."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        registration = Registration(season_id=season_id)
        team = registration.team_of(str(interaction.user.id))
        if not team or team.captain != str(interaction.user.id):
            await interaction.response.send_message(
                "Only the captain can activate a bench member.", ephemeral=True
            )
            return

        from tournament.brackets import Brackets
        brackets = Brackets(season_id=season_id)
        match_key, state = brackets.team_active_match(team.id)

        if not match_key:
            if state == "completed":
                await interaction.response.send_message(
                    "Your team's match this round is done. Wait for the round to advance.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    "Your team doesn't have a match right now.", ephemeral=True
                )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            result = await GameClient().send_action(
                "activate_bench",
                match_key=match_key,
                out_discord=str(out_member.id),
                in_discord=str(bench_member.id),
                requested_by=str(interaction.user.id),
                reason=reason,
                response=True,
            )
        except Exception as e:
            await interaction.followup.send(f"Failed to send: {e}", ephemeral=True)
            return

        if result is None:
            await interaction.followup.send(
                "The game didn't respond. Try /tournament list in a moment.",
                ephemeral=True,
            )
            return
        if not result.get("ok"):
            await interaction.followup.send(
                f"Could not activate: {result.get('error', 'unknown')}.", ephemeral=True
            )
            return
        await interaction.followup.send(
            f"Activation posted to {team.id}'s thread. "
            f"{out_member.mention} has 6 hours to respond.", ephemeral=True
        )

    @app_commands.command(name="bench-force")
    @app_commands.describe(
        match_index="The match number from /tournament list",
        out_member="The main being replaced",
        bench_member="The bench member stepping in",
        reason="Optional reason",
    )
    @require(Authority.LEADER)
    async def bench_force(
        self,
        interaction: Interaction,
        match_index: int,
        out_member: discord.Member,
        bench_member: discord.Member,
        reason: str = "",
    ) -> None:
        """forces a bench activation, overriding a decline. staff only."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return

        from tournament.brackets import Brackets
        brackets = Brackets(season_id=season_id)
        matches = brackets.list_matches()
        match_ids = list(matches.keys())
        if match_index < 1 or match_index > len(match_ids):
            await interaction.response.send_message(
                f"Invalid match index. Must be 1-{len(match_ids)}.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            result = await GameClient().send_action(
                "force_bench",
                match_key=match_ids[match_index - 1],
                out_discord=str(out_member.id),
                in_discord=str(bench_member.id),
                requested_by=str(interaction.user.id),
                reason=reason,
                response=True,
            )
        except Exception as e:
            await interaction.followup.send(f"Failed to send: {e}", ephemeral=True)
            return

        if result is None:
            await interaction.followup.send("The game didn't respond.", ephemeral=True)
            return
        if not result.get("ok"):
            await interaction.followup.send(
                f"Could not force: {result.get('error', 'unknown')}.", ephemeral=True
            )
            return
        await interaction.followup.send("Forced.", ephemeral=True)

    @app_commands.command(name="swap")
    @app_commands.describe(
        out_member="The current team member leaving",
        in_member="The replacement",
        in_account_id="The replacement's game account id",
        reason="Why the swap is happening",
    )
    @require(Authority.LEADER)
    async def swap(
        self,
        interaction: Interaction,
        out_member: discord.Member,
        in_member: discord.Member,
        in_account_id: str,
        reason: str = "",
    ) -> None:
        """opens a community vote to replace a team member for the rest of the season."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return

        registration = Registration(season_id=season_id)
        team = registration.team_of(str(out_member.id))
        if not team:
            await interaction.response.send_message(
                f"{out_member.mention} is not on a team.", ephemeral=True
            )
            return
        if registration.is_registered(str(in_member.id)):
            await interaction.response.send_message(
                f"{in_member.mention} is already registered this season.", ephemeral=True
            )
            return

        from tournament.votes import Votes
        from tournament.brackets import send_event

        try:
            hours = float(config.discord.get("perm_vote_hours", 48))
        except (TypeError, ValueError):
            hours = 48.0

        try:
            cooldown_hours = float(config.discord.get("swap_cooldown_hours", 168))
        except (TypeError, ValueError):
            cooldown_hours = 168.0

        votes_store = Votes(season_id)
        remaining = votes_store.cooldown_remaining(
            team.id, [str(out_member.id), str(in_member.id)], cooldown_hours * 3600
        )
        if remaining > 0:
            await interaction.response.send_message(
                f"That roster was swapped recently. Try again in "
                f"{math.ceil(remaining / 3600)} hours.",
                ephemeral=True,
            )
            return

        vote = votes_store.open(
            team_id=team.id,
            out_discord_id=str(out_member.id),
            in_discord_id=str(in_member.id),
            in_account_id=in_account_id.strip(),
            requested_by=str(interaction.user.id),
            reason=reason,
            duration_seconds=hours * 3600,
        )
        send_event(
            "swap_vote_opened",
            season_id=season_id,
            vote_id=vote.id,
        )
        await interaction.response.send_message(
            f"Vote opened for team {team.id}. Closes in {int(hours)} hours.",
            ephemeral=True,
        )

    @app_commands.command(name="uuid-accept")
    @app_commands.describe(user="The player whose device change to approve")
    @require(Authority.LEADER)
    async def uuid_accept(self, interaction: Interaction, user: discord.Member) -> None:
        """approves a pending or previously rejected device change."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        ok = Registration(season_id=season_id).uuid_accept(str(user.id))
        if ok:
            await interaction.response.send_message(
                f"Approved. {user.mention}'s device is their current one.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Nothing to approve for that player.", ephemeral=True
        )

    @app_commands.command(name="uuid-reject")
    @app_commands.describe(user="The player whose device change to reject")
    @require(Authority.LEADER)
    async def uuid_reject(self, interaction: Interaction, user: discord.Member) -> None:
        """rejects a pending device change."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        ok = Registration(season_id=season_id).uuid_reject(str(user.id))
        if ok:
            await interaction.response.send_message(
                f"Rejected. {user.mention} stays on their previous device.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Nothing to reject for that player.", ephemeral=True
        )

    @app_commands.command(name="report")
    @app_commands.describe(
        user="The player to report",
        reason="Why you're reporting them",
    )
    async def report(
        self, interaction: Interaction, user: discord.Member, reason: str
    ) -> None:
        """reports a player for suspicious behavior. all registered players can use this."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament ongoing.", ephemeral=True
            )
            return
        registration = Registration(season_id=season_id)
        if not registration.is_registered(str(interaction.user.id)):
            await interaction.response.send_message(
                "Only registered players can report.", ephemeral=True
            )
            return
        if user.id == interaction.user.id:
            await interaction.response.send_message(
                "You can't report yourself.", ephemeral=True
            )
            return

        key = (interaction.user.id, user.id)
        now = time.time()
        last = self._report_cooldowns.get(key, 0.0)
        if now - last < 6 * 3600:
            wait = int((6 * 3600 - (now - last)) // 60)
            await interaction.response.send_message(
                f"You've already reported them recently. Try again in ~{wait} minutes.",
                ephemeral=True,
            )
            return
        self._report_cooldowns[key] = now

        from tournament import posts
        channel_id = posts.staff_channel_id()
        if not channel_id:
            await interaction.response.send_message(
                "Reports are not set up. Contact a staff member directly.", ephemeral=True
            )
            return

        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        except Exception:
            await interaction.response.send_message(
                "Couldn't send the report. Try again later.", ephemeral=True
            )
            return

        from tournament.brackets import Brackets
        try:
            brackets = Brackets(season_id=season_id)
            match_key, _state = brackets.team_active_match(registration.team_of(str(user.id)).id
                if registration.team_of(str(user.id)) else "")
        except Exception:
            match_key = None

        content = (
            f"**Report**\n\n"
            f"From: {interaction.user.mention}\n"
            f"About: {user.mention}\n"
            f"Reason: {reason}"
        )
        if match_key:
            content += f"\nMatch: `{match_key}`"

        try:
            await channel.send(content)
        except Exception:
            await interaction.response.send_message(
                "Couldn't send the report. Try again later.", ephemeral=True
            )
            return

        await interaction.response.send_message("Report sent to staff.", ephemeral=True)

    @app_commands.command(name="ready-status")
    @require(Authority.ADMIN)
    async def ready_status(self, interaction: Interaction) -> None:
        """shows readiness counts and missing players for pending matches."""
        season_id = seasons.active_season
        if not int(season_id):
            await interaction.response.send_message(
                "There is no tournament season opened currently.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            result = await GameClient().send_action("ready_status", response=True)
        except Exception as e:
            await interaction.followup.send(f"Failed to query game: {e}", ephemeral=True)
            return

        if not isinstance(result, dict):
            await interaction.followup.send("No response from game server.", ephemeral=True)
            return

        lines = []
        if result.get("active"):
            lines.append(f"**Active match:** {result['active']}")
        for m in result.get("matches", []):
            team_lines = []
            for tname, info in m.get("teams", {}).items():
                missing = [
                    f"<@{mb['discord_id']}>"
                    for mb in info.get("members", [])
                    if not mb.get("ready") and mb.get("discord_id")
                ]
                miss_txt = f" (missing: {', '.join(missing)})" if missing else ""
                team_lines.append(f"{tname} `{info['ready']}/{info['min']}`{miss_txt}")
            lines.append(f"- `{m['match_key']}`: " + " | ".join(team_lines))

        await interaction.followup.send(
            "\n".join(lines) if lines else "No pending or active matches.",
            ephemeral=True,
        )