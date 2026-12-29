# Ballistica 1.8.10 Migration & Handoff

Branch: `dev-1.8.x` (branched from `main` at `d25dbae`).
`main` remains on 1.7.61 untouched.

## What is already done on `dev-1.8.x`

- Replaced `dist/bombsquad_headless` (Linux x86_64) and `dist/bombsquad_headless_arm` (Linux Arm64) with stock `1.8.10` binaries from `https://files.ballistica.net/bombsquad/builds/old/`.
- Replaced `dist/ba_data` with stock `1.8.10` `dist/ba_data`, preserving `dist/ba_data/python/mods_config_template.json`.
- Replaced `bombsquad_server` with `1.8.10` `bombsquad_server` (keeping `--exec` and `logging.getLevelNamesMapping()`), and re-applied Cardinal's customizations:
  - `#!/usr/bin/env -S uv run python -OB` shebang
  - `LD_LIBRARY_PATH` setup for `uv`-managed Python
  - `is_aarch()` / `./bombsquad_headless_arm` selection
  - `TOURNAMENT_MATCH` guard setting `immediate = False` in the `unclean_exit_minutes` block
- Updated `.python-version` to `3.14` and `pyproject.toml` to `requires-python = ">=3.14"`, `pydantic>=2.14.3`, `requests>=2.34.2`.
- Removed `dist/ba_root/mods/utilities/character_chooser.py` (community mod, not worth porting to `1.8.10` `_lobby.Chooser`).
- Confirmed zero `mods/` imports exist inside `dist/ba_data/python/` and zero `depsets` references exist inside `dist/ba_root/mods/`.

## Python & package versions (Python 3.14)

`1.8.10` requires Python 3.14.

| Package | Version | Where used |
| :--- | :--- | :--- |
| `pydantic` | `>=2.14.3` | `pyproject.toml` |
| `requests` | `>=2.34.2` | `pyproject.toml` |
| `aiohttp` | `>=3.14.5` | API subprocess (`uv`) |
| `discord.py` | `>=2.7.1` | Bot subprocess (`uv`) |
| `Pillow` | `>=13.0.0` | Graphics subprocess (`uv`) |

When migrating, check `dist/ba_root/mods/discord_bot/launcher.py`, `api/` launcher, and `tournament/graphics/runner.py` if any version pin or install command needs updating. Also run `uv sync` / `uv lock` on the VPS or Python 3.14 environment once the migration is ready.

## `config.toml` settings to add on deployment

`1.8.10` natively supports legacy gameplay physics in `config.toml` (wired in `baclassic/_servermode.py`):

```toml
legacy_spaz_physics = true
allow_punch_grab = true
```

No custom C++ patch is needed for either of those.

## Replacing the 2 custom C++ engine hooks

Only two non-vanilla engine symbols are used anywhere in `dist/ba_root/mods/`:

1. `bascenev1._hooks.on_client_joined` (`dist/ba_root/mods/patches/lobby.py:43`)
2. `_bascenev1.get_client_ip` (`dist/ba_root/mods/server/clients.py:87`)

Both can be replaced with the stock `babase.app.classic.v2_auth_handler` in `dist/ba_data/python/baclassic/_appsubsystem.py`:

- Assign an async handler matching `Callable[[ClassicAppSubsystem.V2AuthRequest], Awaitable[ClassicAppSubsystem.V2AuthResponse]]`.
- `V2AuthRequest` provides:
  - `account_id` (`a-XXX`)
  - `account_tag`
  - `account_create_time`
  - `account_total_active_days`
  - `app_instance_signature`
  - `address_signature` (use in place of raw IP for join logging / duplicate detection)
  - `device_signature` (abstract device identifier)
- Return `V2AuthResponse(allow=True/False, error_message=...)`.
- Cache the request fields by `account_id` (or log directly inside the handler) before the client enters the server, then remove the `on_client_joined` patch and `_bascenev1.get_client_ip` call.

Note: `address_signature` is not a raw IP address. Update any log format or ban/check logic that assumed an IP string.

## Verified `1.7.61` -> `1.8.10` changes affecting `dist/ba_root/mods/`

### Must fix (likely to break or regress)

