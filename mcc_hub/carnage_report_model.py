"""Models for MCC's Halo 3 multiplayer carnage reports (`mpcarnagereport*.xml`), parsed with pydantic-xml, plus the map
& start time recovered from each game's theater film (`GameMetadata`, a JSON sidecar next to each archived report).

pandas is only needed for the DataFrame helpers (used by `notebooks/Carnage-Report.ipynb`), so it's imported there rather
than slowing down the app's start.
"""

# Delay annotations evaluation to avoid circular imports & allow forward references
from __future__ import annotations

# Standard
import datetime
import pathlib
from typing import TYPE_CHECKING

# External
import pydantic
from pydantic_xml import BaseXmlModel, attr, element

if TYPE_CHECKING:
    import pandas as pd


####################################################################################################
# Simple attribute classes


class GameEnum(BaseXmlModel, tag="GameEnum"):
    value: int = attr(name="mGameEnum")


class IsMatchmakingFlag(BaseXmlModel, tag="IsMatchmaking"):
    value: bool = attr(name="IsMatchmaking")


class HasNetworkMembersInPartyFlag(BaseXmlModel, tag="mHasNetworkMembersInParty"):
    value: bool = attr(name="mHasNetworkMembersInParty")


class PartySizeValue(BaseXmlModel, tag="mPartySize"):
    value: int = attr(name="mPartySize")


class LastMatchIncompleteFlag(BaseXmlModel, tag="mLastMatchIncomplete"):
    value: bool = attr(name="mLastMatchIncomplete")


class IsTeamsEnabledFlag(BaseXmlModel, tag="IsTeamsEnabled"):
    value: bool = attr(name="IsTeamsEnabled")


class HopperIdValue(BaseXmlModel, tag="HopperId"):
    value: int = attr(name="HopperId")


class HopperNameValue(BaseXmlModel, tag="HopperName"):
    value: str = attr(name="HopperName")


class GameTypeNameValue(BaseXmlModel, tag="GameTypeName"):
    value: str = attr(name="GameTypeName")


class GameUniqueIdValue(BaseXmlModel, tag="GameUniqueId"):
    value: str = attr(name="GameUniqueId")


class CustomStat(BaseXmlModel, tag="CustomStat"):
    stat_name: str = attr(name="mStatName")
    value_for_display: str = attr(name="mValueForDisplay")


class CustomStatsBlock(BaseXmlModel, tag="CustomStats"):
    items: list[CustomStat] = element(tag="CustomStat", default_factory=list)


class Medal(BaseXmlModel, tag="Medal"):
    medal_id: int = attr(name="mId")
    count: int = attr(name="mCount")


class MedalsCountBlock(BaseXmlModel, tag="MedalsCount"):
    items: list[Medal] = element(tag="Medal", default_factory=list)


####################################################################################################
# Player classes


class Player(BaseXmlModel, tag="Player"):
    xbox_user_id: str = attr(name="mXboxUserId")
    is_guest: bool = attr(name="isGuest")
    game_mode: int = attr(name="mGameMode")
    gamertag: str = attr(name="mGamertagText")
    clan_tag: str = attr(name="ClantagText")
    emblem_texture_0: int = attr(name="EmblemTexture0")
    emblem_texture_1: int = attr(name="EmblemTexture1")
    emblem_color_0: int = attr(name="EmblemColor0")
    emblem_color_1: int = attr(name="EmblemColor1")
    emblem_color_2: int = attr(name="EmblemColor2")
    nameplate: int = attr(name="Nameplate")
    avatar: int = attr(name="Avatar")
    service_id: str = attr(name="ServiceId")
    team_id: int = attr(name="mTeamId")
    score: int = attr(name="Score")
    standing: int = attr(name="mStanding")
    total_medal_count: int = attr(name="mTotalMedalCount")
    kills: int = attr(name="mKills")
    deaths: int = attr(name="mDeaths")
    assists: int = attr(name="mAssists")
    betrayals: int = attr(name="mBetrayals")
    suicides: int = attr(name="mSuicides")
    most_kills_in_a_row: int = attr(name="mMostKillsInARow")
    seconds_alive: int = attr(name="mSecondsAlive")
    kills_weapon: int = attr(name="mKillsWeapon")
    kills_grenade: int = attr(name="mKillsGrenade")
    kills_melee: int = attr(name="mKillsMelee")
    kills_other: int = attr(name="mKillsOther")
    completed_game: int = attr(name="mCompletedGame")
    seconds_played: int = attr(name="mSecondsPlayed")
    killed_most_player_index: int = attr(name="mKilledMostPlayerIndex")
    killed_most_player_count: int = attr(name="mKilledMostPlayerCount")
    most_killed_by_player_index: int = attr(name="mMostKilledByPlayerIndex")
    most_killed_by_player_count: int = attr(name="mMostKilledByPlayerCount")
    most_used_weapon: int = attr(name="mMostUsedWeapon")
    most_used_weapon_count: int = attr(name="mMostUsedWeaponCount")

    custom_stats_block: CustomStatsBlock = element(tag="CustomStats")
    medals_count_block: MedalsCountBlock = element(tag="MedalsCount")

    @property
    def series(self) -> pd.Series:
        """The player's stats (without the custom stats & medals blocks), one per field."""
        import pandas as pd
        return pd.Series(self.model_dump(exclude = {"custom_stats_block", "medals_count_block"}))


