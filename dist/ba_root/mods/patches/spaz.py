from collections.abc import Sequence
from typing import Any

import bascenev1
from bascenev1lib.actor import playerspaz

from tiers.engine import attach_tier_badge
from tiers.tracker import tracker
from tournament.match_stats import match_stats

from . import patch_method


@patch_method(playerspaz.PlayerSpaz, "__init__", initial=True)
def new_init(
    self,
    player: bascenev1.Player,
    *,
    color: Sequence[float] = (1.0, 1.0, 1.0),
    highlight: Sequence[float] = (0.5, 0.5, 0.5),
    character: str = "Spaz",
    cloud_spaz_def: bascenev1.SpazDef | None = None,
    powerups_expire: bool = True,
):
    """modified constructor of PlayerSpaz class."""
    attach_tier_badge(self, player)


@patch_method(playerspaz.PlayerSpaz, "handlemessage")
def new_handlemessage(self, msg: Any) -> Any:
    if isinstance(msg, bascenev1.HitMessage) and (tracker.active or match_stats.active):
        victim = self.getplayer(bascenev1.Player)
        attacker = msg.get_source_player(bascenev1.Player)
        if victim and attacker:
            v_sp = getattr(victim, "sessionplayer", None)
            a_sp = getattr(attacker, "sessionplayer", None)
            if v_sp and a_sp:
                v_aid = v_sp.get_account_id()
                a_aid = a_sp.get_account_id()
                hit_type = str(getattr(msg, "hit_type", ""))
                same_team = victim.team is attacker.team
                if tracker.active:
                    tracker.on_hit(
                        victim_aid=v_aid,
                        attacker_aid=a_aid,
                        hit_type=hit_type,
                        same_team=same_team,
                    )
                if match_stats.active:
                    match_stats.on_hit(
                        victim_aid=v_aid,
                        attacker_aid=a_aid,
                        hit_type=hit_type,
                        same_team=same_team,
                    )
    return new_handlemessage.original(self, msg)
