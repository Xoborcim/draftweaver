"""Centralized Data Dragon asset and metadata service.

Data Dragon is Riot's public, unauthenticated static-data CDN. Requests here never carry the Riot API key or any
other credential: the HTTP client is separate from ``riot.RiotClient``, sends no custom headers, refuses redirects
and only contacts the two documented static hosts. https://developer.riotgames.com/docs/lol#data-dragon

Versioned JSON and images are immutable and cached on disk forever. The version list and queue metadata are
refreshed at most twice a day and fall back to the cached copy when offline. Downloads are deduplicated per
asset and bounded by a semaphore. Missing assets are remembered for the session so the UI can show fallbacks
without repeated network traffic.
"""

from __future__ import annotations

from concurrent.futures import Future
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import httpx


DDRAGON = "https://ddragon.leagueoflegends.com"
STATIC_DOCS = "https://static.developer.riotgames.com/docs/lol"
ALLOWED_HOSTS = {"ddragon.leagueoflegends.com", "static.developer.riotgames.com"}
VERSION = re.compile(r"\d+\.\d+\.\d+\Z")
GAME_VERSION = re.compile(r"(\d+)\.(\d+)(?:\.\d+)*\Z")
KEY = re.compile(r"[A-Za-z0-9_.-]{1,80}\Z")
REFRESH_SECONDS = 12 * 3600
DATA_FILES = {"champion", "item", "summoner", "runesReforged"}
IMAGE_KINDS = {"champion", "splash", "ability", "item", "summoner", "rune", "profileicon", "map"}
ABILITY_SLOTS = {"Q": 0, "W": 1, "E": 2, "R": 3}
# Stat shards are not part of runesReforged.json. Names come from Riot's rune shard descriptions.
STAT_SHARDS = {
    5001: "Health scaling", 5002: "Armor", 5003: "Magic resist", 5005: "Attack speed", 5007: "Ability haste",
    5008: "Adaptive force", 5010: "Move speed", 5011: "Health", 5013: "Tenacity and slow resist",
}
TAG = re.compile(r"<[^>]+>")
ATTRIBUTION = ("RiftLab isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone "
               "officially involved in producing or managing Riot Games properties. Riot Games, and all associated "
               "properties are trademarks or registered trademarks of Riot Games, Inc. Champion, item, rune, spell, "
               "map and profile images are served from Riot's Data Dragon.")


def parse_version(value):
    return tuple(int(part) for part in value.split("."))


def plain(text):
    if not isinstance(text, str):
        return None
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    return re.sub(r"\n{3,}", "\n\n", TAG.sub("", text)).strip()


