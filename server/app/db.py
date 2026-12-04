"""SQLite WAL persistence layer for Xiaobai Family iOS OTA."""

from __future__ import annotations

import datetime
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS apps (
    slug TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    bundle_id TEXT NOT NULL UNIQUE,
    team_id TEXT NOT NULL,
    audience TEXT NOT NULL DEFAULT 'family' CHECK (audience IN ('family', 'owner_only')),
    category TEXT NOT NULL DEFAULT 'other',
    subtitle TEXT NOT NULL DEFAULT '',
    url_scheme TEXT NOT NULL DEFAULT '',
    featured INTEGER NOT NULL DEFAULT 0 CHECK (featured IN (0, 1)),
    client_token_hash TEXT NOT NULL,
    current_release_id TEXT,
    min_supported_build INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS releases (
    release_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL REFERENCES apps(slug),
    version TEXT NOT NULL,
    build_number INTEGER NOT NULL,
    channel TEXT NOT NULL DEFAULT 'stable' CHECK (channel IN ('stable', 'beta')),
    signing_method TEXT NOT NULL CHECK (signing_method IN ('debugging', 'release-testing')),
    signing_identity TEXT NOT NULL DEFAULT '',
    bundle_id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    provisioned_devices_json TEXT NOT NULL DEFAULT '[]',
    profile_expires_at TEXT NOT NULL,
    ipa_sha256 TEXT NOT NULL,
    ipa_size_bytes INTEGER NOT NULL,
    artifact_nonce TEXT NOT NULL,
    has_custom_icon_57 INTEGER NOT NULL DEFAULT 0,
    has_custom_icon_512 INTEGER NOT NULL DEFAULT 0,
    release_notes TEXT NOT NULL DEFAULT '',
    git_commit TEXT NOT NULL DEFAULT '',
    revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE(slug, build_number)
);

CREATE INDEX IF NOT EXISTS idx_releases_slug_build ON releases(slug, build_number DESC);
CREATE INDEX IF NOT EXISTS idx_releases_slug_channel ON releases(slug, channel, build_number DESC);

CREATE TABLE IF NOT EXISTS magic_tokens (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('family', 'owner')),
    label TEXT NOT NULL,
    max_uses INTEGER NOT NULL DEFAULT 0,
    use_count INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1)),
    created_at TEXT NOT NULL,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS member_sessions (
    session_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('family', 'owner')),
    member_name TEXT NOT NULL,
    magic_token_id TEXT REFERENCES magic_tokens(id),
    expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1)),
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_magic_token ON member_sessions(magic_token_id);

