"""regular commands."""

from __future__ import annotations

import bascenev1

from server.clients import Client, all_clients, fetch_client

from . import on_command


@on_command(name="/list", aliases=["/ls"])
def list(client: Client):
    """shows the client, a list of players."""
    heads = "{0:^16}{1:^15}{2:^15}\n"
    sep = "--------------------------------------------------------------\n"
    string = heads.format("Name", "Client ID", "Index ID") + sep
    listed = set()
    if session := bascenev1.get_foreground_host_session():
        for index, player in enumerate(session.sessionplayers):
            listed.add(player.inputdevice.client_id)
            string += heads.format(
                player.getname(True, True), player.inputdevice.client_id, index
            )
    for i in bascenev1.get_game_roster()[1:]:
        if i["client_id"] not in listed:
            string += heads.format(i["display_string"], i["client_id"], "<in lobby>")
    client.success(string)


@on_command(name="/stats", aliases=["/rank"], usage="/rank [client id]")
def show_stats(client: Client, args: list[str]) -> None:
    """shows the client's or target's tier, rating, archetype, and season info."""
    import time
    from tiers.schema import Tier, next_tier_fields, s_tier_cutoff
    from tiers.storage import tier_storage, tiers_enabled

    if not tiers_enabled():
        client.error("Tier system is currently disabled.")
        return

    target = fetch_client(args[0]) if args else client
    if target is None:
        client.error("No client with that id. Use /list to see the ids.")
        return

    season = tier_storage.get_season_snapshot()
    days_left = max(0, int((season.ends_at - time.time()) // 86400))
    p = tier_storage.get_player(target.account_id)
    prefix = f"{target.name}: " if target is not client else ""
    if p is None:
        client.error(
            f"{prefix}Tier [U] | Play 5 rated matches (3+ players) to calibrate. (Season {season.season_id}, {days_left}d left)"
        )
        return
    if p.tier == Tier.U:
        client.send(
            f"{prefix}Tier [U] | Calibration: {p.games_played}/5 | W-L: {p.wins}-{p.losses} | Season {season.season_id} ({days_left}d left)",
            sender="tier",
        )
        return
    streak_part = f" | Streak: {p.streak}" if p.streak >= 2 else ""
    nxt = next_tier_fields(p, s_tier_cutoff(season.players))
    nxt_part = (
        f" | +{nxt['next_tier_points']} to [{nxt['next_tier']}]"
        if nxt["next_tier"]
        else ""
    )
    message = (
        f"{prefix}Tier [{p.tier}] | Rating: {int(p.rating)}{nxt_part} | {p.archetype}"
        f" | W-L: {p.wins}-{p.losses}{streak_part}"
        f" | S{season.season_id} ({days_left}d left)"
    )
    client.send(message, sender="tier")


@on_command(name="/top", aliases=["/lb", "/leaderboard"])
def show_leaderboard(client: Client) -> None:
    """shows the top 5 players in the current tier season."""
    import time
    from tiers.storage import tier_storage, tiers_enabled

    if not tiers_enabled():
        client.error("Tier system is currently disabled.")
        return

    season = tier_storage.get_season_snapshot()
    days_left = max(0, int((season.ends_at - time.time()) // 86400))
    top = tier_storage.top_players(limit=5)
    if not top:
        client.error(f"No ranked players yet in Season {season.season_id}.")
        return
    lines = [f"Top Players — Season {season.season_id} ({days_left}d left)"]
    for i, p in enumerate(top, start=1):
        tag_str = f" ({p.tag})" if p.tag and p.tag != p.name else ""
        lines.append(f"{i}. [{p.tier}] {p.name}{tag_str} — {int(p.rating)} ({p.archetype})")
    client.success("\n".join(lines))


@on_command(name="/pb", aliases=["/ac", "/id"], usage="/pb [client id]")
def show_account_id(client: Client, args: list[str]):
    """Shows the client's or target's account ID."""
    target = fetch_client(args[0]) if args else client
    if target is None:
        client.error("No client with that id. Use /list to see the ids.")
        return
    client.send(target.account_id, sender=f"{target.name}'s ID")


@on_command(name="/pm", aliases=["/dm"], usage="/pm <client id> <message>")
def private_message(client: Client, target: Client, message: str):
    """Sends a private message to target client."""
    if target is None:
        client.error("No client with that id. Use /list to see the ids.")
        return
    name = f"{client.name} (pvt)"
    target.send(message, sender=name)
    client.send(message, sender=name)


@on_command(name="/ping", aliases=["/ms"])
def show_ping(client: Client):
    """shows the client's ping"""
    message = f"Your ping: {client.ping} ms"
    client.send(message)


@on_command(name="/pingall", aliases=["/msall"])
def show_all_pings(client: Client):
    """shows all the connected clients' ping"""
    text_format = "{}'s ping: {} ms"
    for _client in all_clients():
        client.send(text_format.format(_client.name, _client.ping))

@on_command(name="/character", aliases=["/char", "/c"], usage="/character list (to see index of available characters) or /character <index>)")
def character(client: Client, args: list[str]):
    """ changes the character to the one specified."""
    characters = [
        "Spaz",
        "Zoe",
        "Snake Shadow",
        "Kronk",
        "Mel",
        "Jack Morgan",
        "Santa Claus",
        "Frosty",
        "Bones",
        "Bernard",
        "Pascal",
        "Taobao Mascot",
        "B-9000",
        "Agent Johnson",
        "Grumbledorf",
        "Pixel",
        "Easter Bunny",
    ]
    if args[0].lower() in ["l", "list"]:
        for index, char in enumerate(characters):
            client.send(f"{index+1}: {char}")
        client.send("Type /character <index> to change your character.")
        return

    idx = int(args[0])
    if idx < 1 or idx > len(characters):
        client.error(f"Choose a number between 1 and {len(characters)}.")
        return
    new_character = characters[idx - 1]
    session = bascenev1.get_foreground_host_session()
    if session is None:
        return
    for player in session.sessionplayers:
        if player.inputdevice.client_id == client.client_id:
            # set in session (for as long as the session goes on.)
            player.setdata(player.sessionteam, new_character, player.color, player.highlight)
            activityplayer = getattr(player, "activityplayer", None)
            if activityplayer is None:
                return
            activityplayer.character = new_character
            actor = getattr(activityplayer, "actor", None)
            if actor is None or not getattr(actor, "node", None):
                return
            # set in player spaz node for instant change.
            with bascenev1.get_foreground_host_activity().context:
                appearances = bascenev1.app.classic.spaz_appearances
                appearance = appearances[new_character]
                node = actor.node
                node.color_texture = bascenev1.gettexture(appearance.color_texture)
                node.color_mask_texture = bascenev1.gettexture(appearance.color_mask_texture)
                node.head_mesh = bascenev1.getmesh(appearance.head_mesh)
                node.torso_mesh = bascenev1.getmesh(appearance.torso_mesh)
                node.pelvis_mesh = bascenev1.getmesh(appearance.pelvis_mesh)
                node.upper_arm_mesh = bascenev1.getmesh(appearance.upper_arm_mesh)
                node.forearm_mesh = bascenev1.getmesh(appearance.forearm_mesh)
                node.hand_mesh = bascenev1.getmesh(appearance.hand_mesh)
                node.upper_leg_mesh = bascenev1.getmesh(appearance.upper_leg_mesh)
                node.lower_leg_mesh = bascenev1.getmesh(appearance.lower_leg_mesh)
                node.toes_mesh = bascenev1.getmesh(appearance.toes_mesh)
                node.style = appearance.style

                player.set_icon_info(appearance.icon_texture, appearance.icon_mask_texture, player.color, player.highlight)
                if hasattr(player.activityplayer, "icons") and player.activityplayer.icons:
                    player.activityplayer.icons[0].node.texture = bascenev1.gettexture(appearance.icon_texture) 
                    player.activityplayer.icons[0].node.tint_texture = bascenev1.gettexture(appearance.icon_mask_texture)
                client.success(f"Changed character to {new_character}")
                break
