import re


PUUID = re.compile(r"[A-Za-z0-9_-]{78}\Z")
HIDDEN_FLAGS = ("isHidden", "isAnonymous", "isNameHidden", "isIncognito")


def intentionally_hidden(player):
    return any(player.get(flag) is True for flag in HIDDEN_FLAGS)


def visible_riot_id(player):
    if intentionally_hidden(player):
        return None
    name, tag = player.get("riotIdGameName"), player.get("riotIdTagline")
    if isinstance(name, str) and isinstance(tag, str) and name.strip() and tag.strip():
        game_name, tagline = name.strip(), tag.strip()
        if PUUID.fullmatch(game_name) or PUUID.fullmatch(tagline):
            return None
        value = f"{game_name}#{tagline}"
        if len(value) <= 80 and value.isprintable() and not re.search(r"rgapi-|api.?key", value, re.IGNORECASE):
            return value
    return None


def spreadsheet_text(value):
    return "'" + value if value and value[0] in "=+-@" else value
