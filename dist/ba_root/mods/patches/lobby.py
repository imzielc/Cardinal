from datetime import datetime

import babase
import bascenev1
from baclassic._appsubsystem import ClassicAppSubsystem

from server.clients import Client
from server.storage import MODS_DIR
from tournament import seasons

from . import patch_method

LOG_FILE = MODS_DIR / "server.log"
_logged_joins: set[tuple[int, str]] = set()


def log(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = f"[{timestamp}] {message}"
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(message + "\n")


@patch_method(bascenev1._session.Session, "on_player_request", initial=True)
def on_player_request(self, player: bascenev1.SessionPlayer) -> bool:
    cid = player.inputdevice.client_id
    aid = player.get_account_id() or ""
    client = Client(cid, aid)
    key = (cid, aid)
    if key not in _logged_joins:
        _logged_joins.add(key)
        try:
            name = player.getname(True, True)
        except Exception:
            name = aid or f"client-{cid}"
        try:
            addr = client.address
        except Exception:
            addr = ""
        try:
            uuid = client.public_uuid
        except Exception:
            uuid = ""
        log(f"{name} ({aid}) joined (Addr: {addr}, uuid: {uuid})")
    if not client.authenticity:
        auth_code = client.get_auth_code()
        client.error(f"Your auth code is: {auth_code}\nPlease enter in chat to verify.")
        return False
    return on_player_request.result


@patch_method(bascenev1._session.Session, "on_player_leave", initial=True)
def on_player_leave(self, player: bascenev1.SessionPlayer) -> None:
    identifier = self._player_requested_identifiers.get(player.id)
    if identifier and int(seasons.active_season):
        from tournament.manager import manager

        manager.handle_player_leave(identifier)
    if identifier:
        from tiers.tracker import tracker
        from tournament.session import TournamentSession

        if not isinstance(self, TournamentSession):
            tracker.on_player_leave(identifier)


def _install_v2_auth_handler() -> None:
    classic = babase.app.classic
    if classic is None:
        return
    prev_handler = classic.v2_auth_handler

    async def v2_auth_handler(
        request: ClassicAppSubsystem.V2AuthRequest,
    ) -> ClassicAppSubsystem.V2AuthResponse:
        response = await prev_handler(request)
        if response.allow:
            log(f"{request.account_tag} ({request.account_id}) authenticated")
        return response

    classic.v2_auth_handler = v2_auth_handler


_install_v2_auth_handler()
