"""api envelopes and request bodies. domain types live in tournament/schema.py."""

from dataclasses import dataclass, field

from server.enums import SeriesType, TournamentMode, TournamentStage, TournamentType
from tiers.schema import PlayerTierSchema
from tournament.schema import BaseSchema, PlacementSchema, RoundSchema


@dataclass
class HealthResponse(BaseSchema):
    status: str = ""
    public_url: str = ""


@dataclass
class LoginRequest(BaseSchema):
    secret_code: str = ""


@dataclass
class LoginResponse(BaseSchema):
    token: str = ""
    kind: str = ""


@dataclass
class OkResponse(BaseSchema):
    ok: bool = False


@dataclass
class DiscordUrlResponse(BaseSchema):
    url: str = ""


@dataclass
class WhoAmIResponse(BaseSchema):
    logged_in: bool = False
    kind: str = ""
    is_admin: bool = False
    discord_id: str | None = None
    discord_name: str | None = None
    discord_avatar: str | None = None
    linked: bool = False
    account_id: str | None = None
    expires_at: int = 0


@dataclass
class LinkRequestResponse(BaseSchema):
    code: str = ""
    expires_at: float = 0.0
    instruction: str = ""


@dataclass
class RefreshResponse(BaseSchema):
    token: str = ""
    kind: str = ""
    is_admin: bool = False
    expires_at: int = 0


@dataclass
class SeasonDetailResponse(BaseSchema):
    """response for GET /v1/seasons/{season_id}"""
    season_id: str = ""
    series: SeriesType = SeriesType.BO3
    type: TournamentType = TournamentType.SOLO
    mode: TournamentMode = TournamentMode.SINGLE
    stage: TournamentStage = TournamentStage.NONE
    created_at: str = ""
    completed_at: str = ""
    participant_role_id: int = 0
    champion: str = ""
    team_count: int = 0
    is_active: bool = False
    registrations_open: bool = False
    placements: list[PlacementSchema] | None = None


@dataclass
class HallOfFameEntry(BaseSchema):
    season_id: str = ""
    series: SeriesType = SeriesType.BO3
    type: TournamentType = TournamentType.SOLO
    mode: TournamentMode = TournamentMode.SINGLE
    created_at: str = ""
    completed_at: str = ""
    champion: str = ""
    team_count: int = 0
    placements: list[PlacementSchema] = field(default_factory=list)


@dataclass
class HallOfFameResponse(BaseSchema):
    entries: list[HallOfFameEntry] = field(default_factory=list)


@dataclass
class RoundsResponse(BaseSchema):
    season_id: str = ""
    mode: str = ""
    started: bool = False
    status: str = ""
    active_rounds: list[str] = field(default_factory=list)
    pending_round_start: list[dict] = field(default_factory=list)
    rounds: dict[str, dict[str, RoundSchema]] = field(default_factory=dict)


@dataclass
class LinksResponse(BaseSchema):
    links: dict[str, str] = field(default_factory=dict)
    pending_codes: int = 0


@dataclass
class WinResponse(BaseSchema):
    ok: bool = False
    message: str = ""
    match: dict | None = None


@dataclass
class UuidUpdateRequest(BaseSchema):
    uuid: str = ""


@dataclass
class TiersResponse(BaseSchema):
    season_id: str = ""
    started_at: float = 0.0
    ends_at: float = 0.0
    enabled: bool = False
    players: list[PlayerTierSchema] = field(default_factory=list)


@dataclass
class TeamRecordResponse(BaseSchema):
    team_id: str = ""
    wins: int = 0
    losses: int = 0
    matches: list[dict] = field(default_factory=list)


@dataclass
class MyTeamResponse(BaseSchema):
    active: bool = False
    season_id: str = ""
    has_team: bool = False
    team: dict | None = None


@dataclass
class MyWaitlistResponse(BaseSchema):
    active: bool = False
    season_id: str = ""
    in_waitlist: bool = False
    entry: dict | None = None
    position: int | None = None


@dataclass
class TeamCreateRequest(BaseSchema):
    team_name: str = ""
    invited_member_ids: list[str] = field(default_factory=list)


@dataclass
class TeamMemberRequest(BaseSchema):
    discord_id: str = ""


@dataclass
class TeamMutationResponse(BaseSchema):
    ok: bool = False
    message: str = ""
    action: str = ""
    team: dict | None = None
    entry: dict | None = None


@dataclass
class SeasonOverviewResponse(BaseSchema):
    season: dict = field(default_factory=dict)
    teams: list[dict] = field(default_factory=list)
    rounds: dict = field(default_factory=dict)
    group_stage: dict | None = None
    placements: list[dict] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    waitlist: list[dict] = field(default_factory=list)


@dataclass
class TierSeasonsResponse(BaseSchema):
    active_season: str = ""
    seasons: list[dict] = field(default_factory=list)


@dataclass
class ServerStatusResponse(BaseSchema):
    online: bool = False
    active_tournament: str = ""
    tiers_enabled: bool = False
    active_tier_season: str = ""
    ranked_players: int = 0
    party_name: str = ""
    max_players: int = 0
    player_count: int = 0
    players: list[dict] = field(default_factory=list)
    map: str = ""
    mode: str = ""
    active_match: str = ""
    updated_at: float = 0.0


@dataclass
class PlayerProfileResponse(BaseSchema):
    account_id: str = ""
    name: str = ""
    tag: str = ""
    tier_season: str = ""
    tier: dict | None = None
    tournaments: list[dict] = field(default_factory=list)
