# Cardinal Bombsquad Server Scripts
- **Script version**: 1.8.10
- **Protocol version**: 57 (default; editable in `config.toml` — older clients below the host protocol won't be allowed to join)
- **Runtime**: Python 3.14 via `uv`

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
[![Discord](https://img.shields.io/badge/Discord-Join%20Chat-7289DA?style=for-the-badge&logo=discord&logoColor=white&labelColor=7289DA)](https://discord.gg/uGqhNWpWPY)

---

## Installation

### Quick one-line installation
```bash
curl -fsSL https://install.thecardinal.workers.dev | bash
```

### Manual setup
1. Change into the directory:
   ```bash
   cd Cardinal
   ```
2. Configure settings in `mods_config.json` and `config.toml`.
3. Open a tmux session (recommended for persistent background execution):
   ```bash
   tmux
   ```
4. Run the server (auto-downloads the matching Linux `x86_64` or `arm64` headless binary on first start):
   ```bash
   ./bombsquad_server
   ```
   To force re-downloading a newer headless build for the same version:
   ```bash
   ./bombsquad_server --uh
   ```

---

## Discord Bot Integration
- Runs the Discord bot as an isolated process, so it never touches the game's frame budget and survives game restarts.
- All tournament posts (brackets, results, standings, registrations, announcements) are published directly by the bot using channel IDs — no webhooks needed.
- Configure the bot under the `discord` section of `mods_config.json`:

| Key | What it does |
|---|---|
| `enable` | Turns the bot on or off |
| `token` | Discord bot token |
| `owner_id` | Bot owner's Discord user ID (top authority, can't be revoked) |
| `port` | Game server's socket port (default `9001`) |
| `bot_port` | Bot's wake-up port for receiving game events (default `9002`) |
| `staff_channel_id` | Channel where held posts and ready panels appear |
| `brackets_channel_id` | Bracket images and private match threads |
| `dashboard_channel_id` | Player rankings and group standings |
| `results_channel_id` | Match result cards with MVP and box score |
| `registrations_channel_id` | Registration confirmation cards |
| `announcements_channel_id` | Live match announcements and captain lists |
| `highlights_channel_id` | Optional tier calibration / promotion / demotion feed |
| `status_channel_id` | Optional live auto-edited server status card |
| `hold_hours` | Auto-publish delay for held posts (default `3`, `0` disables) |
| `invite_expire_hours` | Registration invitation expiry window |

### Bot Permissions
- **Guild-level**: `Manage Roles`, `Manage Channels`, `Kick Members`, `Ban Members`, `Read Message History`, `Send Messages`, `Attach Files`, `Embed Links`, `Use Application Commands`.
- **Registration & brackets channels**: `Manage Threads`, `Create Private Threads`, `Send Messages in Threads`, `Send Messages`, `Attach Files`.
- **Staff / dashboard / results / announcements / highlights / status channels**: `Send Messages`, `Read Message History`, `Attach Files`.

The bot's own role needs to be positioned above any role it creates (`Participant`, `Team`, `Group`, `Tier S`–`Tier D`).

---

## General Bot Commands
- `/cmd <command>`: Sends a chat command to the game server (admin+, also checked against your in-game authority level).
- `/say <message>`: Broadcasts a chat message directly into the game (admin+).
- `/list`: Shows the players currently inside the server.
- `/rank [user]`: Shows a player's current casual tier, rating, record, K/D, and playstyle.
- `/leaderboard`: Shows the top 10 ranked players in the active tier season.
- `/owner <user>`: Grants or revokes server owner permissions.
- `/admin <user>`: Grants or revokes server admin permissions.
- `/announce <channel> <message> [role]`: Sends a bot-authored message to any channel or thread. Optional single role ping.
- `/ssh <command>`: Runs a shell command on the host in the project root (leader only, 30s timeout).
- `/bot-restart` / `/bot-stop` / `/api-restart`: Manage the detached bot and API processes.

The bot's presence automatically updates every 30 seconds to show online player count, current map, or live tournament match.

---

## Account Linking
Before registering for a tournament or checking `/rank`, link your Discord account to your BombSquad account (one-time, persists across seasons):

1. Run `/account link` in Discord. The bot replies with a 6-digit code.
2. Join the game server and run `/link <code>` in chat.
3. Done.

Commands under `/account`:
- `/account link`: Issues a 6-digit link code.
- `/account status`: Shows your linked in-game account details.
- `/account unlink`: Removes your link (blocked while on a tournament team; use `/tournament leave` first).
- `/account whois <user>` (admin): Shows a Discord user's linked in-game account.
- `/account set <user> <account_id>` (leader): Replaces a linked user's in-game account.

---

## Tournament System

Cardinal runs automated tournaments managed from Discord with durable storage, private team/match threads, live ready checks, swap votes, bench substitutions, and generated bracket/result graphics.

### Channel Setup
Set these channel IDs in `mods_config.json` under `discord`:
- **`brackets_channel_id`**: Bracket images and match threads.
- **`results_channel_id`**: Match result cards (scores, MVP, top performers).
- **`dashboard_channel_id`**: Player rankings and group standings.
- **`registrations_channel_id`**: Registration confirmation cards.
- **`announcements_channel_id`**: Match announcements and captain lists.
- **`staff_channel_id`**: Held posts review and staff ready panels.
- **`highlights_channel_id`** *(optional)*: Casual tier calibration, promotion, and demotion cards.
- **`status_channel_id`** *(optional)*: Single live server status card updated every 30 seconds.

### Registration Flow
1. Post a registration panel with `/tournament register-panel`. It stays live across the season and updates automatically.
2. Players click **Register**. Solo teams register immediately; multi-player teams ask the captain to select teammates.
3. A private team thread is created with roster, expiry countdown, and Accept/Decline buttons.
4. Once all main members accept, the team is `REGISTERED` and a confirmation card posts to the registrations channel.
5. Device UUIDs are baselined automatically on each player's first `/ready` in-game.

### Bench, Swaps & Waitlist
- **Waitlist**: When registrations are closed, the panel becomes **Join Waitlist**. If a team expires or drops before start, the oldest waitlisted team promotes automatically.
- **Bench**: Captains can add bench players (`/tournament bench-add` / `bench-remove`) and request a match substitution with `/tournament bench-activate` (6h auto-accept if the replaced main doesn't respond).
- **Permanent swaps**: Leaders can open a 48h community vote via `/tournament swap`. Open votes show a live Approve/Reject tally.

### Match Threads & Round Releases
- When a round starts, each match gets a private thread in `brackets_channel_id` with both teams added and a live ready/match status card.
- Rounds completing during the day queue quietly until the nightly release window (12:00 AM – 8:00 AM IST). Leaders can skip the wait with `/tournament release`.
- **Single Elimination**: Group stage (when team count divides cleanly) into knockout brackets with a 3rd-place match. Minimum 4 teams.
- **Double Elimination**: Winners, Losers (with drop connectors), and Grand Final (with automatic reset if the losers champion wins). Minimum 4 teams.

### Staff Review (Held Posts)
When `staff_channel_id` and `hold_hours > 0` are set, bracket images and captain lists wait in the staff channel with **Send now** / **Cancel** buttons for staff (admins & leaders) before auto-publishing after `hold_hours`. Set `hold_hours: 0` to publish immediately.

### Tournament Commands
- `/tournament create <type> <series> [mode]` (leader): Create a season (`SOLO`/`DUO`/`TRIO`/`SQUAD`, `BO1`/`BO3`/`BO5`/`BO7`, `SINGLE_ELIMINATION`/`DOUBLE_ELIMINATION`).
- `/tournament register-panel` (leader): Post the live registration panel.
- `/tournament registrations <open/close>` (leader): Open or close signups.
- `/tournament start` (leader): Generate brackets and start the season.
- `/tournament list` (leader): List playable matches in active rounds.
- `/tournament teams`: List registered teams and status.
- `/tournament invite <user>` (captain): Invite a teammate.
- `/tournament leave`: Leave or dissolve your team.
- `/tournament bench-add` / `bench-remove` / `bench-activate` (captain): Manage bench players and match subs.
- `/tournament bench-force` (leader): Force a bench substitution.
- `/tournament swap` (leader): Open a 48h permanent swap vote.
- `/tournament release` (leader): Release a queued round immediately.
- `/tournament extend <hours>` (leader): Extend pending invitation deadlines.
- `/tournament waitlist` (leader): List waitlisted teams.
- `/tournament start-match` (leader, with match autocomplete): Force-start a match once both teams have at least 1 ready player.
- `/tournament win` (leader, with match autocomplete): Manually award a match win.
- `/tournament uuid-accept` / `uuid-reject` (leader): Resolve flagged device UUID changes.
- `/tournament cancel` (leader): Cancel the active season and clean up threads/roles.

### In-Game Player Commands
- `/link <code>`: Redeem a Discord link code.
- `/ready`: Ready up for your pending match (also baselines your device UUID).
- `/mpause`: Request a match pause (both captains must agree).
- `/rank` (`/stats`) and `/top` (`/lb`): Check casual tier ratings and leaderboard.

---

## Tier System
- Automated casual skill tiers (`S`, `A`, `B`, `C`, `D`, `U`) running on non-tournament rounds with 3+ players.
- Overhead tier badges in-game, 2-month Tier Seasons with soft downward reset, and inactivity decay for A/S.
- Optional Discord role sync (`tiers.role_sync: true`) and promotion/demotion feed (`discord.highlights_channel_id`).

---

## Updating the Server
The server checks for updates on the current git branch 30 seconds after every start (`git pull --ff-only`). Changes apply on the next restart.

- Toggle via `auto_pull` in `mods_config.json` (defaults to `true`).
- For instant updates: `/ssh command: git pull --ff-only` then `/cmd command: /quit`.
