"""Watch MCC's temp folder & archive every new carnage report (plus map info from its theater film).

MCC overwrites a single `mpcarnagereport*.xml` file (whose name changes between game builds) after every game.
Each new report is copied into `./data/carnage-reports` as `<original-name>_<game-end-stamp>.xml`, de-duplicated by `GameUniqueId`.
If a matching theater film is found, a `.json` sidecar with the map name/variant & game start time is written next to it.
Reports moved into `./data/carnage-reports/archive` (by hand) are left out of the stats, but still count as seen,
  so they aren't copied back while MCC still has them.

Can be run standalone (`python -m mcc_hub.carnage_report_tracker`), but is normally started as a background thread by `app.py`.
"""

# Standard
import datetime
import logging
import pathlib
import re
import shutil
import threading
import time
import xml.etree.ElementTree as ET

# Internal
from . import carnage_report_model as model
from . import paths

logger = logging.getLogger("carnage_tracker")

WATCH_DIR = pathlib.Path.home() / "AppData/LocalLow/MCC/Temporary"
REPORTS_DIR = paths.DATA_DIR / "carnage-reports"
ARCHIVE_DIR = REPORTS_DIR / "archive"  # Reports left out of the stats (moved here by hand)
REPORT_GLOB = "mpcarnagereport*.xml"
FILM_GLOB = "UserContent/*/Movie/*.mov"

POLL_INTERVAL = 2.0
STABLE_SECONDS = 2.0
FILM_MATCH_WINDOW = 180.0  # Max seconds between the report & film being written
STAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"
ARCHIVE_NAME_RE = re.compile(r"^(?P<stem>.+)_(?P<stamp>\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)$")
GAME_ID_RE = re.compile(rb'<GameUniqueId GameUniqueId="([^"]*)"')
GAME_TYPE_RE = re.compile(rb'<GameTypeName GameTypeName="([^"]*)"')

# Halo 3 internal scenario names -> display names
# Film files only keep the first 7 characters (e.g. "asq_warehou_6671299C_6ACDA250.mov" -> Foundry)
HALO3_MAPS = {
    "armory": "Rat's Nest",
    "bunkerworld": "Standoff",
    "chill": "Narrows",
    "chillout": "Cold Storage",
    "construct": "Construct",
    "cyberdyne": "The Pit",
    "deadlock": "High Ground",
    "descent": "Assembly",
    "docks": "Longshore",
    "fortress": "Citadel",
    "ghosttown": "Ghost Town",
    "guardian": "Guardian",
    "isolation": "Isolation",
    "lockout": "Blackout",
    "midship": "Heretic",
    "riverworld": "Valhalla",
    "s3d_avalanche": "Diamondback",
    "s3d_edge": "Edge",
    "s3d_reactor": "Reactor",
    "s3d_turf": "Icebox",
    "s3d_waterfall": "Waterfall",
    "salvation": "Epitaph",
    "sandbox": "Sandbox",
    "shrine": "Sandtrap",
    "sidewinder": "Avalanche",
    "snowbound": "Snowbound",
    "spacecamp": "Orbital",
    "warehouse": "Foundry",
    "zanzibar": "Last Resort",
}
FILM_NAME_RE = re.compile(r"^[a-z]+_(?P<code>.+)_[0-9A-F]{8}_[0-9A-F]{8}$")

# e.g. "TG2v2 TS on TG2v2 Amplified, Monday October 12, 2026 23:07:58"
FILM_DESC_RE = re.compile(rb"([ -~]+), [A-Za-z]+ ([A-Za-z]+ \d{1,2}, \d{4} \d{2}:\d{2}:\d{2})")


####################################################################################################
# Archive helpers


def archive_name(src: pathlib.Path, ended_at: datetime.datetime) -> pathlib.Path:
    """`mpcarnagereport1_3528_0_0 (2).xml` -> `mpcarnagereport1_3528_0_0_2026-10-27_12-34-56.xml`"""
    stem = re.sub(r"\s*\(\d+\)$", "", src.stem).replace(" ", "_")
    return REPORTS_DIR / f"{stem}_{ended_at.strftime(STAMP_FORMAT)}{src.suffix.lower() or '.xml'}"