1. **`dist/ba_root/mods/patches/spaz.py` (`bascenev1lib/actor/playerspaz.py`)**
   - `PlayerSpaz.__init__` added `cloud_spaz_def: bs.SpazDef | None = None` and initializes `_turbo_filter_times`, `_turbo_filter_time_bucket`, `_turbo_filter_counts`.
   - `PlayerSpaz` now overrides `on_jump_press`, `on_pickup_press`, `on_hold_position_press`, `on_punch_press`, `on_bomb_press`, and `on_run` for turbo filtering.
   - Because `patches/spaz.py` uses `initial=True` on `__init__`, make sure its signature accepts `*args, **kwargs` or matches the new `cloud_spaz_def` parameter.

2. **Custom engine hooks (`patches/lobby.py`, `server/clients.py`)**
   - Stock `1.8.10` binaries do not have `bascenev1._hooks.on_client_joined` or `_bascenev1.get_client_ip`.
   - Migrate both to `babase.app.classic.v2_auth_handler` (see above).

### Verify during porting (minor or internal changes)

- **Community minigames** (`alliance_elimination.py`, `laser_tracer.py`, `volleyball.py`): left in place for now because `getmesh`, `getsound`, `gettexture`, and `bs._map.register_map` still exist in `1.8.10`. Drop them if smoke-testing shows they need heavy updates.

- **`bascenev1/_session.py`**: `Session.__init__` dropped the `depsets` parameter. `TournamentSession` calls `super().__init__()` with no args, so no change needed there, though verify any custom `Session` subclasses.
- **`bascenev1/_stats.py`**: Multi-kill / kill / score strings moved to `_classicassets.strings.game.*`, and kill messages use `_message_icon(killer)`. Verify `patches/stats.py` (`player_scored`, `submit_kill`, `ScoreScreenActivity.on_begin`).
- **`bascenev1/_activitytypes.py`**: `ScoreScreenActivity._custom_continue_message` accepts `babase.Lstr | babase.LangStr | None`; `on_begin` uses `_classicassets.strings.game.*`.
- **`bascenev1lib/actor/powerupbox.py`**: Textures/sounds moved to `_classicassets` / `_commonassets`. `patches/powerup.py` still wraps `__init__` and `get_default_powerup_distribution`.
- **`bascenev1lib/game/elimination.py`**: `Icon` uses `depictiondisplay` when `player.get_icon_depiction()` is not None (falls back to `image` with `tint3_color`). `patches/activity.py` patches `EliminationGame.on_player_leave`.
- **`baclassic/_servermode.py`**: `_execute_shutdown` still exists (now uses `_classicassets.strings.server.*`); `patches/server.py` guard still applies cleanly. `ServerController` now passes `classic.allow_punch_grab`, `classic.legacy_spaz_physics`, and `bascenev1.set_host_allow_favorites`.
- **`bascenev1/_multiteamsession.py`**: Added `get_fixed_playlist()` and `allows_tutorial()`, and `get_next_game_description(*, langstr=...)`. `_series_length` is unchanged.
- **`bascenev1/_activity.py` / `bascenev1/_gameactivity.py`**: Verify `patches/activity.py` (`Activity.end`, `Activity.on_begin`, `GameActivity.handlemessage`) against the live `1.8.10` server.

### Worth keeping in mind (new `1.8.10` features, optional later)

- `host_ui_message_from_host` / `host_ui_message_from_client` hooks in `bascenev1._hooks` (custom client UI sent by the server).
- Cloud asset packages and `Depiction` / `SpazDef` support for custom visuals/characters.
- `allow_favorites` in `config.toml`.

## Suggested order for the next conversation

1. Migrate `server/clients.py` and `patches/lobby.py` to `babase.app.classic.v2_auth_handler`.
2. Update `patches/spaz.py` signature for `cloud_spaz_def`.
3. Smoke-test all remaining patches (`activity.py`, `stats.py`, `powerup.py`, `server.py`, `chat.py`, `map.py`) and the 3 community minigames on a `1.8.10` Linux server with Python 3.14.
4. Add `legacy_spaz_physics = true` and `allow_punch_grab = true` to the deployed `config.toml`.
5. Update `uv` lock / subprocess installs (`aiohttp`, `discord.py`, `Pillow`) for Python 3.14.
