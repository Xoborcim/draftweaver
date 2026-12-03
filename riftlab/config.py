import getpass
import os
from pathlib import Path
import tomllib
import warnings

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


def default_database():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    standard = (Path(base) if base else Path.home() / ".local" / "share") / "RiftLab" / "riftlab.sqlite3"
    if base and os.name == "nt" and not standard.is_file():
        cached = sorted((Path(base) / "Packages").glob(
            "PythonSoftwareFoundation.Python.*/LocalCache/Local/RiftLab/riftlab.sqlite3"
        ))
        present = [path for path in cached if path.is_file()]
        if len(present) == 1:
            return present[0]
    return standard


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    riot_id: str = "134340#Mog"
    platform: str = "NA1"
    region: str = "americas"
    database: Path = Field(default_factory=default_database)
    primary_role: str = "ADC"
    secondary_role: str = "Support"
    champion_focus: tuple[str, ...] = ("Jhin", "Ashe", "Sivir")

    @field_validator("riot_id")
    @classmethod
    def validate_id(cls, value):
        name, separator, tag = value.strip().rpartition("#")
        if not separator or not name.strip() or not tag.strip() or "#" in name:
            raise ValueError("expected Riot ID in Name#Tag format")
        return f"{name.strip()}#{tag.strip()}"

    @field_validator("region")
    @classmethod
    def validate_region(cls, value):
        if value.lower() not in ("americas", "asia", "europe", "sea"):
            raise ValueError("unsupported Riot routing region")
        return value.lower()

    @field_validator("platform")
    @classmethod
    def validate_platform(cls, value):
        if not value.isascii() or not value.isalnum():
            raise ValueError("expected a Riot platform ID")
        return value.upper()


class Credentials(BaseModel):
    key: SecretStr = Field(repr=False, exclude=True)


def load_settings(path: Path, database: Path | None = None) -> Settings:
    contents = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    settings = Settings.model_validate(contents)
    if database is not None:
        return settings.model_copy(update={"database": database.resolve()})
    location = (path.resolve().parent / settings.database).resolve()
    return settings.model_copy(update={"database": location})


def credentials(prompt: bool) -> Credentials:
    if prompt:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Riot API key (hidden): ").strip()
    else:
        key = os.environ.get("RIOT_API_KEY", "").strip()
    if not key or not key.isascii() or any(ord(char) < 33 or ord(char) > 126 for char in key):
        raise ValueError("Set RIOT_API_KEY locally or use --prompt-key.")
    return Credentials(key=key)
