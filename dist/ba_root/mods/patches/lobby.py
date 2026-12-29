from datetime import datetime

import babase
import bascenev1
from baclassic._appsubsystem import ClassicAppSubsystem

from server.clients import Client, set_address_signature
from server.storage import MODS_DIR
from tournament import seasons

from . import patch_method

LOG_FILE = MODS_DIR / "server.log"

def log(message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = f"[{timestamp}] {message}"
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(message + "\n")

@patch_method(bascenev1._session.Session, "on_player_request", initial=True)
def on_player_request(self, player: bascenev1.SessionPlayer) -> bool:
    client = Client(player.inputdevice.client_id, player.get_account_id())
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
            set_address_signature(request.account_id, request.address_signature)
            log(
                f"{request.account_tag} ({request.account_id}) "
                f"authenticated (addr_sig: {request.address_signature})"
            )
        return response

    classic.v2_auth_handler = v2_auth_handler


_install_v2_auth_handler()