class PlayersBlock(BaseXmlModel, tag="Players"):
    items: list[Player] = element(tag="Player", default_factory=list)

    def dataframe(self) -> pd.DataFrame:
        """Every player's `series`, one row each, indexed by gamertag."""
        import pandas as pd
        return pd.DataFrame([player.series for player in self.items]).set_index("gamertag")


####################################################################################################
# Overall carnage report class


class MultiplayerCarnageReport(BaseXmlModel, tag="MultiplayerCarnageReport"):
    game_enum: GameEnum = element(tag="GameEnum")
    is_matchmaking: IsMatchmakingFlag = element(tag="IsMatchmaking")
    has_network_members_in_party: HasNetworkMembersInPartyFlag = element(tag="mHasNetworkMembersInParty")
    party_size: PartySizeValue = element(tag="mPartySize")
    last_match_incomplete: LastMatchIncompleteFlag = element(tag="mLastMatchIncomplete")
    is_teams_enabled: IsTeamsEnabledFlag = element(tag="IsTeamsEnabled")
    hopper_id: HopperIdValue = element(tag="HopperId")
    hopper_name: HopperNameValue = element(tag="HopperName")
    game_type_name: GameTypeNameValue = element(tag="GameTypeName")
    game_unique_id: GameUniqueIdValue = element(tag="GameUniqueId")
    players_block: PlayersBlock = element(tag="Players")
    _file_datetime: datetime.datetime | None = pydantic.PrivateAttr(default=None)

    @classmethod
    def from_path(cls, path: pathlib.Path) -> MultiplayerCarnageReport:
        report = cls.from_xml(path.read_text(encoding="utf-8"))
        report._file_datetime = datetime.datetime.fromtimestamp(path.stat().st_mtime)
        return report

    def players_dataframe(self) -> pd.DataFrame:
        return self.players_block.dataframe().assign(
            game_type = self.game_type_name.value,
            datetime = self._file_datetime,
        )


####################################################################################################
# Extra game metadata (map, start time) recovered from MCC's theater film, saved as a JSON sidecar
# next to each archived report


class GameMetadata(pydantic.BaseModel):
    map_name: str | None = None
    map_code: str | None = None
    map_variant: str | None = None
    film_description: str | None = None
    started_at: datetime.datetime | None = None
    film_file: str | None = None

    @staticmethod
    def sidecar_path(report_path: pathlib.Path) -> pathlib.Path:
        return report_path.with_suffix(".json")

    @classmethod
    def for_report(cls, report_path: pathlib.Path) -> "GameMetadata":
        path = cls.sidecar_path(report_path)
        if path.exists():
            return cls.model_validate_json(path.read_text(encoding="utf-8"))
        return cls()

    def save_for_report(self, report_path: pathlib.Path) -> None:
        self.sidecar_path(report_path).write_text(self.model_dump_json(indent=2), encoding="utf-8")
