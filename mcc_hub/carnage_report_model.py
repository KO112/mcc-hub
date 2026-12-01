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
import typing

# External
import pydantic
import pydantic_xml

if typing.TYPE_CHECKING:
    import pandas as pd


####################################################################################################
# Simple attribute classes


class GameEnum(pydantic_xml.BaseXmlModel, tag="GameEnum"):
    value: int = pydantic_xml.attr(name="mGameEnum")


class IsMatchmakingFlag(pydantic_xml.BaseXmlModel, tag="IsMatchmaking"):
    value: bool = pydantic_xml.attr(name="IsMatchmaking")


class HasNetworkMembersInPartyFlag(pydantic_xml.BaseXmlModel, tag="mHasNetworkMembersInParty"):
    value: bool = pydantic_xml.attr(name="mHasNetworkMembersInParty")


class PartySizeValue(pydantic_xml.BaseXmlModel, tag="mPartySize"):
    value: int = pydantic_xml.attr(name="mPartySize")


class LastMatchIncompleteFlag(pydantic_xml.BaseXmlModel, tag="mLastMatchIncomplete"):
    value: bool = pydantic_xml.attr(name="mLastMatchIncomplete")


class IsTeamsEnabledFlag(pydantic_xml.BaseXmlModel, tag="IsTeamsEnabled"):
    value: bool = pydantic_xml.attr(name="IsTeamsEnabled")


class HopperIdValue(pydantic_xml.BaseXmlModel, tag="HopperId"):
    value: int = pydantic_xml.attr(name="HopperId")


class HopperNameValue(pydantic_xml.BaseXmlModel, tag="HopperName"):
    value: str = pydantic_xml.attr(name="HopperName")


class GameTypeNameValue(pydantic_xml.BaseXmlModel, tag="GameTypeName"):
    value: str = pydantic_xml.attr(name="GameTypeName")


class GameUniqueIdValue(pydantic_xml.BaseXmlModel, tag="GameUniqueId"):
    value: str = pydantic_xml.attr(name="GameUniqueId")


class CustomStat(pydantic_xml.BaseXmlModel, tag="CustomStat"):
    stat_name: str = pydantic_xml.attr(name="mStatName")
    value_for_display: str = pydantic_xml.attr(name="mValueForDisplay")


class CustomStatsBlock(pydantic_xml.BaseXmlModel, tag="CustomStats"):
    items: list[CustomStat] = pydantic_xml.element(tag="CustomStat", default_factory=list)


class Medal(pydantic_xml.BaseXmlModel, tag="Medal"):
    medal_id: int = pydantic_xml.attr(name="mId")
    count: int = pydantic_xml.attr(name="mCount")


class MedalsCountBlock(pydantic_xml.BaseXmlModel, tag="MedalsCount"):
    items: list[Medal] = pydantic_xml.element(tag="Medal", default_factory=list)


####################################################################################################
# Player classes


