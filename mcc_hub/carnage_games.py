"""Load the archived Halo 3 carnage reports, and match clips to the games they were recorded in.

Used by `carnage_report_routes.py` (a game's clips) and `app.py` (a clip's game).
A clip is matched by when NVIDIA saved it, i.e. its file's modified time (which renames keep):
  an instant replay ends on the moment it was saved, so that moment falls inside the game, or shortly after it ended
  (the clip then shows how it ended).
"""

# Delay annotations evaluation to allow forward references
from __future__ import annotations

# Standard
import datetime
import logging
import pathlib
import threading

# External
import pydantic

# Internal
from . import carnage_report_tracker as tracker
from . import carnage_report_model as model

logger = logging.getLogger("carnage_games")

SAVED_AFTER_GAME = datetime.timedelta(seconds=60)  # A clip saved this long after a game ended still shows its end

# A longer break between games starts a new session
# Games in a row are usually 1-5 min apart (up to ~25 between some), while separate sessions are hours or days apart,
#   so this allows for a short break without joining separate nights
SESSION_BREAK = datetime.timedelta(minutes=60)


####################################################################################################
# Loading archived reports (cached by file mtime, since parsing is the slow part)


class LoadedGame(pydantic.BaseModel):
    """An archived carnage report, parsed, with its game's end time & the map info from its theater film."""
    model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)

    path: pathlib.Path
    ended_at: datetime.datetime
    report: model.MultiplayerCarnageReport
    meta: model.GameMetadata

    @property
    def game_id(self) -> str:
        """The game's unique ID, from its report."""
        return self.report.game_unique_id.value

    @property
    def players(self) -> list[model.Player]:
        """Everyone in the game, in report order."""
        return self.report.players_block.items

    @property
    def duration_seconds(self) -> int:
        """How long the game lasted: the most time any player played."""
        return max((player.seconds_played for player in self.players), default=0)

    @property
    def started_at(self) -> datetime.datetime:
        """From the theater film when one was found, otherwise worked back from the time played."""
        return self.meta.started_at or self.ended_at - datetime.timedelta(seconds=self.duration_seconds)


_cache: dict[pathlib.Path, tuple[float, float, LoadedGame]] = {}
_cache_lock = threading.Lock()


def load_games() -> list[LoadedGame]:
    """All archived games, newest first."""
    games = {}
    with _cache_lock:
        for path in tracker.REPORTS_DIR.glob("*.xml"):
            sidecar = model.GameMetadata.sidecar_path(path)
            try:
                mtimes = (path.stat().st_mtime, sidecar.stat().st_mtime if sidecar.exists() else 0.0)
                cached = _cache.get(path)
                if cached and cached[:2] == mtimes:
                    game = cached[2]
                else:
                    game = LoadedGame(
                        path = path,
                        ended_at = tracker.game_ended_at(path),
                        report = model.MultiplayerCarnageReport.from_path(path),
                        meta = model.GameMetadata.for_report(path),
                    )
                    _cache[path] = (*mtimes, game)
            except Exception:
                logger.exception("Couldn't load %s", path.name)
                continue
            games.setdefault(game.game_id, game)

        for path in set(_cache) - {game.path for game in games.values()}:
            del _cache[path]

    return sorted(games.values(), key=lambda game: game.ended_at, reverse=True)


####################################################################################################
# Sessions: games played more or less in a row


def session_starts(games: list[LoadedGame]) -> dict[str, datetime.datetime]:
    """When the session each game (by game ID) was played in started, i.e. its first game started.
        A session runs until there's a break of over `SESSION_BREAK` between one game ending and the next starting."""
    result: dict[str, datetime.datetime] = {}
    session_start = session_end = None
    for game in sorted(games, key=lambda game: game.started_at):
        if session_end is None or game.started_at - session_end > SESSION_BREAK:
            session_start, session_end = game.started_at, game.ended_at
        session_end = max(session_end, game.ended_at)  # Reports can overlap (e.g. a game quit early)
        result[game.game_id] = session_start
    return result


####################################################################################################
# Matching clips


def clip_saved_at(clip: pathlib.Path) -> datetime.datetime:
    """When a clip was saved: its file's modified time, which renames keep."""
    return datetime.datetime.fromtimestamp(clip.stat().st_mtime)


def game_at(games: list[LoadedGame], saved_at: datetime.datetime) -> LoadedGame | None:
    """The game a clip saved at `saved_at` was recorded in: the one being played then (the shortest, if reports overlap),
          or failing that the one that had just ended."""
    playing = [game for game in games if game.started_at <= saved_at <= game.ended_at]
    if playing:
        return min(playing, key=lambda game: game.ended_at - game.started_at)
    ended = [game for game in games if game.ended_at < saved_at <= game.ended_at + SAVED_AFTER_GAME]
    return max(ended, key=lambda game: game.ended_at, default=None)
