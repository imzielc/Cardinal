"""Discord Components v2 commands for the casual tier system."""

from __future__ import annotations

import discord
from discord import Color, Interaction, app_commands, ui
from discord.ext import commands

from tiers.schema import Tier, next_tier_fields, s_tier_cutoff
from tiers.storage import tier_storage, tiers_enabled
from tournament.link import link

_TIER_COLORS = {
    Tier.S: Color.from_rgb(255, 208, 90),
    Tier.A: Color.from_rgb(34, 200, 240),
    Tier.B: Color.from_rgb(46, 230, 166),
    Tier.C: Color.from_rgb(134, 163, 184),
    Tier.D: Color.from_rgb(214, 140, 86),
    Tier.U: Color.from_rgb(100, 116, 139),
}


def _clean_name(name: str) -> str:
    cleaned = "".join(ch for ch in str(name) if not ("\ue000" <= ch <= "\uf8ff")).strip()
    return cleaned or str(name)


def _rank_view(player, season) -> ui.LayoutView:
    name = _clean_name(player.name)
    tag = f" ({player.tag})" if player.tag and player.tag != name else ""
    ends_ts = int(season.ends_at) if season.ends_at else 0
    ends_txt = f"Ends <t:{ends_ts}:R>" if ends_ts else ""

    header = f"### [{player.tier}] {name}{tag}\n-# Tier Season {season.season_id}"
    if ends_txt:
        header += f" · {ends_txt}"

    body: list[str] = []
    if player.tier == Tier.U:
        left = max(0, 5 - player.games_played)
        body.append(f"**Placement:** `{player.games_played}/5` games ({left} left)")
    else:
        nxt = next_tier_fields(player, s_tier_cutoff(season.players))
        nxt_txt = (
            f" · `{nxt['next_tier_points']}` pts to **[{nxt['next_tier']}]**"
            if nxt["next_tier"]
            else " · Peak tier"
        )
        body.append(
            f"**Rating:** `{int(player.rating)}` (Best: **[{player.best_tier}]**){nxt_txt}"
        )
        body.append(f"**Role:** {player.archetype}")

    kd = round(player.kills / max(1, player.deaths), 2)
    body.append(
        f"**Record:** `{player.wins}W-{player.losses}L-{player.draws}D` · "
        f"**K/D:** `{player.kills}/{player.deaths}` ({kd:.2f})"
    )
    if player.streak >= 3:
        body.append(f"**Hot Streak:** `{player.streak}W`")

    color = _TIER_COLORS.get(player.tier, Color.blurple())
    view = ui.LayoutView(timeout=180)
    container = ui.Container(
        ui.TextDisplay(header),
        ui.Separator(),
        ui.TextDisplay("\n".join(body)),
        accent_color=color,
    )
    view.add_item(container)
    return view


def _leaderboard_view(top, season) -> ui.LayoutView:
    ends_ts = int(season.ends_at) if season.ends_at else 0
    sub = f"Tier Season {season.season_id}"
    if ends_ts:
        sub += f" · Ends <t:{ends_ts}:R>"

    lines = []
    for i, p in enumerate(top, start=1):
        name = _clean_name(p.name)
        tag = f" ({p.tag})" if p.tag and p.tag != name else ""
        lines.append(f"**#{i}** `[{p.tier}]` {name}{tag} — `{int(p.rating)}` · *{p.archetype}*")

    view = ui.LayoutView(timeout=180)
    container = ui.Container(
        ui.TextDisplay(f"### Top Players\n-# {sub}"),
        ui.Separator(),
        ui.TextDisplay("\n".join(lines)),
        accent_color=Color.from_rgb(34, 200, 240),
    )
    view.add_item(container)
    return view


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

        await interaction.response.send_message(
            view=_rank_view(player, season),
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

        await interaction.response.send_message(
            view=_leaderboard_view(top, season),
            allowed_mentions=discord.AllowedMentions.none(),
        )
