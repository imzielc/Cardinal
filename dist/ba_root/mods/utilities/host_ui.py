"""In-game 1.8.10 host_ui customization: Tier Stats page + Top 10 Leaderboard button."""

from __future__ import annotations

from dataclasses import dataclass

import babase
import baclassic
import bacommon.docui.v2 as dui2
import bascenev1
from bacommon.docui.routes import DocUIRoute, family_members
from bacommon.langstr import LangStrSpecValue
from efro.dataclassio import ioprepped

from tiers.schema import Tier
from tiers.storage import tier_storage, tiers_enabled

_LIT = LangStrSpecValue.literal
_ROW_WIDTH = 800.0
_ROW_HEIGHT = 48.0
_TITLE_COLOR = (0.7, 0.78, 0.88, 1.0)
_ACCENT_COLOR = (0.13, 0.78, 0.94, 1.0)
_TIER_COLORS = {
    Tier.S: (1.0, 0.82, 0.35, 1.0),
    Tier.A: (0.13, 0.78, 0.94, 1.0),
    Tier.B: (0.18, 0.90, 0.65, 1.0),
    Tier.C: (0.62, 0.74, 0.82, 1.0),
    Tier.D: (0.84, 0.55, 0.34, 1.0),
    Tier.U: (0.55, 0.60, 0.66, 1.0),
}


def _clean_name(name: str) -> str:
    cleaned = "".join(ch for ch in str(name) if not ("\ue000" <= ch <= "\uf8ff")).strip()
    return cleaned or str(name)


# ---- custom route for the Leaderboard button ----


class CardinalRoute(DocUIRoute):
    @classmethod
    def get_route_types(cls) -> tuple[type[DocUIRoute], ...]:
        return family_members(AnyCardinalRoute)


@ioprepped
@dataclass
class LeaderboardRoute(CardinalRoute, path="/cardinal/leaderboard"):
    pass


AnyCardinalRoute = LeaderboardRoute


# ---- customized Stats page (connected players + tiers) ----


class CardinalStatsPage(baclassic.HostUIStatsPage):
    def get_columns(self) -> list[baclassic.HostUIStatsColumn]:
        if not tiers_enabled():
            return super().get_columns()
        return [
            baclassic.HostUIStatsColumn("Tier", 58.0, self.tier_value),
            baclassic.HostUIStatsColumn("Rating", 78.0, self.rating_value),
            baclassic.HostUIStatsColumn(
                "Role", 114.0, self.role_value, hide_when_empty=True
            ),
            self.score_column(),
            self.kills_column(),
            self.deaths_column(),
            self.ping_column(),
        ]

    @staticmethod
    def _tier_player(
        player: bascenev1.SessionPlayer, context: baclassic.HostUIStatsContext
    ):
        aid = context.account_ids.get(player.inputdevice.client_id)
        if not aid:
            return None
        return tier_storage.get_player(aid)

    def tier_value(
        self, player: bascenev1.SessionPlayer, context: baclassic.HostUIStatsContext
    ) -> str | None:
        tp = self._tier_player(player, context)
        return None if tp is None else f"[{tp.tier}]"

    def rating_value(
        self, player: bascenev1.SessionPlayer, context: baclassic.HostUIStatsContext
    ) -> str | None:
        tp = self._tier_player(player, context)
        if tp is None:
            return None
        if tp.tier == Tier.U:
            return f"{tp.games_played}/5"
        return str(int(tp.rating))

    def role_value(
        self, player: bascenev1.SessionPlayer, context: baclassic.HostUIStatsContext
    ) -> str | None:
        tp = self._tier_player(player, context)
        if tp is None or tp.tier == Tier.U:
            return None
        return str(tp.archetype)


# ---- Leaderboard doc-ui page builder (runs off the logic thread) ----


