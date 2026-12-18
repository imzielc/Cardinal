from time import monotonic
from typing import Any

import bascenev1
from bascenev1._activity import Activity
from bascenev1._coopsession import CoopSession
from bascenev1._gameactivity import GameActivity
from bascenev1lib.game.elimination import EliminationGame

from tiers.engine import show_lobby_tier_badge
from tiers.tracker import tracker
from tournament.match_stats import match_stats
from utilities import server_text
from utilities.endvote import EndVote
from utilities.team_balancer import check_team_balance

from . import patch_method


def _is_casual_game(activity: Any) -> bool:
    from tiers.storage import tiers_enabled
    from tournament.session import TournamentSession

    if not tiers_enabled() or not isinstance(activity, GameActivity):
        return False
    try:
        session = activity.session
    except Exception:
        return False
    if isinstance(session, (TournamentSession, CoopSession)):
        return False
    return True


def _is_tournament_game(activity: Any) -> bool:
    from tournament.session import TournamentSession

    if not isinstance(activity, GameActivity):
        return False
    try:
        return isinstance(activity.session, TournamentSession)
    except Exception:
        return False


@patch_method(Activity, "end", initial=True)
def end(*args, **kwargs):
    if args and _is_casual_game(args[0]):
        results = args[1] if len(args) > 1 else kwargs.get("results")
        tracker.set_outcome(args[0], results)
    elif args and _is_tournament_game(args[0]) and match_stats.active:
        results = args[1] if len(args) > 1 else kwargs.get("results")
        match_stats.on_round_end(results)
    # if there is an end vote ongoing, just close it.
    EndVote.end()
    # balance teams if needed.
    check_team_balance()


@patch_method(Activity, "on_begin", initial=True)
def on_begin(*args, **kwargs):
    # make our server text.
    server_text.make_server_text()
    # don't allow player's to start endvote if the game just started, for that. log the time.
    EndVote.relaxation = monotonic() + 60  # don't allow for initial 60 seconds

    # we need to store what activity it is, so we can avoid counting kills in the wrong activity for tournament matches.
    activity = bascenev1.getactivity()
    actlow = str(activity).lower()
    if "elimination" in actlow:
        bascenev1.is_elimination = True
    elif "scorescreen" not in actlow:
        bascenev1.is_elimination = False

    if _is_casual_game(activity):
        tracker.reset(activity)
        show_lobby_tier_badge(activity)
    elif _is_tournament_game(activity):
        match_stats.on_round_begin(activity)
    if isinstance(activity, GameActivity):
        from server.status import server_status_store

        server_status_store.update(activity)


@patch_method(GameActivity, "handlemessage")
def game_handlemessage(self, msg: Any) -> Any:
    if isinstance(msg, bascenev1.PlayerDiedMessage) and (tracker.active or match_stats.active):
        try:
            victim = msg.getplayer(self.playertype)
            killer = msg.getkillerplayer(self.playertype)
            how_val = getattr(msg.how, "value", str(msg.how))
            if tracker.active:
                tracker.on_player_died(
                    victim=victim,
                    killer=killer,
                    killed=msg.killed,
                    how_value=how_val,
                    activity=self,
                )
            if match_stats.active:
                match_stats.on_player_died(
                    victim=victim,
                    killer=killer,
                    killed=msg.killed,
                    activity=self,
                )
        except Exception:
            pass
    return game_handlemessage.original(self, msg)


@patch_method(EliminationGame, "on_player_leave")
def on_player_leave(self, player):
    # balance the lives if the player had any.
    if player.lives > 0:
        from utilities.lives_balancer import balance_lives

        balance_lives(self, player)
    # return original method result
    return on_player_leave.original(self, player)