def game_ended_at(report_path: pathlib.Path) -> datetime.datetime:
    """Archived reports carry the game-end time in their name; otherwise fall back to the mtime."""
    match = ARCHIVE_NAME_RE.match(report_path.stem)
    if match:
        return datetime.datetime.strptime(match["stamp"], STAMP_FORMAT)
    return datetime.datetime.fromtimestamp(report_path.stat().st_mtime).replace(microsecond=0)


def read_game_id(path: pathlib.Path) -> str | None:
    """A report's GameUniqueId, read straight from the XML (faster than parsing it)."""
    match = GAME_ID_RE.search(path.read_bytes())
    return match[1].decode() if match else None


def archived_game_ids() -> set[str]:
    """The IDs of every game already archived, including the ones moved into ARCHIVE_DIR."""
    ids = set()
    for path in [*REPORTS_DIR.glob("*.xml"), *ARCHIVE_DIR.glob("*.xml")]:
        try:
            if game_id := read_game_id(path):
                ids.add(game_id)
        except OSError:
            logger.exception("Couldn't read %s", path)
    return ids


####################################################################################################
# Theater film matching (gives us the map & start time, which the carnage report lacks)


def map_display_name(code: str) -> str:
    """A Halo 3 map's name from its scenario code, which may be cut to 7 characters (see HALO3_MAPS)."""
    for scenario, name in HALO3_MAPS.items():
        if scenario[:len(code)] == code and (len(code) >= 7 or scenario == code):
            return name
    return code.replace("_", " ").title()


def parse_film(film_path: pathlib.Path, game_type: str | None) -> model.GameMetadata | None:
    """Read map/start info from a film's header; returns None if it's not for this game type."""
    header = film_path.read_bytes()[:1024]
    meta = model.GameMetadata(film_file=film_path.name)

    if match := FILM_NAME_RE.match(film_path.stem):
        meta.map_code = match["code"]
        meta.map_name = map_display_name(match["code"])

    if match := FILM_DESC_RE.search(header):
        description = match[1].decode("ascii", errors="replace")
        meta.film_description = match[0].decode("ascii", errors="replace")
        prefix = f"{game_type} on "
        if game_type and description.lower().startswith(prefix.lower()):
            meta.map_variant = description[len(prefix):]
        elif game_type:
            return None
        elif " on " in description:
            meta.map_variant = description.rsplit(" on ", 1)[1]
        try:
            meta.started_at = datetime.datetime.strptime(match[2].decode(), "%B %d, %Y %H:%M:%S")
        except ValueError:
            pass

    return meta


def find_film_metadata(report_path: pathlib.Path, ended_at: datetime.datetime) -> model.GameMetadata | None:
    """Map & start time info for a report, from the theater film saved closest to when its game ended (within FILM_MATCH_WINDOW)
          that matches its game type."""
    match = GAME_TYPE_RE.search(report_path.read_bytes())
    game_type = match[1].decode() if match else None
    end_ts = ended_at.timestamp()

    candidates = []
    for film in WATCH_DIR.glob(FILM_GLOB):
        try:
            delta = abs(film.stat().st_mtime - end_ts)
        except OSError:
            continue
        if delta <= FILM_MATCH_WINDOW:
            candidates.append((delta, film))

    for _, film in sorted(candidates):
        try:
            if meta := parse_film(film, game_type):
                return meta
        except OSError:
            logger.exception("Couldn't read film %s", film)
    return None


####################################################################################################
# Watcher


