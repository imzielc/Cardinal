from bascenev1lib.game.elimination import Player, EliminationGame

def balance_lives(self: EliminationGame, player: Player):
    """ balance lives of a player across his teammates."""
    team = player.team
    players_count = len(team.players)
    if players_count < 1:
        return
    for index in range(player.lives):
        teammate = team.players[index % players_count]
        was_dead = teammate.lives == 0
        teammate.lives += 1
        if was_dead and not self._solo_mode:
            self.spawn_player(teammate)
            if teammate.icons:
                if teammate.icons[0].node.getnodetype() == "image":
                    teammate.icons[0].node.color = (1, 1, 1)
                teammate.icons[0]._name_text.opacity = 1.0
    self._update_icons()