class DataDragon:
    def __init__(self, root: Path, *, transport=None, clock=time.time, max_concurrent=6, offline=False):
        self.root = Path(root)
        self.clock = clock
        self.offline = offline
        self._client = httpx.Client(transport=transport, timeout=20, follow_redirects=False,
                                    headers={"user-agent": "RiftLab-local-desktop"})
        self._gate = threading.BoundedSemaphore(max_concurrent)
        self._lock = threading.Lock()
        self._inflight: dict[str, Future] = {}
        self._missing: set[str] = set()
        self._memory: dict[str, object] = {}
        self.downloads = 0

    def close(self):
        self._client.close()

    # Network and disk primitives -----------------------------------------------------------------------------
    def _fetch(self, url):
        if self.offline:
            return None
        host = httpx.URL(url).host
        if host not in ALLOWED_HOSTS:
            raise ValueError("Refusing a non-Data-Dragon asset host.")
        with self._gate:
            try:
                response = self._client.get(url)
            except httpx.HTTPError:
                return None
        self.downloads += 1
        if response.status_code == 200:
            return response.content
        return None

    @staticmethod
    def _write(path: Path, body: bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".part-")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(body)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _once(self, key, produce):
        """Run ``produce`` once per key at a time; concurrent callers share the result."""
        with self._lock:
            pending = self._inflight.get(key)
            owner = pending is None
            if owner:
                pending = self._inflight[key] = Future()
        if not owner:
            return pending.result()
        try:
            result = produce()
            pending.set_result(result)
            return result
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)

    def _cached_json(self, relative, url, *, refresh=False):
        path = self.root / relative
        memory_key = str(relative)

        def produce():
            stale = path.is_file() and (refresh and self.clock() - path.stat().st_mtime > REFRESH_SECONDS)
            if path.is_file() and not stale:
                return json.loads(path.read_text(encoding="utf-8"))
            body = self._fetch(url)
            if body is not None:
                try:
                    value = json.loads(body)
                except ValueError:
                    value = None
                if value is not None:
                    self._write(path, body)
                    return value
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

        if memory_key in self._memory and not refresh:
            return self._memory[memory_key]
        value = self._once("json:" + memory_key, produce)
        if value is not None:
            self._memory[memory_key] = value
        return value

    # Versions ------------------------------------------------------------------------------------------------
    def versions(self):
        values = self._cached_json(Path("versions.json"), DDRAGON + "/api/versions.json", refresh=True) or []
        return sorted({value for value in values if isinstance(value, str) and VERSION.fullmatch(value)},
                      key=parse_version, reverse=True)

    def latest(self):
        versions = self.versions()
        return versions[0] if versions else None

    def resolve(self, game_version=None):
        """Map a match gameVersion such as ``16.8.766.8562`` to a Data Dragon version such as ``16.8.1``.

        Data Dragon versions are ``major.minor.n`` and do not equal the build string. The newest Data Dragon
        release with the same major.minor wins. Otherwise the closest earlier patch is used, and a match newer than
        the cached list uses the latest. ``exact`` reports whether the patch itself was found.
        """
        versions = self.versions()
        if not versions:
            return {"version": None, "exact": False, "requested": game_version}
        if isinstance(game_version, str) and VERSION.fullmatch(game_version) and game_version in versions:
            return {"version": game_version, "exact": True, "requested": game_version}
        match = GAME_VERSION.fullmatch(game_version or "") if isinstance(game_version, str) else None
        if not match:
            return {"version": versions[0], "exact": False, "requested": game_version}
        target = int(match[1]), int(match[2])
        same = [value for value in versions if parse_version(value)[:2] == target]
        if same:
            return {"version": same[0], "exact": True, "requested": game_version}
        if target > parse_version(versions[0])[:2]:
            chosen = versions[0]
        else:
            earlier = [value for value in versions if parse_version(value)[:2] < target]
            chosen = earlier[0] if earlier else versions[-1]
        return {"version": chosen, "exact": False, "requested": game_version}

    # Metadata ------------------------------------------------------------------------------------------------
    def data(self, version, name, language="en_US"):
        if name not in DATA_FILES or not VERSION.fullmatch(version or ""):
            raise ValueError("Unknown Data Dragon data file.")
        return self._cached_json(Path("data") / version / f"{name}.json",
                                 f"{DDRAGON}/cdn/{version}/data/{language}/{name}.json")

    def champion_detail(self, version, champion_id):
        if not VERSION.fullmatch(version or "") or not KEY.fullmatch(champion_id or ""):
            raise ValueError("Invalid champion request.")
        return self._cached_json(Path("data") / version / "champion" / f"{champion_id}.json",
                                 f"{DDRAGON}/cdn/{version}/data/en_US/champion/{champion_id}.json")

    def queues(self):
        rows = self._cached_json(Path("queues.json"), STATIC_DOCS + "/queues.json", refresh=True) or []
        return {row["queueId"]: {"map": row.get("map"), "description": (row.get("description") or "").strip()
                                 or None, "notes": row.get("notes")}
                for row in rows if isinstance(row, dict) and isinstance(row.get("queueId"), int)}

    def maps(self):
        rows = self._cached_json(Path("maps.json"), STATIC_DOCS + "/maps.json", refresh=True) or []
        return {row["mapId"]: row.get("mapName") for row in rows if isinstance(row, dict)
                and isinstance(row.get("mapId"), int)}

    def _champions(self, version):
        data = self.data(version, "champion") or {}
        champions = {}
        for entry in (data.get("data") or {}).values():
            if isinstance(entry, dict) and str(entry.get("key", "")).isdigit():
                champions[entry["key"]] = entry
                champions[entry["id"].casefold()] = entry
        return champions

    def champion_entry(self, version, key):
        key = str(key)
        return self._champions(version).get(key if key.isdigit() else key.casefold())

    def _runes(self, version):
        rows = self.data(version, "runesReforged") or []
        result = {}
        for style in rows:
            if not isinstance(style, dict):
                continue
            result[style["id"]] = {"name": style.get("name"), "icon": style.get("icon"), "style": None,
                                   "description": None}
            for slot in style.get("slots") or ():
                for rune in slot.get("runes") or ():
                    result[rune["id"]] = {"name": rune.get("name"), "icon": rune.get("icon"),
                                          "style": style["id"], "description": plain(rune.get("shortDesc"))}
        return result

    def metadata(self, game_version=None):
        resolved = self.resolve(game_version)
        version = resolved["version"]
        if version is None:
            return {**resolved, "available": False, "champions": {}, "items": {}, "summoners": {}, "runes": {},
                    "shards": STAT_SHARDS, "attribution": ATTRIBUTION}
        champions = {}
        for key, entry in self._champions(version).items():
            if key.isdigit():
                champions[key] = {"id": entry["id"], "name": entry.get("name"), "title": entry.get("title"),
                                  "tags": entry.get("tags") or []}
        items = {}
        for key, entry in ((self.data(version, "item") or {}).get("data") or {}).items():
            items[key] = {"name": entry.get("name"), "plaintext": entry.get("plaintext") or None,
                          "description": plain(entry.get("description")),
                          "gold": (entry.get("gold") or {}).get("total"),
                          "into": entry.get("into") or [], "from": entry.get("from") or []}
        summoners = {}
        for entry in ((self.data(version, "summoner") or {}).get("data") or {}).values():
            summoners[str(entry.get("key"))] = {"name": entry.get("name"), "description": plain(entry.get("description"))}
        runes = {str(key): value for key, value in self._runes(version).items()}
        return {**resolved, "available": True, "champions": champions, "items": items, "summoners": summoners,
                "runes": runes, "shards": {str(key): value for key, value in STAT_SHARDS.items()},
                "attribution": ATTRIBUTION}

    def abilities(self, game_version, champion):
        resolved = self.resolve(game_version)
        version = resolved["version"]
        entry = self.champion_entry(version, champion) if version else None
        detail = self.champion_detail(version, entry["id"]) if entry else None
        data = ((detail or {}).get("data") or {}).get(entry["id"]) if entry else None
        if not data:
            return {**resolved, "available": False, "spells": []}
        spells = [{"slot": slot, "name": spell.get("name"), "description": plain(spell.get("description"))}
                  for slot, spell in zip("QWER", data.get("spells") or ())]
        passive = data.get("passive") or {}
        return {**resolved, "available": True, "champion": entry["id"], "spells": spells,
                "passive": {"name": passive.get("name"), "description": plain(passive.get("description"))}}

    # Images --------------------------------------------------------------------------------------------------
    def _image_url(self, kind, version, key):
        if kind == "champion":
            entry = self.champion_entry(version, key)
            return entry and f"{DDRAGON}/cdn/{version}/img/champion/{entry['image']['full']}"
        if kind == "splash":
            entry = self.champion_entry(version, key)
            return entry and f"{DDRAGON}/cdn/img/champion/splash/{entry['id']}_0.jpg"
        if kind == "ability":
            champion, _, slot = key.rpartition("-")
            entry = self.champion_entry(version, champion)
            detail = self.champion_detail(version, entry["id"]) if entry else None
            data = ((detail or {}).get("data") or {}).get(entry["id"]) if entry else None
            if not data:
                return None
            if slot == "P":
                return f"{DDRAGON}/cdn/{version}/img/passive/{data['passive']['image']['full']}"
            spells = data.get("spells") or ()
            index = ABILITY_SLOTS.get(slot)
            return (f"{DDRAGON}/cdn/{version}/img/spell/{spells[index]['image']['full']}"
                    if index is not None and index < len(spells) else None)
        if kind == "item":
            return f"{DDRAGON}/cdn/{version}/img/item/{int(key)}.png" if key.isdigit() else None
        if kind == "summoner":
            for entry in ((self.data(version, "summoner") or {}).get("data") or {}).values():
                if str(entry.get("key")) == key:
                    return f"{DDRAGON}/cdn/{version}/img/spell/{entry['image']['full']}"
            return None
        if kind == "rune":
            rune = self._runes(version).get(int(key)) if key.isdigit() else None
            return rune and rune.get("icon") and f"{DDRAGON}/cdn/img/{rune['icon']}"
        if kind == "profileicon":
            return f"{DDRAGON}/cdn/{version}/img/profileicon/{int(key)}.png" if key.isdigit() else None
        if kind == "map":
            return f"{DDRAGON}/cdn/{version}/img/map/map{int(key)}.png" if key.isdigit() else None
        return None

    def image(self, kind, game_version, key):
        """Return a cached local path for an image, downloading it on first use, or None when unavailable."""
        key = str(key)
        if kind not in IMAGE_KINDS or not KEY.fullmatch(key):
            raise ValueError("Unknown asset.")
        resolved = self.resolve(game_version)["version"]
        candidates = [resolved] if resolved else []
        latest = self.latest()
        if latest and latest not in candidates:
            candidates.append(latest)  # Historical assets can be absent; fall back once to the current release.
        suffix = ".jpg" if kind == "splash" else ".png"
        for version in candidates:
            shared = kind in ("splash", "rune")
            folder = self.root / "img" / ("shared" if shared else version) / kind
            path = folder / (key.replace(".", "_") + suffix)
            if path.is_file():
                return path
            missing_key = f"{kind}/{version}/{key}"
            if missing_key in self._missing:
                continue

            def produce(version=version, path=path, missing_key=missing_key):
                if path.is_file():
                    return path
                url = self._image_url(kind, version, key)
                body = self._fetch(url) if url else None
                if body is None:
                    if not self.offline:
                        self._missing.add(missing_key)
                    return None
                self._write(path, body)
                return path

            found = self._once("img:" + missing_key, produce)
            if found is not None:
                return found
        return None

    def status(self):
        files = [path for path in self.root.rglob("*") if path.is_file()] if self.root.is_dir() else []
        return {"cache_directory": str(self.root), "cached_files": len(files),
                "cached_bytes": sum(path.stat().st_size for path in files), "latest": self.latest(),
                "offline": self.offline, "session_downloads": self.downloads, "attribution": ATTRIBUTION}
