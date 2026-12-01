"""The MCC Hub's Halo 3 carnage report pages & API: player stats, player pairings, and each game with its clips.

Included in `app.py`, which also runs the report tracker in the background.
"""

# Delay annotations evaluation to allow forward references
from __future__ import annotations

# Standard
import datetime
import itertools
import logging
import pathlib
import typing

# External
import fastapi
import fastapi.responses
import pydantic

# Internal
from . import carnage_games
from . import carnage_report_model as model
from . import clip_library as clips
from . import paths

logger = logging.getLogger("carnage_reports")

PAGE_HTML = paths.STATIC_DIR / "carnage_reports.html"

TEAM_NAMES = ["Red", "Blue", "Green", "Orange", "Purple", "Gold", "Brown", "Pink"]

# Player attributes that aren't meaningful to average (identity, cosmetics, indexes & IDs)
NON_STAT_FIELDS = {
    "xbox_user_id", "is_guest", "game_mode", "gamertag", "clan_tag", "service_id", "team_id",
    "emblem_texture_0", "emblem_texture_1", "emblem_color_0", "emblem_color_1", "emblem_color_2",
    "nameplate", "avatar",
    "killed_most_player_index", "most_killed_by_player_index", "most_used_weapon",
    "seconds_alive", "seconds_played",  # Shown as Life: Average & Percentage instead (LIFE_COLUMNS)
}

# Left out of the Player Stats table (only meaningful per game)
PER_GAME_FIELDS = {"completed_game", "killed_most_player_count", "most_killed_by_player_count", "most_used_weapon_count"}
FIELD_LABELS = {"most_kills_in_a_row": "Kill Streak", "total_medal_count": "Medals"}
TOTAL_FIELDS = ["kills", "assists", "deaths", "total_medal_count", "betrayals", "suicides"]  # The "Totals" group, in order
STAT_FIELDS = [
    name for name, info in model.Player.model_fields.items()
    if info.annotation in (int, "int") and name not in NON_STAT_FIELDS and name not in TOTAL_FIELDS
]
_after_standing = STAT_FIELDS.index("standing") + 1
STAT_FIELDS[_after_standing:_after_standing] = TOTAL_FIELDS  # Where Total Medal Count was

# Kill Streak (which starts the "Life" group) after the "Kills" group
_streak = STAT_FIELDS.pop(STAT_FIELDS.index("most_kills_in_a_row"))
STAT_FIELDS.insert(STAT_FIELDS.index("kills_other") + 1, _streak)


def field_label(field: str) -> str:
    """Nice column names, e.g. "kills_grenade" -> "Grenade Kills", "completed_game" -> "Completed Game"."""
    if field in FIELD_LABELS:
        return FIELD_LABELS[field]
    words = field.split("_")
    if words[0] == "kills" and len(words) > 1:
        words = words[1:] + words[:1]
    return " ".join(word.capitalize() for word in words)


####################################################################################################
# API models


class Column(pydantic.BaseModel):
    """A column of a stats table: its row key, its title, and how the page formats it."""
    key: str
    label: str
    kind: typing.Literal["text", "int", "float", "pct"]
    group: str | None = None  # Shown over the run of columns that share it
    wrap: bool = False        # Whether the title may wrap (only long ones, to keep wide tables narrower)
    mono: bool = False        # Whether the title is in a monospaced font (for formulas like K+A-D)


class StatsTable(pydantic.BaseModel):
    """A table for the page to render: its columns, then one row per player (or pair, or game line)."""
    columns: list[Column]
    rows: list[dict[str, str | int | float | None]]


class TeamScore(pydantic.BaseModel):
    """A team's total score in a game."""
    team_id: int
    name: str
    score: int
    won: bool
    players: list[str]  # Gamertags, highest score first


class PlayerLine(pydantic.BaseModel):
    """How a player did in a game, in brief."""
    gamertag: str
    team: str | None  # Its name, in team games
    standing: int     # 0 = won (or tied for first)
    score: int
    kills: int
    assists: int
    deaths: int


