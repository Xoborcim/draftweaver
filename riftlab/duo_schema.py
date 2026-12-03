DDL = """
CREATE TABLE teammate_accounts (
 partner_id TEXT PRIMARY KEY, owner_puuid TEXT NOT NULL, region TEXT NOT NULL, teammate_puuid TEXT NOT NULL,
 UNIQUE(owner_puuid, region, teammate_puuid), FOREIGN KEY (owner_puuid, region) REFERENCES accounts(puuid, region)
);
CREATE TABLE teammate_appearances (
 partner_id TEXT NOT NULL REFERENCES teammate_accounts, match_id TEXT NOT NULL, participant_id INTEGER NOT NULL,
 PRIMARY KEY (partner_id, match_id), FOREIGN KEY (match_id, participant_id) REFERENCES participants
);
CREATE INDEX teammate_match ON teammate_appearances(match_id, partner_id);
CREATE TABLE teammate_aliases (
 partner_id TEXT NOT NULL REFERENCES teammate_accounts, riot_id TEXT NOT NULL,
 first_seen_ms INTEGER, last_seen_ms INTEGER, PRIMARY KEY (partner_id, riot_id)
);
CREATE TABLE teammate_preferences (
 partner_id TEXT PRIMARY KEY REFERENCES teammate_accounts,
 confirmed INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0,1)),
 friend INTEGER NOT NULL DEFAULT 0 CHECK (friend IN (0,1)),
 favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0,1)),
 hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0,1)),
 excluded INTEGER NOT NULL DEFAULT 0 CHECK (excluded IN (0,1)),
 communication INTEGER CHECK (communication BETWEEN 1 AND 5),
 teamwork INTEGER CHECK (teamwork BETWEEN 1 AND 5),
 enjoyment INTEGER CHECK (enjoyment BETWEEN 1 AND 5), notes TEXT
);
CREATE TABLE duo_rating_snapshots (
 snapshot_id TEXT PRIMARY KEY, owner_puuid TEXT NOT NULL, region TEXT NOT NULL,
 created_at REAL NOT NULL, model_version TEXT NOT NULL, settings_json TEXT NOT NULL,
 FOREIGN KEY (owner_puuid, region) REFERENCES accounts(puuid, region)
);
CREATE TABLE duo_metrics (
 snapshot_id TEXT NOT NULL REFERENCES duo_rating_snapshots, partner_id TEXT NOT NULL REFERENCES teammate_accounts,
 queue_id INTEGER NOT NULL, metric TEXT NOT NULL, values_json TEXT NOT NULL,
 PRIMARY KEY (snapshot_id, partner_id, queue_id, metric)
);
CREATE TABLE champion_pair_metrics (
 snapshot_id TEXT NOT NULL REFERENCES duo_rating_snapshots, partner_id TEXT NOT NULL REFERENCES teammate_accounts,
 queue_id INTEGER NOT NULL, personal_champion TEXT NOT NULL, partner_champion TEXT NOT NULL,
 pairing_type TEXT NOT NULL, values_json TEXT NOT NULL,
 PRIMARY KEY (snapshot_id, partner_id, queue_id, personal_champion, partner_champion, pairing_type)
);
CREATE TABLE role_pair_metrics (
 snapshot_id TEXT NOT NULL REFERENCES duo_rating_snapshots, partner_id TEXT NOT NULL REFERENCES teammate_accounts,
 queue_id INTEGER NOT NULL, personal_role TEXT NOT NULL, partner_role TEXT NOT NULL, values_json TEXT NOT NULL,
 PRIMARY KEY (snapshot_id, partner_id, queue_id, personal_role, partner_role)
);
CREATE TABLE recurring_groups (
 owner_puuid TEXT NOT NULL, region TEXT NOT NULL, member_ids TEXT NOT NULL, games INTEGER NOT NULL,
 last_seen_ms INTEGER, PRIMARY KEY (owner_puuid, region, member_ids),
 FOREIGN KEY (owner_puuid, region) REFERENCES accounts(puuid, region)
);
"""
