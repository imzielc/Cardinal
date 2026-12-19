"""read-only discord commands for the casual tier system."""

from __future__ import annotations

import time

import discord
from discord import Interaction, app_commands
from discord.ext import commands

from tiers.schema import Tier, next_tier_fields, s_tier_cutoff
from tiers.storage import tier_storage, tiers_enabled
from tournament.link import link


def _clean_name(name: str) -> str:
    cleaned = "".join(ch for ch in str(name) if not ("\ue000" <= ch <= "\uf8ff")).strip()
    return cleaned or str(name)


class TierCommands(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="rank")
    @app_commands.describe(user="Discord member to look up (defaults to you)")
    async def rank(
        self, interaction: Interaction, user: discord.Member | None = None
    ) -> None:
        """Shows a linked player's current tier, rating, and playstyle."""
        if not tiers_enabled():
            await interaction.response.send_message(
                "Tier system is currently disabled.", ephemeral=True
            )
            return

        target = user or interaction.user
        account_id = link.account_of(str(target.id))
        if not account_id:
            who = "Your" if target.id == interaction.user.id else f"{target.display_name}'s"
            await interaction.response.send_message(
                f"{who} Discord account isn't linked yet. Use `/link` first.",
                ephemeral=True,
            )
            return

        season = tier_storage.get_season_snapshot()
        player = season.players.get(account_id)
        if player is None:
            await interaction.response.send_message(
                f"No games recorded for {target.display_name} in Tier Season {season.season_id} yet.",
                ephemeral=True,
            )
            return

        name = _clean_name(player.name)
        tag = f" ({player.tag})" if player.tag and player.tag != name else ""
        days_left = max(0, int((season.ends_at - time.time()) // 86400))
        lines = [f"**[{player.tier}] {name}{tag}** — Tier Season {season.season_id} ({days_left}d left)"]
        if player.tier == Tier.U:
            left = max(0, 5 - player.games_played)
            lines.append(f"Placement: {player.games_played}/5 games ({left} left)")
        else:
            nxt = next_tier_fields(player, s_tier_cutoff(season.players))
            nxt_txt = (
                f" | Next: {nxt['next_tier_points']} pts to [{nxt['next_tier']}]"
                if nxt["next_tier"]
                else ""
            )
            lines.append(f"Rating: {int(player.rating)} (Best: [{player.best_tier}]){nxt_txt}")
            lines.append(f"Role: {player.archetype}")
        lines.append(
            f"Record: {player.wins}W-{player.losses}L-{player.draws}D | "
            f"K/D: {player.kills}/{player.deaths}"
        )
        if player.streak >= 3:
            lines.append(f"Streak: {player.streak}W")

        await interaction.response.send_message(
            "\n".join(lines),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @app_commands.command(name="leaderboard")
    async def leaderboard(self, interaction: Interaction) -> None:
        """Shows the top 10 ranked players in the active tier season."""
        if not tiers_enabled():
            await interaction.response.send_message(
                "Tier system is currently disabled.", ephemeral=True
            )
            return

        season = tier_storage.get_season_snapshot()
        top = tier_storage.top_players(limit=10)
        if not top:
            await interaction.response.send_message(
                f"No ranked players yet in Tier Season {season.season_id}.",
                ephemeral=True,
            )
            return

        days_left = max(0, int((season.ends_at - time.time()) // 86400))
        lines = [f"**Top Players — Tier Season {season.season_id} ({days_left}d left)**"]
        for i, p in enumerate(top, start=1):
            name = _clean_name(p.name)
            tag = f" ({p.tag})" if p.tag and p.tag != name else ""
            lines.append(f"{i}. [{p.tier}] {name}{tag} — {int(p.rating)} ({p.archetype})")

        await interaction.response.send_message(
            "\n".join(lines),
            allowed_mentions=discord.AllowedMentions.none(),
        )