class GameSummary(pydantic.BaseModel):
    """A game in the Games list: when & where it was played, how long it lasted, and who won."""
    game_id: str
    file_name: str
    ended_at: datetime.datetime
    started_at: datetime.datetime | None
    duration_seconds: int
    game_type: str
    map_name: str | None
    map_variant: str | None
    is_matchmaking: bool
    hopper_name: str
    teams_enabled: bool
    incomplete: bool
    player_count: int
    teams: list[TeamScore]
    winners: list[str]
    players: list[str]                # Gamertags, by standing (then score)
    scoreboard: list[PlayerLine]      # By standing (then score)
    session_start: datetime.datetime  # When the session it was played in started (so it identifies the session)
    clip_count: int


class GameClip(pydantic.BaseModel):
    """A clip saved during (or just after) a game."""
    stem: str
    unnamed: bool
    saved_at: datetime.datetime
    offset_seconds: float  # When it was saved, from the start of the game (past the end if saved after the game)


class GameDetail(GameSummary):
    """A single game's page: its summary, every player's stats, and its clips."""
    film_description: str | None
    stats: StatsTable
    clips: list[GameClip]


WindowMode = typing.Literal["games", "sessions", "days", "weeks"]


class StatsResponse(pydantic.BaseModel):
    """The Player Stats or Pairings table, for the games the filters keep."""
    mode: WindowMode
    n: int
    game_count: int
    stats: StatsTable


####################################################################################################
# Games & their clips


def clips_by_game(games: list[carnage_games.LoadedGame]) -> dict[str, list[GameClip]]:
    """The clips recorded in each game (by game ID), oldest first."""
    result: dict[str, list[GameClip]] = {}
    try:
        for path in reversed(clips.list_originals()):  # Newest first
            saved_at = carnage_games.clip_saved_at(path)
            if game := carnage_games.game_at(games, saved_at):
                result.setdefault(game.game_id, []).append(GameClip(
                    stem=path.stem, unnamed=clips.is_unnamed(path.stem), saved_at=saved_at,
                    offset_seconds=(saved_at - game.started_at).total_seconds(),
                ))
    except OSError:
        logger.exception("Couldn't list the clips in %s", clips.CLIPS_DIR)
    return result


def of_game_types(game: carnage_games.LoadedGame, game_types: list[str]) -> bool:
    """Whether the game is of any of `game_types` (any type if none)."""
    return not game_types or game.report.game_type_name.value in game_types


def filter_games(
    games: list[carnage_games.LoadedGame], game_types: list[str], min_minutes: float, min_players: int,
) -> list[carnage_games.LoadedGame]:
    """The games of any of `game_types` (any type if none) that lasted at least `min_minutes`,
          with at least `min_players` in their carnage report."""
    return [
        game for game in games
        if of_game_types(game, game_types) and game.duration_seconds >= min_minutes * 60
        and len(game.players) >= min_players
    ]


####################################################################################################
# Stats


def team_name(team_id: int) -> str:
    """A team's name from its ID (e.g. 0 -> "Red"), or "Team <id>" past the known ones."""
    return TEAM_NAMES[team_id] if 0 <= team_id < len(TEAM_NAMES) else f"Team {team_id}"


def team_scores(game: carnage_games.LoadedGame) -> list[TeamScore]:
    """Each team's total score, highest first, or none if it wasn't a team game."""
    if not game.report.is_teams_enabled.value:
        return []
    scores: dict[int, TeamScore] = {}
    for player in sorted(game.players, key=lambda player: -player.score):
        team = scores.setdefault(player.team_id, TeamScore(
            team_id = player.team_id,
            name = team_name(player.team_id),
            score = 0,
            won = player.standing == 0,
            players = [],
        ))
        team.score += player.score
        team.players.append(player.gamertag)
    return sorted(scores.values(), key=lambda team: (not team.won, -team.score))