CREATE TABLE IF NOT EXISTS health_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'warning', 'critical')),
    report_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self.write_transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(apps)").fetchall()
            }
            migrations = [
                ("category", "ALTER TABLE apps ADD COLUMN category TEXT NOT NULL DEFAULT 'other'"),
                ("subtitle", "ALTER TABLE apps ADD COLUMN subtitle TEXT NOT NULL DEFAULT ''"),
                ("url_scheme", "ALTER TABLE apps ADD COLUMN url_scheme TEXT NOT NULL DEFAULT ''"),
                ("featured", "ALTER TABLE apps ADD COLUMN featured INTEGER NOT NULL DEFAULT 0"),
            ]
            for col, ddl in migrations:
                if col not in existing_cols:
                    conn.execute(ddl)

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    # ---------- Apps ----------

    def get_app(self, slug: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
            return dict(row) if row else None

    def list_apps(self, audience: str | None = None) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            if audience is not None:
                rows = conn.execute(
                    "SELECT * FROM apps WHERE audience = ? ORDER BY slug ASC", (audience,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM apps ORDER BY slug ASC").fetchall()
            return [dict(r) for r in rows]

    def upsert_app(
        self,
        *,
        slug: str,
        display_name: str,
        bundle_id: str,
        team_id: str,
        audience: str,
        min_supported_build: int,
        new_client_token_hash: str | None,
        allow_destructive_override: bool,
        category: str | None = None,
        subtitle: str | None = None,
        url_scheme: str | None = None,
        featured: bool | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Returns (app_row, created). Raises ValueError('CONFLICT:...') on locked field change."""
        now = utc_now_iso()
        with self.write_transaction() as conn:
            existing = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
            if existing is None:
                if not new_client_token_hash:
                    raise ValueError("Missing client_token_hash for new app")
                # Check duplicate bundle_id on another slug
                dup = conn.execute(
                    "SELECT slug FROM apps WHERE bundle_id = ?", (bundle_id,)
                ).fetchone()
                if dup is not None:
                    raise ValueError(
                        f"CONFLICT:bundle_id '{bundle_id}' is already registered to slug '{dup['slug']}'"
                    )
                conn.execute(
                    """
                    INSERT INTO apps (
                        slug, display_name, bundle_id, team_id, audience,
                        category, subtitle, url_scheme, featured,
                        client_token_hash, current_release_id, min_supported_build,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                    """,
                    (
                        slug,
                        display_name,
                        bundle_id,
                        team_id,
                        audience,
                        category or "other",
                        subtitle or "",
                        url_scheme or "",
                        1 if featured else 0,
                        new_client_token_hash,
                        min_supported_build,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
                return dict(row), True

            if not allow_destructive_override:
                if existing["bundle_id"] != bundle_id or existing["team_id"] != team_id:
                    raise ValueError(
                        "CONFLICT:Refusing to modify locked bundle_id or team_id without allow_destructive_override=true"
                    )

            dup = conn.execute(
                "SELECT slug FROM apps WHERE bundle_id = ? AND slug != ?", (bundle_id, slug)
            ).fetchone()
            if dup is not None:
                raise ValueError(
                    f"CONFLICT:bundle_id '{bundle_id}' is already registered to slug '{dup['slug']}'"
                )

            token_hash = new_client_token_hash or existing["client_token_hash"]
            final_category = category if category is not None else (existing["category"] or "other")
            final_subtitle = subtitle if subtitle is not None else (existing["subtitle"] or "")
            final_url_scheme = url_scheme if url_scheme is not None else (existing["url_scheme"] or "")
            final_featured = (1 if featured else 0) if featured is not None else int(existing["featured"] or 0)
            conn.execute(
                """
                UPDATE apps
                SET display_name = ?,
                    bundle_id = ?,
                    team_id = ?,
                    audience = ?,
                    category = ?,
                    subtitle = ?,
                    url_scheme = ?,
                    featured = ?,
                    client_token_hash = ?,
                    min_supported_build = ?,
                    updated_at = ?
                WHERE slug = ?
                """,
                (
                    display_name,
                    bundle_id,
                    team_id,
                    audience,
                    final_category,
                    final_subtitle,
                    final_url_scheme,
                    final_featured,
                    token_hash,
                    min_supported_build,
                    now,
                    slug,
                ),
            )
            row = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
            return dict(row), False

    # ---------- Releases ----------

    def get_release(self, slug: str, release_id: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM releases WHERE slug = ? AND release_id = ?",
                (slug, release_id),
            ).fetchone()
            return dict(row) if row else None

    def get_release_by_build(self, slug: str, build_number: int) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM releases WHERE slug = ? AND build_number = ?",
                (slug, build_number),
            ).fetchone()
            return dict(row) if row else None

    def get_max_build_number(self, slug: str) -> int:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(build_number), 0) AS max_b FROM releases WHERE slug = ?",
                (slug,),
            ).fetchone()
            return int(row["max_b"]) if row else 0

    def list_releases(self, slug: str, include_revoked: bool = True) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            if include_revoked:
                rows = conn.execute(
                    "SELECT * FROM releases WHERE slug = ? ORDER BY build_number DESC",
                    (slug,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM releases WHERE slug = ? AND revoked = 0 ORDER BY build_number DESC",
                    (slug,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_active_release_for_channel(self, app: dict[str, Any], channel: str) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            if channel == "stable" and app.get("current_release_id"):
                row = conn.execute(
                    "SELECT * FROM releases WHERE slug = ? AND release_id = ? AND revoked = 0",
                    (app["slug"], app["current_release_id"]),
                ).fetchone()
                if row:
                    return dict(row)
            row = conn.execute(
                """
                SELECT * FROM releases
                WHERE slug = ? AND channel = ? AND revoked = 0
                ORDER BY build_number DESC
                LIMIT 1
                """,
                (app["slug"], channel),
            ).fetchone()
            return dict(row) if row else None

    def insert_release_and_activate(
        self,
        *,
        release_id: str,
        slug: str,
        version: str,
        build_number: int,
        channel: str,
        signing_method: str,
        signing_identity: str,
        bundle_id: str,
        team_id: str,
        provisioned_devices: list[str],
        profile_expires_at: str,
        ipa_sha256: str,
        ipa_size_bytes: int,
        artifact_nonce: str,
        has_custom_icon_57: bool,
        has_custom_icon_512: bool,
        release_notes: str,
        git_commit: str,
    ) -> dict[str, Any]:
        """Atomically validates monotonic build_number, inserts release, updates current_release_id."""
        now = utc_now_iso()
        with self.write_transaction() as conn:
            app_row = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
            if app_row is None:
                raise ValueError("NOT_FOUND:App not found")
            max_row = conn.execute(
                "SELECT COALESCE(MAX(build_number), 0) AS max_b FROM releases WHERE slug = ?",
                (slug,),
            ).fetchone()
            max_b = int(max_row["max_b"])
            if build_number <= max_b:
                raise ValueError(
                    f"CONFLICT:build_number {build_number} must be strictly greater than existing max build {max_b}"
                )

            conn.execute(
                """
                INSERT INTO releases (
                    release_id, slug, version, build_number, channel,
                    signing_method, signing_identity, bundle_id, team_id,
                    provisioned_devices_json, profile_expires_at,
                    ipa_sha256, ipa_size_bytes, artifact_nonce,
                    has_custom_icon_57, has_custom_icon_512,
                    release_notes, git_commit, revoked, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    release_id,
                    slug,
                    version,
                    build_number,
                    channel,
                    signing_method,
                    signing_identity,
                    bundle_id,
                    team_id,
                    json.dumps(provisioned_devices, ensure_ascii=False),
                    profile_expires_at,
                    ipa_sha256,
                    ipa_size_bytes,
                    artifact_nonce,
                    1 if has_custom_icon_57 else 0,
                    1 if has_custom_icon_512 else 0,
                    release_notes,
                    git_commit,
                    now,
                ),
            )

            if channel == "stable" or not app_row["current_release_id"]:
                conn.execute(
                    "UPDATE apps SET current_release_id = ?, updated_at = ? WHERE slug = ?",
                    (release_id, now, slug),
                )

            row = conn.execute(
                "SELECT * FROM releases WHERE release_id = ?", (release_id,)
            ).fetchone()
            return dict(row)

    def rollback_app(
        self, slug: str, *, release_id: str | None = None, build_number: int | None = None
    ) -> tuple[str | None, dict[str, Any]]:
        now = utc_now_iso()
        with self.write_transaction() as conn:
            app_row = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
            if app_row is None:
                raise ValueError("NOT_FOUND:App not found")
            if release_id:
                target = conn.execute(
                    "SELECT * FROM releases WHERE slug = ? AND release_id = ?",
                    (slug, release_id),
                ).fetchone()
            elif build_number is not None:
                target = conn.execute(
                    "SELECT * FROM releases WHERE slug = ? AND build_number = ?",
                    (slug, build_number),
                ).fetchone()
            else:
                raise ValueError("BAD_REQUEST:Specify release_id or build_number")

            if target is None:
                raise ValueError("NOT_FOUND:Target release not found")
            if int(target["revoked"]) != 0:
                raise ValueError("CONFLICT:Cannot roll back to a revoked release")

            previous_id = app_row["current_release_id"]
            conn.execute(
                "UPDATE apps SET current_release_id = ?, updated_at = ? WHERE slug = ?",
                (target["release_id"], now, slug),
            )
            return previous_id, dict(target)

    def revoke_release(self, slug: str, release_id: str) -> dict[str, Any]:
        now = utc_now_iso()
        with self.write_transaction() as conn:
            app_row = conn.execute("SELECT * FROM apps WHERE slug = ?", (slug,)).fetchone()
            if app_row is None:
                raise ValueError("NOT_FOUND:App not found")
            target = conn.execute(
                "SELECT * FROM releases WHERE slug = ? AND release_id = ?",
                (slug, release_id),
            ).fetchone()
            if target is None:
                raise ValueError("NOT_FOUND:Release not found")
            conn.execute(
                "UPDATE releases SET revoked = 1 WHERE slug = ? AND release_id = ?",
                (slug, release_id),
            )
            new_current = app_row["current_release_id"]
            if app_row["current_release_id"] == release_id:
                fallback = conn.execute(
                    """
                    SELECT release_id FROM releases
                    WHERE slug = ? AND revoked = 0
                    ORDER BY build_number DESC
                    LIMIT 1
                    """,
                    (slug,),
                ).fetchone()
                new_current = fallback["release_id"] if fallback else None
                conn.execute(
                    "UPDATE apps SET current_release_id = ?, updated_at = ? WHERE slug = ?",
                    (new_current, now, slug),
                )
            return {"release_id": release_id, "revoked": True, "current_release_id": new_current}

    # ---------- Magic Tokens & Sessions ----------

    def create_magic_token(
        self,
        *,
        token_id: str,
        token_hash: str,
        role: str,
        label: str,
        max_uses: int,
        expires_at: str | None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO magic_tokens (
                    id, token_hash, role, label, max_uses, use_count,
                    expires_at, revoked, created_at, last_used_at
                ) VALUES (?, ?, ?, ?, ?, 0, ?, 0, ?, NULL)
                """,
                (token_id, token_hash, role, label, max_uses, expires_at, now),
            )
            row = conn.execute(
                "SELECT id, role, label, max_uses, use_count, expires_at, revoked, created_at, last_used_at FROM magic_tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
            return dict(row)

    def list_magic_tokens(self) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT id, role, label, max_uses, use_count, expires_at, revoked, created_at, last_used_at
                FROM magic_tokens
                ORDER BY created_at DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def redeem_magic_token(self, token_hash: str) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self.write_transaction() as conn:
            row = conn.execute(
                "SELECT * FROM magic_tokens WHERE token_hash = ? AND revoked = 0",
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] and row["expires_at"] < now:
                return None
            max_uses = int(row["max_uses"])
            use_count = int(row["use_count"])
            if max_uses > 0 and use_count >= max_uses:
                return None
            conn.execute(
                "UPDATE magic_tokens SET use_count = use_count + 1, last_used_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            return dict(row)

    def revoke_magic_token(self, token_id: str) -> tuple[bool, int]:
        with self.write_transaction() as conn:
            cur = conn.execute(
                "UPDATE magic_tokens SET revoked = 1 WHERE id = ?", (token_id,)
            )
            if cur.rowcount == 0:
                return False, 0
            sess_cur = conn.execute(
                "UPDATE member_sessions SET revoked = 1 WHERE magic_token_id = ? AND revoked = 0",
                (token_id,),
            )
            return True, sess_cur.rowcount

    def create_session(
        self,
        *,
        session_id: str,
        token_hash: str,
        role: str,
        member_name: str,
        expires_at: str,
        magic_token_id: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self.write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO member_sessions (
                    session_id, token_hash, role, member_name, magic_token_id,
                    expires_at, revoked, created_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    session_id,
                    token_hash,
                    role,
                    member_name,
                    magic_token_id,
                    expires_at,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM member_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            return dict(row)

    def get_active_session(self, token_hash: str) -> dict[str, Any] | None:
        now = utc_now_iso()
        with self.read_connection() as conn:
            row = conn.execute(
                """
                SELECT s.*, m.revoked AS magic_revoked
                FROM member_sessions s
                LEFT JOIN magic_tokens m ON s.magic_token_id = m.id
                WHERE s.token_hash = ? AND s.revoked = 0
                """,
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            if row["expires_at"] < now:
                return None
            if row["magic_token_id"] and row["magic_revoked"] == 1:
                return None
            return dict(row)

    def revoke_session(self, token_hash: str) -> None:
        with self.write_transaction() as conn:
            conn.execute(
                "UPDATE member_sessions SET revoked = 1 WHERE token_hash = ?",
                (token_hash,),
            )

    # ---------- Health Reports ----------

    def insert_health_report(self, reporter: str, status: str, report: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        with self.write_transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO health_reports (reporter, status, report_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (reporter, status, json.dumps(report, ensure_ascii=False), now),
            )
            row = conn.execute(
                "SELECT * FROM health_reports WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
            return dict(row)

    def get_latest_health_report(self) -> dict[str, Any] | None:
        with self.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM health_reports ORDER BY id DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def list_health_reports(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM health_reports ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_counts(self) -> dict[str, int]:
        with self.read_connection() as conn:
            apps_count = int(conn.execute("SELECT COUNT(*) FROM apps").fetchone()[0])
            releases_count = int(conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0])
            active_magic = int(
                conn.execute("SELECT COUNT(*) FROM magic_tokens WHERE revoked = 0").fetchone()[0]
            )
            return {
                "apps_count": apps_count,
                "releases_count": releases_count,
                "active_magic_tokens": active_magic,
            }
