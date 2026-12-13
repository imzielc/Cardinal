import os

import bascenev1
from bascenev1._activitytypes import ScoreScreenActivity
from bascenev1._stats import PlayerRecord, Stats

from stats import stats, update_stats
from tiers.engine import process_round
from tiers.tracker import tracker
from tournament.match_stats import match_stats
from tournament.storage import SEASONS_DIR

from . import patch_method


@patch_method(ScoreScreenActivity, "on_begin", initial=True)
def new_on_begin(self) -> None:
    """modified."""
    if os.getenv("TOURNAMENT_MATCH") is not None:
        stats.tournament_path = (
            SEASONS_DIR / os.getenv("TOURNAMENT_MATCH") / "stats.json"
        )
        if hasattr(bascenev1, "is_elimination") and not bascenev1.is_elimination:
            return
        update_stats(self._stats, tournament=True)
        return
    process_round(self._stats, self)


@patch_method(Stats, "player_scored")
def new_player_scored(self, player, base_points: int = 1, **kwargs):
    res = new_player_scored.original(self, player, base_points, **kwargs)
    if not kwargs.get("kill", False):
        if tracker.active:
            tracker.on_objective_score(player)
        if match_stats.active:
            match_stats.on_objective(player)
    return res


@patch_method(PlayerRecord, "submit_kill")
def new_submit_kill(self, showpoints: bool = True) -> None:
    new_submit_kill.original(self, showpoints=showpoints)
    if tracker.active and self._multi_kill_count == 2:
        sp = self._sessionplayer
        if sp is not None and sp.activityplayer is not None:
            tracker.on_multi_kill(sp.activityplayer)