def game_summary(game: carnage_games.LoadedGame, cls: type[GameSummary] = GameSummary, **extra) -> GameSummary:
    """A game's summary, as `cls` (e.g. GameDetail, with its extra fields given as `extra`)."""
    report = game.report
    by_standing = sorted(game.players, key=lambda player: (player.standing, -player.score))
    return cls(
        game_id = game.game_id,
        file_name = game.path.name,
        ended_at = game.ended_at,
        started_at = game.meta.started_at,
        duration_seconds = game.duration_seconds,
        game_type = report.game_type_name.value,
        map_name = game.meta.map_name,
        map_variant = game.meta.map_variant,
        is_matchmaking = report.is_matchmaking.value,
        hopper_name = report.hopper_name.value,
        teams_enabled = report.is_teams_enabled.value,
        incomplete = report.last_match_incomplete.value,
        player_count = len(game.players),
        teams = team_scores(game),
        winners = [player.gamertag for player in game.players if player.standing == 0],
        players = [player.gamertag for player in by_standing],
        scoreboard = [
            PlayerLine(
                gamertag=player.gamertag, team=team_name(player.team_id) if report.is_teams_enabled.value else None,
                standing=player.standing, score=player.score, kills=player.kills, assists=player.assists, deaths=player.deaths,
            )
            for player in by_standing
        ],
        **extra,
    )


def kd_ratio(kills: int, deaths: int) -> float:
    """Kills per death, or just the kills when there were no deaths."""
    return kills / deaths if deaths else float(kills)


def stat_column(field: str) -> Column:
    """The "kills_<type>" fields go under a "Kills" group, titled by type alone, the TOTAL_FIELDS under "Totals" & Kill Streak under "Life".
        Titles after Score & Standing can wrap."""
    if field.startswith("kills_"):
        return Column(key=field, label=field.removeprefix("kills_").capitalize(), kind="float", group="Kills", wrap=True)
    group = "Totals" if field in TOTAL_FIELDS else "Life" if field == "most_kills_in_a_row" else None
    return Column(key=field, label=field_label(field), kind="float", group=group, wrap=field not in ("score", "standing"))


LIFE_COLUMNS = [
    Column(key="average_life", label="Average (s)", kind="float", group="Life", wrap=True),
    Column(key="alive_pct", label="Percentage", kind="pct", group="Life", wrap=True),
]

# With the life columns after Kill Streak
STAT_COLUMNS = [
    column for field in STAT_FIELDS
    for column in [stat_column(field), *(LIFE_COLUMNS if field == "most_kills_in_a_row" else [])]
]


def life_stats(players: list[model.Player]) -> dict[str, float | None]:
    """How long each life lasted on average (each player-game has deaths + 1 lives), & how much of the time played was spent alive."""
    alive = sum(player.seconds_alive for player in players)
    played = sum(player.seconds_played for player in players)
    return {
        "average_life": alive / sum(player.deaths + 1 for player in players),
        "alive_pct": alive / played if played else None,
    }


def kill_stats(players: list[model.Player], per: int, prefix: str = "") -> dict[str, float]:
    """K/D & (K+A)/D over all of `players`, and K-D & K+A-D averaged over `per` games."""
    kills, deaths, assists = (sum(getattr(p, field) for p in players) for field in ("kills", "deaths", "assists"))
    return {
        f"{prefix}kd_ratio": kd_ratio(kills, deaths),
        f"{prefix}kd_spread": (kills - deaths) / per,
        f"{prefix}kad_ratio": kd_ratio(kills + assists, deaths),
        f"{prefix}kad_spread": (kills + assists - deaths) / per,
    }


def result_stats(shares: list[float]) -> dict[str, int | float]:
    """Games, outright wins, ties for first & the win rate (with ties as split wins), from each game's `win_share`."""
    return {
        "games": len(shares),
        "wins": sum(share == 1 for share in shares),
        "ties": sum(0 < share < 1 for share in shares),
        "win_rate": sum(shares) / len(shares),
    }


def result_columns(group: str) -> list[Column]:
    """The games, wins, ties & win rate columns, under `group`."""
    return [
        Column(key="games", label="Games", kind="int", group=group),
        Column(key="wins", label="Wins", kind="int", group=group),
        Column(key="ties", label="Ties", kind="int", group=group),
        Column(key="win_rate", label="Win %", kind="pct", group=group),
    ]