def _leaderboard_row(
    rank: int,
    tier: Tier,
    name: str,
    rating: int,
    archetype: str,
    record: str,
    header: bool,
) -> dui2.ButtonRow:
    tier_color = _TIER_COLORS.get(tier, (0.85, 0.95, 0.85, 1.0))
    decorations: list[dui2.Decoration] = [
        dui2.Text(
            text=_LIT(f"#{rank}"),
            position=(-380.0, 0.0),
            size=(55.0, 26.0),
            scale=0.85,
            h_align=dui2.HAlign.LEFT,
            color=_TITLE_COLOR,
        ),
        dui2.Text(
            text=_LIT(f"[{tier}]"),
            position=(-322.0, 0.0),
            size=(60.0, 26.0),
            scale=0.88,
            h_align=dui2.HAlign.LEFT,
            color=tier_color,
        ),
        dui2.Text(
            text=_LIT(name[:22]),
            position=(-255.0, 0.0),
            size=(235.0, 26.0),
            scale=0.88,
            h_align=dui2.HAlign.LEFT,
            color=(0.90, 0.96, 0.98, 1.0),
        ),
        dui2.Text(
            text=_LIT(str(rating)),
            position=(-10.0, 0.0),
            size=(85.0, 26.0),
            scale=0.88,
            h_align=dui2.HAlign.LEFT,
            color=_ACCENT_COLOR,
        ),
        dui2.Text(
            text=_LIT(archetype[:14]),
            position=(85.0, 0.0),
            size=(145.0, 26.0),
            scale=0.82,
            h_align=dui2.HAlign.LEFT,
            color=(0.82, 0.88, 0.92, 1.0),
        ),
        dui2.Text(
            text=_LIT(record),
            position=(240.0, 0.0),
            size=(140.0, 26.0),
            scale=0.82,
            h_align=dui2.HAlign.LEFT,
            color=_TITLE_COLOR,
        ),
    ]
    row = dui2.ButtonRow(
        center_content=True,
        padding_top=0.0,
        padding_bottom=0.0,
        buttons=[
            dui2.Button(
                label=_LIT(""),
                size=(_ROW_WIDTH, _ROW_HEIGHT),
                style=dui2.ButtonStyle.SQUARE,
                texture=bascenev1._commonassets.textures.white,
                color=(1.0, 1.0, 1.0, 0.0),
                action=dui2.Local(default_sound=False),
                decorations=decorations,
            )
        ],
    )
    if header:
        row.header_height = 38.0
        row.header_decorations_center = [
            dui2.Text(text=_LIT("#"), position=(-380.0, -6.0), size=(55.0, 22.0), scale=0.7, h_align=dui2.HAlign.LEFT, color=_TITLE_COLOR),
            dui2.Text(text=_LIT("Tier"), position=(-322.0, -6.0), size=(60.0, 22.0), scale=0.7, h_align=dui2.HAlign.LEFT, color=_TITLE_COLOR),
            dui2.Text(text=_LIT("Player"), position=(-255.0, -6.0), size=(235.0, 22.0), scale=0.7, h_align=dui2.HAlign.LEFT, color=_TITLE_COLOR),
            dui2.Text(text=_LIT("Rating"), position=(-10.0, -6.0), size=(85.0, 22.0), scale=0.7, h_align=dui2.HAlign.LEFT, color=_TITLE_COLOR),
            dui2.Text(text=_LIT("Role"), position=(85.0, -6.0), size=(145.0, 22.0), scale=0.7, h_align=dui2.HAlign.LEFT, color=_TITLE_COLOR),
            dui2.Text(text=_LIT("W-L-D"), position=(240.0, -6.0), size=(140.0, 22.0), scale=0.7, h_align=dui2.HAlign.LEFT, color=_TITLE_COLOR),
        ]
    return row


def _build_leaderboard_page(
    season_id: str, entries: list[tuple[int, Tier, str, int, str, str]], route: LeaderboardRoute
) -> dui2.Response:
    if not entries:
        rows: list[dui2.Row] = [
            dui2.ButtonRow(
                center_content=True,
                buttons=[
                    dui2.Button(
                        label=_LIT(""),
                        size=(_ROW_WIDTH, 220.0),
                        style=dui2.ButtonStyle.SQUARE,
                        texture=bascenev1._commonassets.textures.white,
                        color=(1.0, 1.0, 1.0, 0.0),
                        action=dui2.Local(default_sound=False),
                        decorations=[
                            dui2.Text(
                                text=_LIT(f"No ranked players yet in Tier Season {season_id}."),
                                position=(0.0, 0.0),
                                size=(_ROW_WIDTH - 40.0, 30.0),
                                color=_TITLE_COLOR,
                            )
                        ],
                    )
                ],
            )
        ]
    else:
        rows = [
            _leaderboard_row(rank, tier, name, rating, archetype, record, i == 0)
            for i, (rank, tier, name, rating, archetype, record) in enumerate(entries)
        ]

    return dui2.Response(
        page=dui2.Page(
            title=_LIT(f"Top 10 · Tier Season {season_id}"),
            rows=rows,
        ),
        timed_action=route.replace(default_sound=False),
        timed_action_delay=30.0,
    )


class CardinalHostUIHandler(baclassic.HostUIHandler):
    async def fulfill_request(self, request: dui2.Request, client_id: int) -> dui2.Response:
        try:
            route = CardinalRoute.from_request(request)
        except Exception:
            res = super().fulfill_request(request, client_id)
            if hasattr(res, "__await__"):
                return await res
            return res

        assert isinstance(route, LeaderboardRoute)
        season = tier_storage.get_season_snapshot()
        top = tier_storage.top_players(limit=10)
        entries = [
            (
                i,
                p.tier,
                _clean_name(p.name),
                int(p.rating),
                str(p.archetype),
                f"{p.wins}-{p.losses}-{p.draws}",
            )
            for i, p in enumerate(top, start=1)
        ]
        return await self.run_in_bg(
            lambda: _build_leaderboard_page(season.season_id, entries, route)
        )


_install_timer: babase.AppTimer | None = None


def _install_buttons() -> None:
    global _install_timer
    classic = babase.app.classic
    if classic is None or not tiers_enabled():
        _install_timer = None
        return
    host_ui = classic.host_ui
    try:
        buttons = host_ui.get_buttons()
        if any(getattr(b, "label", None) == "Leaderboard" for b in buttons):
            _install_timer = None
            return
        host_ui.set_buttons(
            buttons
            + [
                baclassic.HostUIButton(
                    label="Leaderboard",
                    browse=LeaderboardRoute().browse(),
                )
            ]
        )
        _install_timer = None
    except Exception as exc:
        print(f"[host_ui] failed to install Leaderboard button (will retry): {exc}")


def _install() -> None:
    global _install_timer
    classic = babase.app.classic
    if classic is None:
        return
    host_ui = classic.host_ui
    host_ui.stats_page = CardinalStatsPage()
    host_ui.handler = CardinalHostUIHandler()
    # Keep a strong ref to AppTimer so Ballistica doesn't GC it before it fires.
    try:
        with babase.ContextRef.empty():
            _install_timer = babase.AppTimer(1.0, _install_buttons, repeat=True)
    except Exception:
        _install_buttons()


_install()