def wait_until_stable(path: pathlib.Path, stable_seconds: float = STABLE_SECONDS, timeout: float = 30.0) -> bool:
    """Whether the file stops changing for `stable_seconds` within `timeout` (False if it disappears)."""
    start = time.time()
    last_sig = None
    stable_since = None

    while time.time() - start < timeout:
        try:
            stat = path.stat()
        except OSError:
            return False

        sig = (stat.st_mtime, stat.st_size)
        if sig == last_sig and stat.st_size > 0:
            stable_since = stable_since or time.time()
            if time.time() - stable_since >= stable_seconds:
                return True
        else:
            stable_since = None
            last_sig = sig

        time.sleep(0.25)

    return False


class CarnageReportTracker:
    """Polls MCC's temp folder, archiving each new report, then its film's map info once that's written."""
    def __init__(self):
        """Starts with nothing seen; `run` loads the archived game IDs."""
        self.seen: dict[pathlib.Path, tuple[float, int]] = {}
        self.known_ids: set[str] = set()
        # Archived reports still waiting for their theater film: path -> give-up time
        self.pending_films: dict[pathlib.Path, float] = {}

    def archive(self, report: pathlib.Path) -> pathlib.Path | None:
        """Copy a report into the archive (if it's a game we haven't seen). Returns the new path."""
        ET.parse(report)  # Raises if the file is only partially written
        game_id = read_game_id(report)
        if not game_id or game_id in self.known_ids:
            return None

        ended_at = game_ended_at(report)
        dest = archive_name(report, ended_at)
        dest.parent.mkdir(parents=True, exist_ok=True)  # In case the folder was deleted or renamed since
        shutil.copy2(report, dest)
        self.known_ids.add(game_id)
        logger.info("Archived %s -> %s", report.name, dest.name)

        self.pending_films[dest] = ended_at.timestamp() + FILM_MATCH_WINDOW
        return dest

    def resolve_pending_films(self) -> None:
        """Look for the films of recently archived reports, giving up on each after FILM_MATCH_WINDOW."""
        for dest, give_up_at in list(self.pending_films.items()):
            try:
                meta = find_film_metadata(dest, game_ended_at(dest))
            except OSError:
                logger.exception("Film lookup failed for %s", dest.name)
                meta = None

            if meta:
                try:
                    meta.save_for_report(dest)
                    logger.info("Saved map info for %s: %s (%s)", dest.name, meta.map_name, meta.map_variant)
                except OSError:  # E.g. the report was moved or deleted meanwhile: give up on it rather than retry forever
                    logger.exception("Couldn't save map info for %s", dest.name)
            if meta or time.time() > give_up_at:
                del self.pending_films[dest]

    def poll_once(self) -> None:
        """Archive any report that changed since the last poll (once it's fully written), then look for pending films."""
        for report in WATCH_DIR.glob(REPORT_GLOB):
            try:
                stat = report.stat()
            except OSError:
                continue
            signature = (stat.st_mtime, stat.st_size)
            if self.seen.get(report) == signature:
                continue
            if not wait_until_stable(report):
                continue
            try:
                self.archive(report)
                self.seen[report] = (report.stat().st_mtime, report.stat().st_size)
            except (OSError, ET.ParseError) as e:
                logger.warning("Couldn't archive %s yet: %s", report.name, e)

        self.resolve_pending_films()

    def run(self, stop_event: threading.Event | None = None) -> None:
        """Poll every POLL_INTERVAL seconds until `stop_event` is set (or forever without one)."""
        stop_event = stop_event or threading.Event()
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        self.known_ids = archived_game_ids()
        logger.info("Watching %s -> %s (%d games archived)", WATCH_DIR, REPORTS_DIR, len(self.known_ids))

        while not stop_event.is_set():
            try:
                self.poll_once()
            except Exception:
                logger.exception("Watcher error")
            stop_event.wait(POLL_INTERVAL)


def start_in_background() -> threading.Event:
    """Start the tracker in a daemon thread; set the returned event to stop it."""
    stop_event = threading.Event()
    threading.Thread(target=CarnageReportTracker().run, args=(stop_event,), name="carnage-tracker", daemon=True).start()
    return stop_event


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        CarnageReportTracker().run()
    except KeyboardInterrupt:
        pass
