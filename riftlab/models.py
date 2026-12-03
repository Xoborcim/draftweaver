import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

MatchId = Annotated[str, Field(pattern=r"^[A-Z0-9]+_[0-9]+$", max_length=64)]
Ids = TypeAdapter(list[MatchId])
NonNegative = Annotated[int, Field(ge=0)]
EpochMillis = Annotated[int, Field(ge=0, le=253402300799999)]


class RiotModel(BaseModel):
    model_config = ConfigDict(strict=True, hide_input_in_errors=True)


class Account(RiotModel):
    puuid: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{78}$")]
    gameName: str | None = None
    tagLine: str | None = None


class Metadata(RiotModel):
    matchId: MatchId
    participants: list[str]


class Participant(RiotModel):
    participantId: Annotated[int, Field(gt=0)]
    puuid: str | None = None
    teamId: int | None = None
    championId: NonNegative | None = None
    championName: str | None = None
    teamPosition: str | None = None
    individualPosition: str | None = None
    win: bool | None = None
    gameEndedInEarlySurrender: bool | None = None
    kills: NonNegative | None = None
    deaths: NonNegative | None = None
    assists: NonNegative | None = None
    totalMinionsKilled: NonNegative | None = None
    neutralMinionsKilled: NonNegative | None = None
    goldEarned: NonNegative | None = None
    totalDamageDealtToChampions: NonNegative | None = None
    placement: NonNegative | None = None


class MatchInfo(RiotModel):
    queueId: NonNegative
    mapId: NonNegative | None = None
    gameMode: str | None = None
    gameVersion: str | None = None
    gameCreation: EpochMillis | None = None
    gameStartTimestamp: EpochMillis | None = None
    gameEndTimestamp: EpochMillis | None = None
    gameDuration: NonNegative | None = None
    participants: Annotated[list[Participant], Field(min_length=1)]


class Match(RiotModel):
    metadata: Metadata
    info: MatchInfo


class Position(RiotModel):
    x: int
    y: int


class Snapshot(RiotModel):
    participantId: Annotated[int, Field(gt=0)]
    minionsKilled: NonNegative | None = None
    jungleMinionsKilled: NonNegative | None = None
    totalGold: NonNegative | None = None
    xp: NonNegative | None = None
    level: NonNegative | None = None
    position: Position | None = None


class TimelineEvent(RiotModel):
    type: str
    timestamp: NonNegative


class ChampionKill(TimelineEvent):
    victimId: Annotated[int, Field(gt=0)]
    killerId: NonNegative | None = None
    position: Position | None = None


class Frame(RiotModel):
    timestamp: NonNegative
    participantFrames: dict[str, Snapshot]
    events: list[dict]


class TimelineInfo(RiotModel):
    frames: Annotated[list[Frame], Field(min_length=1)]


class Timeline(RiotModel):
    metadata: Metadata
    info: TimelineInfo


def detail_from(raw: bytes, match_id: str):
    model = Match.model_validate_json(raw)
    info = model.info
    ids = [player.participantId for player in info.participants]
    if model.metadata.matchId != match_id or len(set(ids)) != len(ids):
        raise ValueError("match identity or participant IDs are inconsistent")
    listed = {value for value in model.metadata.participants if value and value != "BOT"}
    observed = {player.puuid for player in info.participants if player.puuid and player.puuid != "BOT"}
    if not observed <= listed:
        raise ValueError("participant PUUIDs differ from match metadata")
    return model


def timeline_from(raw: bytes, match_id: str):
    model = Timeline.model_validate_json(raw)
    if model.metadata.matchId != match_id:
        raise ValueError("timeline match identity differs")
    deaths = []
    previous = -1
    for index, frame in enumerate(model.info.frames):
        if frame.timestamp < previous:
            raise ValueError("timeline timestamps regress")
        previous = frame.timestamp
        if any(key != str(snapshot.participantId) for key, snapshot in frame.participantFrames.items()):
            raise ValueError("timeline participant frame keys are inconsistent")
        for offset, event in enumerate(frame.events):
            validated = TimelineEvent.model_validate(event)
            if validated.type == "CHAMPION_KILL":
                deaths.append((index, offset, ChampionKill.model_validate(event)))
    return model, deaths


def match_basics(info: MatchInfo):
    version = re.match(r"^(\d+)\.(\d+)(?:\.|$)", info.gameVersion or "")
    patch = tuple(map(int, version.groups())) if version else None
    started = info.gameStartTimestamp or info.gameCreation or None
    source = "reported_start" if info.gameStartTimestamp else "creation" if started else None
    if info.gameDuration is None or (not patch and not info.gameEndTimestamp):
        duration, duration_source = None, None
    elif patch and patch < (11, 20) and not info.gameEndTimestamp:
        duration, duration_source = info.gameDuration / 1000, "legacy_milliseconds"
    else:
        duration, duration_source = info.gameDuration, "reported_seconds"
    flags = [p.gameEndedInEarlySurrender for p in info.participants]
    remake = True if True in flags else False if all(flag is False for flag in flags) else None
    return (".".join(map(str, patch)) if patch else None, started, source, duration, duration_source, remake)