RATIO_GROUP = "Ratios & Spreads"
RESULT_FIELDS = {"score", "standing"}  # Shown in the Player Stats table's "Results" group


def kill_columns(prefix: str = "", group: str | None = None) -> list[Column]:
    """The K/D, K-D, (K+A)/D & K+A-D columns, with `prefix` on their keys."""
    labels = {"kd_ratio": "K/D", "kd_spread": "K-D", "kad_ratio": "(K+A)/D", "kad_spread": "K+A-D"}
    return [Column(key=prefix + key, label=label, kind="float", group=group, mono=True) for key, label in labels.items()]


def in_window(games: list[carnage_games.LoadedGame], mode: str, n: int) -> list[carnage_games.LoadedGame]:
    """The games in the last `n` sessions (that have any of `games`), days or weeks, in those modes
          ("games" mode is applied per player or pairing).
        Sessions are worked out from all the games, so filtering can't split one up."""
    if mode == "sessions" and n > 0:
        session_of = carnage_games.session_starts(carnage_games.load_games())
        recent = set(sorted({session_of[game.game_id] for game in games}, reverse=True)[:n])
        return [game for game in games if session_of[game.game_id] in recent]
    if mode in ("days", "weeks") and n > 0:
        cutoff = datetime.datetime.now() - datetime.timedelta(**{mode: n})
        return [game for game in games if game.ended_at >= cutoff]
    return games


def win_share(game: carnage_games.LoadedGame, player: model.Player) -> float:
    """1 for a win, split evenly between the sides tied for first (so a two-way tie is half a win), 0 otherwise."""
    if player.standing != 0:
        return 0
    teams = game.report.is_teams_enabled.value
    return 1 / len({other.team_id if teams else id(other) for other in game.players if other.standing == 0})


def averages_table(games: list[carnage_games.LoadedGame], mode: str, n: int, game_types: list[str]) -> StatsTable:
    """Per-player averages over the window: last `n` games of `game_types` per player,
          or the games of `game_types` in the last `n` sessions/days/weeks (of any type, so the last session is the last one played)."""
    by_player: dict[str, list[model.Player]] = {}
    shares: dict[str, list[float]] = {}
    for game in in_window(games, mode, n):  # Newest first
        if not of_game_types(game, game_types):
            continue
        for player in game.players:
            history = by_player.setdefault(player.gamertag, [])
            if mode != "games" or n <= 0 or len(history) < n:
                history.append(player)
                shares.setdefault(player.gamertag, []).append(win_share(game, player))

    rows = []
    for gamertag, history in by_player.items():
        count = len(history)
        row: dict[str, str | int | float | None] = {
            "gamertag": gamertag,
            **result_stats(shares[gamertag]),
            **kill_stats(history, count),
            **life_stats(history),
        }
        for field in STAT_FIELDS:
            row[field] = sum(getattr(player, field) for player in history) / count
        rows.append(row)

    columns = [
        Column(key="gamertag", label="Player", kind="text"),
        *result_columns("Results"),
        *[column.model_copy(update={"group": "Results"}) for column in STAT_COLUMNS if column.key in RESULT_FIELDS],
        *kill_columns(group=RATIO_GROUP),
        *[column for column in STAT_COLUMNS if column.key not in PER_GAME_FIELDS | RESULT_FIELDS],
    ]
    rows.sort(key=lambda row: (-row["win_rate"], row["gamertag"].lower()))  # The page's default order
    return StatsTable(columns=columns, rows=rows)


PAIRING_FIELDS = ["kills", "assists", "deaths", "score"]  # Averaged per game for each player of a pairing


