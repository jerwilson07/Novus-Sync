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
from novus_brand_palette import BLUE, CHAMPAGNE, DIARY_RED, hex_color


class ConfigError(ValueError):
    pass


class ConfigConflict(ConfigError):
    pass


DEFAULTS = MappingProxyType({
    "branding.general_color": hex_color(BLUE),
    "branding.diary_color": hex_color(DIARY_RED),
    "branding.admin_color": hex_color(CHAMPAGNE),
})


def validate(key, value):
    if key not in DEFAULTS:
        raise ConfigError("Unsupported configuration key")
    if not isinstance(value, str):
        raise ConfigError("Configuration values must be strings")
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
        raise ConfigError("Use a six-digit hexadecimal color")
    return value.upper()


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

    def apply_deployment_manifest(self, manifest):
        """Accept only bounded checked-in branding requests at startup.

        Repository write access is the authorization boundary. The deployment
        actor is not represented as a Discord member. Request IDs are stored
        transactionally so a restart cannot reapply an old request.
        """
        from pathlib import Path
        raw = Path(manifest).read_bytes()
        if len(raw) > 4096:
            raise ConfigError("Deployment manifest too large")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ConfigError("Duplicate manifest key")
                result[key] = value
            return result
        data = json.loads(raw, object_pairs_hook=unique)
        if data == {"enabled": False} and data["enabled"] is False:
            return self.snapshot(), "disabled"
        if not isinstance(data, dict) or set(data) != {"enabled","request_id","expected_revision","changes"} or data["enabled"] is not True:
            raise ConfigError("Invalid deployment manifest")
        request_id, expected, changes = data["request_id"], data["expected_revision"], data["changes"]
        if not isinstance(request_id,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{8,64}",request_id):
            raise ConfigError("Invalid deployment request ID")
        if type(expected) is not int or expected < 0:
            raise ConfigError("Invalid deployment revision")
        if not isinstance(changes,dict) or not changes or set(changes)-{"branding.general_color","branding.diary_color","branding.admin_color"}:
            raise ConfigError("Unsupported deployment changes")
        changes = {key:validate(key,value) for key,value in changes.items()}
        payload = self._encode({"expected_revision":expected,"changes":changes})
        with closing(self._connect()) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS novus_live_config_deployments (
                request_id TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL
            )""")
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            current = self._decode(conn.execute(
                "SELECT revision,values_json FROM novus_live_config_versions ORDER BY revision DESC LIMIT 1").fetchone())
            receipt = conn.execute("SELECT payload FROM novus_live_config_deployments WHERE request_id=?",(request_id,)).fetchone()
            if receipt:
                if receipt[0] != payload:
                    raise ConfigConflict("Deployment request ID reused with different contents")
                return current,"already applied"
            if current.revision != expected:
                raise ConfigConflict("Deployment revision changed; reconcile before retrying")
            values = dict(current.values)
            values.update(changes)
            revision = current.revision
            if values != dict(current.values):
                revision += 1
                conn.execute("""INSERT INTO novus_live_config_versions
                    (revision,values_json,actor_id,reason) VALUES (?,?,'deployment',?)""",
                    (revision,self._encode(values),f"Git deployment {request_id}"))
            conn.execute("INSERT INTO novus_live_config_deployments VALUES (?,?,?)",(request_id,payload,revision))
            return Snapshot(revision,MappingProxyType(values)),"applied"

    def history(self, limit=20):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ConfigError("History limit must be between 1 and 100")
        with closing(self._connect()) as conn:
            return conn.execute("""SELECT revision,actor_id,reason,created_at
                FROM novus_live_config_versions ORDER BY revision DESC LIMIT ?""",(limit,)).fetchall()
