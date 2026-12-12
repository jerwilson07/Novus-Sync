"""Bounded, versioned configuration for Novus bots.

No runtime code execution, network URLs, arbitrary role/channel IDs or secrets.
A caller must authenticate and authorize its actor before calling a write method.
Each bot owns its own database; cross-bot rollout is explicit.
"""
import json
import re
import sqlite3
from dataclasses import dataclass
from types import MappingProxyType
from contextlib import closing


class ConfigError(ValueError):
    pass


class ConfigConflict(ConfigError):
    pass


DEFAULTS = MappingProxyType({
    "branding.general_color": "#00A8E1",
    "branding.diary_color": "#FF626A",
    "branding.admin_color": "#EAC17B",
    "welcome.heading": "Welcome to Novus",
    "welcome.member_label": "Server Member",
})


def validate(key, value):
    if key not in DEFAULTS:
        raise ConfigError("Unsupported configuration key")
    if not isinstance(value, str):
        raise ConfigError("Configuration values must be strings")
    if key.startswith("branding."):
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
            raise ConfigError("Use a six-digit hexadecimal color")
        return value.upper()
    value = value.strip()
    if not 1 <= len(value) <= 36 or not re.fullmatch(r"[\w .!'-]+", value):
        raise ConfigError("Use 1-36 plain-text characters")
    return value


@dataclass(frozen=True)
class Snapshot:
    revision: int
    values: object


class LiveConfig:
    def __init__(self, database):
        self.database = database
        with closing(self._connect()) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS novus_live_config_versions (
                revision INTEGER PRIMARY KEY,
                values_json TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            conn.execute("""INSERT OR IGNORE INTO novus_live_config_versions
                (revision,values_json,actor_id,reason) VALUES (0,?,'system','initial defaults')""",
                (self._encode(DEFAULTS),))

    def _connect(self):
        return sqlite3.connect(self.database, timeout=15)

    @staticmethod
    def _encode(values):
        return json.dumps(dict(values), sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _decode(row):
        if row is None:
            raise ConfigError("Configuration revision does not exist")
        revision, payload = row
        raw = json.loads(payload)
        if not isinstance(raw, dict) or set(raw) != set(DEFAULTS):
            raise ConfigError("Configuration schema mismatch")
        values = {key: validate(key, value) for key, value in raw.items()}
        return Snapshot(revision, MappingProxyType(values))

    def snapshot(self, revision=None):
        with closing(self._connect()) as conn:
            if revision is None:
                row = conn.execute("SELECT revision,values_json FROM novus_live_config_versions ORDER BY revision DESC LIMIT 1").fetchone()
            else:
                row = conn.execute("SELECT revision,values_json FROM novus_live_config_versions WHERE revision=?", (revision,)).fetchone()
        return self._decode(row)

    @staticmethod
    def _actor(actor_id, reason):
        actor = str(actor_id)
        if not re.fullmatch(r"[1-9][0-9]{16,19}", actor):
            raise ConfigError("A valid staff Discord ID is required")
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 200 or any(ord(ch)<32 for ch in reason):
            raise ConfigError("A brief, single-line audit reason is required")
        return actor, reason.strip()

    def update(self, changes, *, expected_revision, actor_id, reason):
        if not isinstance(changes, dict) or not changes:
            raise ConfigError("Provide at least one supported change")
        normalized = {key: validate(key, value) for key, value in changes.items()}
        return self._write(normalized, None, expected_revision, actor_id, reason)

    def rollback(self, revision, *, expected_revision, actor_id, reason):
        if type(revision) is not int or revision < 0:
            raise ConfigError("Invalid rollback revision")
        return self._write(None, revision, expected_revision, actor_id, reason)

    def _write(self, changes, rollback_revision, expected_revision, actor_id, reason):
        actor, reason = self._actor(actor_id, reason)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ConfigError("Invalid expected revision")
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = self._decode(conn.execute(
                    "SELECT revision,values_json FROM novus_live_config_versions ORDER BY revision DESC LIMIT 1").fetchone())
                if current.revision != expected_revision:
                    raise ConfigConflict("Configuration changed; reload and retry")
                if rollback_revision is None:
                    values = dict(current.values)
                    values.update(changes)
                else:
                    target = self._decode(conn.execute(
                        "SELECT revision,values_json FROM novus_live_config_versions WHERE revision=?", (rollback_revision,)).fetchone())
                    values = dict(target.values)
                    reason = f"Rollback to revision {rollback_revision}: {reason}"
                if values == dict(current.values):
                    conn.rollback()
                    return current
                revision = current.revision + 1
                conn.execute("""INSERT INTO novus_live_config_versions
                    (revision,values_json,actor_id,reason) VALUES (?,?,?,?)""",
                    (revision,self._encode(values),actor,reason))
                conn.commit()
                return Snapshot(revision,MappingProxyType(values))
            except Exception:
                conn.rollback()
                raise

    def history(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ConfigError("History limit must be between 1 and 100")
        with closing(self._connect()) as conn:
            return conn.execute("""SELECT revision,actor_id,reason,created_at
                FROM novus_live_config_versions ORDER BY revision DESC LIMIT ?""",(limit,)).fetchall()