class Player(pydantic_xml.BaseXmlModel, tag="Player"):
    xbox_user_id: str = pydantic_xml.attr(name="mXboxUserId")
    is_guest: bool = pydantic_xml.attr(name="isGuest")
    game_mode: int = pydantic_xml.attr(name="mGameMode")
    gamertag: str = pydantic_xml.attr(name="mGamertagText")
    clan_tag: str = pydantic_xml.attr(name="ClantagText")
    emblem_texture_0: int = pydantic_xml.attr(name="EmblemTexture0")
    emblem_texture_1: int = pydantic_xml.attr(name="EmblemTexture1")
    emblem_color_0: int = pydantic_xml.attr(name="EmblemColor0")
    emblem_color_1: int = pydantic_xml.attr(name="EmblemColor1")
    emblem_color_2: int = pydantic_xml.attr(name="EmblemColor2")
    nameplate: int = pydantic_xml.attr(name="Nameplate")
    avatar: int = pydantic_xml.attr(name="Avatar")
    service_id: str = pydantic_xml.attr(name="ServiceId")
    team_id: int = pydantic_xml.attr(name="mTeamId")
    score: int = pydantic_xml.attr(name="Score")
    standing: int = pydantic_xml.attr(name="mStanding")
    total_medal_count: int = pydantic_xml.attr(name="mTotalMedalCount")
    kills: int = pydantic_xml.attr(name="mKills")
    deaths: int = pydantic_xml.attr(name="mDeaths")
    assists: int = pydantic_xml.attr(name="mAssists")
    betrayals: int = pydantic_xml.attr(name="mBetrayals")
    suicides: int = pydantic_xml.attr(name="mSuicides")
    most_kills_in_a_row: int = pydantic_xml.attr(name="mMostKillsInARow")
    seconds_alive: int = pydantic_xml.attr(name="mSecondsAlive")
    kills_weapon: int = pydantic_xml.attr(name="mKillsWeapon")
    kills_grenade: int = pydantic_xml.attr(name="mKillsGrenade")
    kills_melee: int = pydantic_xml.attr(name="mKillsMelee")
    kills_other: int = pydantic_xml.attr(name="mKillsOther")
    completed_game: int = pydantic_xml.attr(name="mCompletedGame")
    seconds_played: int = pydantic_xml.attr(name="mSecondsPlayed")
    killed_most_player_index: int = pydantic_xml.attr(name="mKilledMostPlayerIndex")
    killed_most_player_count: int = pydantic_xml.attr(name="mKilledMostPlayerCount")
    most_killed_by_player_index: int = pydantic_xml.attr(name="mMostKilledByPlayerIndex")
    most_killed_by_player_count: int = pydantic_xml.attr(name="mMostKilledByPlayerCount")
    most_used_weapon: int = pydantic_xml.attr(name="mMostUsedWeapon")
    most_used_weapon_count: int = pydantic_xml.attr(name="mMostUsedWeaponCount")

    custom_stats_block: CustomStatsBlock = pydantic_xml.element(tag="CustomStats")
    medals_count_block: MedalsCountBlock = pydantic_xml.element(tag="MedalsCount")

    @property
    def series(self) -> pd.Series:
        """The player's stats (without the custom stats & medals blocks), one per field."""
        import pandas as pd
        return pd.Series(self.model_dump(exclude = {"custom_stats_block", "medals_count_block"}))


class PlayersBlock(pydantic_xml.BaseXmlModel, tag="Players"):
    items: list[Player] = pydantic_xml.element(tag="Player", default_factory=list)

    def dataframe(self) -> pd.DataFrame:
        """Every player's `series`, one row each, indexed by gamertag."""
        import pandas as pd
        return pd.DataFrame([player.series for player in self.items]).set_index("gamertag")


####################################################################################################
# Overall carnage report class


class MultiplayerCarnageReport(pydantic_xml.BaseXmlModel, tag="MultiplayerCarnageReport"):
    game_enum: GameEnum = pydantic_xml.element(tag="GameEnum")
    is_matchmaking: IsMatchmakingFlag = pydantic_xml.element(tag="IsMatchmaking")
    has_network_members_in_party: HasNetworkMembersInPartyFlag = pydantic_xml.element(tag="mHasNetworkMembersInParty")
    party_size: PartySizeValue = pydantic_xml.element(tag="mPartySize")
    last_match_incomplete: LastMatchIncompleteFlag = pydantic_xml.element(tag="mLastMatchIncomplete")
    is_teams_enabled: IsTeamsEnabledFlag = pydantic_xml.element(tag="IsTeamsEnabled")
    hopper_id: HopperIdValue = pydantic_xml.element(tag="HopperId")
    hopper_name: HopperNameValue = pydantic_xml.element(tag="HopperName")
    game_type_name: GameTypeNameValue = pydantic_xml.element(tag="GameTypeName")
    game_unique_id: GameUniqueIdValue = pydantic_xml.element(tag="GameUniqueId")
    players_block: PlayersBlock = pydantic_xml.element(tag="Players")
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
