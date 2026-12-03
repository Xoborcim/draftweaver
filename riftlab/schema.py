DDL = """
CREATE TABLE accounts (
 puuid TEXT NOT NULL, region TEXT NOT NULL, riot_id TEXT NOT NULL COLLATE NOCASE,
 platform TEXT NOT NULL, resolved_at REAL NOT NULL, PRIMARY KEY(puuid, region)
);
CREATE INDEX account_lookup ON accounts(region, platform, riot_id, resolved_at);
CREATE TABLE discoveries (
 ordinal INTEGER PRIMARY KEY, puuid TEXT NOT NULL, region TEXT NOT NULL, match_id TEXT NOT NULL,
 UNIQUE(puuid, region, match_id), FOREIGN KEY(puuid, region) REFERENCES accounts(puuid, region)
);
CREATE TABLE scans (
 puuid TEXT NOT NULL, region TEXT NOT NULL, scope TEXT NOT NULL,
 offset INTEGER NOT NULL DEFAULT 0, end_time INTEGER, state TEXT NOT NULL DEFAULT 'running'
 CHECK(state IN ('running','exhausted','stalled')), PRIMARY KEY(puuid, region, scope),
 FOREIGN KEY(puuid, region) REFERENCES accounts(puuid, region)
);
CREATE TABLE scan_pages (
 puuid TEXT NOT NULL, region TEXT NOT NULL, scope TEXT NOT NULL, digest TEXT NOT NULL,
 PRIMARY KEY(puuid, region, scope, digest),
 FOREIGN KEY(puuid, region, scope) REFERENCES scans(puuid, region, scope) ON DELETE CASCADE
);
CREATE TABLE raw_responses (
 match_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('detail','timeline')), sha256 TEXT NOT NULL,
 body_gzip BLOB NOT NULL, fetched_at REAL NOT NULL, PRIMARY KEY(match_id, kind, sha256)
);
CREATE TABLE resources (
 match_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('detail','timeline')),
 status TEXT NOT NULL CHECK(status IN ('pending','stored','unavailable','invalid')),
 sha256 TEXT, checked_at REAL, reason TEXT, PRIMARY KEY(match_id, kind),
 FOREIGN KEY(match_id, kind, sha256) REFERENCES raw_responses(match_id, kind, sha256),
 CHECK((status IN ('stored','invalid')) = (sha256 IS NOT NULL))
);
CREATE TABLE matches (
 match_id TEXT PRIMARY KEY, queue_id INTEGER NOT NULL, map_id INTEGER, mode TEXT,
 game_version TEXT, patch TEXT, started_ms INTEGER, creation_ms INTEGER, start_source TEXT,
 duration_seconds REAL, duration_source TEXT, early_surrender INTEGER
);
CREATE INDEX match_date ON matches(started_ms, queue_id);
CREATE TABLE participants (
 match_id TEXT NOT NULL REFERENCES matches, participant_id INTEGER NOT NULL, puuid TEXT,
 team_id INTEGER, champion_id INTEGER, champion_name TEXT, team_position TEXT, individual_position TEXT,
 won INTEGER, kills INTEGER, deaths INTEGER, assists INTEGER, lane_cs INTEGER, jungle_cs INTEGER,
 gold_earned INTEGER, damage_to_champions INTEGER, placement INTEGER,
 PRIMARY KEY(match_id, participant_id)
);
CREATE INDEX personal_matches ON participants(puuid, match_id);
CREATE TABLE timeline_frames (
 match_id TEXT NOT NULL, frame_index INTEGER NOT NULL, timestamp_ms INTEGER NOT NULL, participant_id INTEGER NOT NULL,
 lane_cs INTEGER, jungle_cs INTEGER, total_gold INTEGER, xp INTEGER, level INTEGER, x INTEGER, y INTEGER,
 PRIMARY KEY(match_id, frame_index, participant_id)
);
CREATE TABLE timeline_deaths (
 match_id TEXT NOT NULL, frame_index INTEGER NOT NULL, event_index INTEGER NOT NULL, timestamp_ms INTEGER NOT NULL,
 victim_id INTEGER NOT NULL, killer_id INTEGER, x INTEGER, y INTEGER,
 PRIMARY KEY(match_id, frame_index, event_index)
);
CREATE TABLE api_requests (
 id INTEGER PRIMARY KEY, region TEXT NOT NULL, method TEXT NOT NULL, stamp REAL NOT NULL
);
CREATE INDEX api_request_window ON api_requests(region, stamp, method);
CREATE TABLE api_limits (
 region TEXT NOT NULL, scope TEXT NOT NULL, period INTEGER NOT NULL, capacity INTEGER NOT NULL,
 PRIMARY KEY(region, scope, period)
);
CREATE TABLE api_cooldowns (region TEXT PRIMARY KEY, until REAL NOT NULL);
"""