def pairings_table(games: list[carnage_games.LoadedGame], mode: str, n: int, game_types: list[str]) -> StatsTable:
    """Every two players who were teammates: how they did together & each of them.
        Over the last `n` games per pairing, or games in the last `n` sessions/days/weeks; of `game_types` either way
          (as in `averages_table`)."""
    by_pair: dict[tuple[str, str], list[tuple[model.Player, model.Player]]] = {}
    shares: dict[tuple[str, str], list[float]] = {}
    for game in in_window(games, mode, n):  # Newest first
        if not game.report.is_teams_enabled.value or not of_game_types(game, game_types):
            continue
        for first, second in itertools.combinations(game.players, 2):
            if first.team_id != second.team_id:
                continue
            if first.gamertag.lower() > second.gamertag.lower():
                first, second = second, first
            pair = (first.gamertag, second.gamertag)
            history = by_pair.setdefault(pair, [])
            if mode != "games" or n <= 0 or len(history) < n:
                history.append((first, second))
                shares.setdefault(pair, []).append(win_share(game, first))

    rows = []
    for pair, history in by_pair.items():
        gamertag_1, gamertag_2 = pair
        count = len(history)
        firsts, seconds = [first for first, _ in history], [second for _, second in history]
        row: dict[str, str | int | float | None] = {
            "player_1": gamertag_1,
            "player_2": gamertag_2,
            **result_stats(shares[pair]),
            **kill_stats(firsts + seconds, count),
        }
        for prefix, players in (("p1_", firsts), ("p2_", seconds)):
            row.update(kill_stats(players, count, prefix))
            for field in PAIRING_FIELDS:
                row[prefix + field] = sum(getattr(player, field) for player in players) / count
        rows.append(row)

    columns = [
        Column(key="player_1", label="Player 1", kind="text"),
        Column(key="player_2", label="Player 2", kind="text"),
        *result_columns("Together"),
        *kill_columns(group="Together"),
    ]
    for prefix, group in (("p1_", "Player 1"), ("p2_", "Player 2")):
        columns += kill_columns(prefix, group)
        columns += [Column(key=prefix + field, label=field_label(field), kind="float", group=group) for field in PAIRING_FIELDS]
    rows.sort(key=lambda row: (-row["win_rate"], row["player_1"].lower(), row["player_2"].lower()))  # The page's default order
    return StatsTable(columns=columns, rows=rows)


def game_table(game: carnage_games.LoadedGame) -> StatsTable:
    """Every player's stats in one game."""
    players = game.players

    def gamertag_at(index: int) -> str | None:
        """The gamertag of the player at `index` in the report, if there is one."""
        return players[index].gamertag if 0 <= index < len(players) else None

    rows = []
    for player in players:
        row: dict[str, str | int | float | None] = {
            "gamertag": player.gamertag,
            "clan_tag": player.clan_tag,
            "team": team_name(player.team_id) if game.report.is_teams_enabled.value else None,
            "kd_ratio": kd_ratio(player.kills, player.deaths),
            "kd_spread": player.kills - player.deaths,
            "kad_ratio": kd_ratio(player.kills + player.assists, player.deaths),
            "kad_spread": player.kills + player.assists - player.deaths,
            **{field: getattr(player, field) for field in STAT_FIELDS},
            **life_stats([player]),
            "seconds_alive": player.seconds_alive,
            "seconds_played": player.seconds_played,
            "killed_most": gamertag_at(player.killed_most_player_index),
            "most_killed_by": gamertag_at(player.most_killed_by_player_index),
            "most_used_weapon": player.most_used_weapon,
        }
        rows.append(row)

    # The raw seconds, next to the life columns worked out from them
    stat_columns = [column.model_copy(update={"kind": "int"}) if column.key in STAT_FIELDS else column for column in STAT_COLUMNS]
    after = [column.key for column in stat_columns].index("alive_pct") + 1
    stat_columns[after:after] = [
        Column(key="seconds_alive", label="Seconds Alive", kind="int", group="Life", wrap=True),
        Column(key="seconds_played", label="Seconds Played", kind="int", group="Life", wrap=True),
    ]
    columns = [
        Column(key="gamertag", label="Player", kind="text"),
        Column(key="clan_tag", label="Clan Tag", kind="text"),
        *([Column(key="team", label="Team", kind="text")] if game.report.is_teams_enabled.value else []),
        *[column.model_copy(update={"kind": "int"}) if "spread" in column.key else column for column in kill_columns(group=RATIO_GROUP)],
        *stat_columns,
        Column(key="killed_most", label="Killed Most", kind="text", wrap=True),
        Column(key="most_killed_by", label="Most Killed By", kind="text", wrap=True),
        Column(key="most_used_weapon", label="Most Used Weapon", kind="int", wrap=True),
    ]
    rows.sort(key=lambda row: (row["standing"], -row["score"]))
    return StatsTable(columns=columns, rows=rows)


####################################################################################################
# Routes

router = fastapi.APIRouter()


@router.get("/stats", include_in_schema=False)
@router.get("/pairings", include_in_schema=False)
@router.get("/games", include_in_schema=False)
@router.get("/games/{game_id}", include_in_schema=False)
@router.get("/players/{gamertag}", include_in_schema=False)
def page(game_id: str | None = None, gamertag: str | None = None) -> fastapi.responses.FileResponse:
    """The page routes the path itself (Player Stats, Player Pairings, Games, one game or one player's games)."""
    return fastapi.responses.FileResponse(PAGE_HTML, headers={"Cache-Control": "no-cache"})


@router.get("/api/stats")
def get_stats(
    mode: WindowMode = "games",
    n: int = fastapi.Query(0, ge=0),
    game_type: list[str] = fastapi.Query([]),  # Any of these (repeated), or any type if none
    min_minutes: float = fastapi.Query(0, ge=0),
    min_players: int = fastapi.Query(0, ge=0),
) -> StatsResponse:
    """Each player's averages, over the games in the window the filters pick."""
    games = filter_games(carnage_games.load_games(), [], min_minutes, min_players)  # The game types apply after picking the sessions
    table = averages_table(games, mode, n, game_type)
    game_count = sum(of_game_types(game, game_type) for game in games)
    return StatsResponse(mode=mode, n=n, game_count=game_count, stats=table)


@router.get("/api/pairings")
def get_pairings(
    mode: WindowMode = "games",
    n: int = fastapi.Query(0, ge=0),
    game_type: list[str] = fastapi.Query([]),  # Any of these (repeated), or any type if none
    min_minutes: float = fastapi.Query(0, ge=0),
    min_players: int = fastapi.Query(0, ge=0),
) -> StatsResponse:
    """Each pair of players' stats in the games they played together, over the window the filters pick."""
    games = filter_games(carnage_games.load_games(), [], min_minutes, min_players)  # The game types apply after picking the sessions
    table = pairings_table(games, mode, n, game_type)
    game_count = sum(of_game_types(game, game_type) for game in games)
    return StatsResponse(mode=mode, n=n, game_count=game_count, stats=table)


@router.get("/api/game-types")
def get_game_types() -> list[str]:
    """Every game type in the archive, for the filter."""
    return sorted({game.report.game_type_name.value for game in carnage_games.load_games()}, key=str.lower)


@router.get("/api/games")
def get_games(
    game_type: list[str] = fastapi.Query([]),
    min_minutes: float = fastapi.Query(0, ge=0),
    min_players: int = fastapi.Query(0, ge=0),
    player: str | None = None,
) -> list[GameSummary]:
    """The games (newest first) of any of the game types (all if none), optionally just those `player` (a gamertag, any case) played in."""
    games = carnage_games.load_games()
    game_clips = clips_by_game(games)
    session_of = carnage_games.session_starts(games)
    return [
        game_summary(game, session_start=session_of[game.game_id], clip_count=len(game_clips.get(game.game_id, [])))
        for game in filter_games(games, game_type, min_minutes, min_players)
        if not player or any(p.gamertag.lower() == player.lower() for p in game.players)
    ]


@router.get("/api/games/{game_id}")
def get_game(game_id: str) -> GameDetail:
    """One game in detail, for its page."""
    games = carnage_games.load_games()
    for game in games:
        if game.game_id == game_id:
            game_clips = clips_by_game(games).get(game_id, [])
            return game_summary(
                game, GameDetail, film_description=game.meta.film_description, stats=game_table(game),
                clips=game_clips, clip_count=len(game_clips), session_start=carnage_games.session_starts(games)[game_id],
            )
    raise fastapi.HTTPException(status_code=404, detail="Game not found")
