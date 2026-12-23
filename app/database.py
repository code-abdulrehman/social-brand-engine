import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

DATABASE_URL = os.getenv("DATABASE_URL", str(BASE_DIR / "data" / "app.db"))


def get_connection() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DATABASE_URL), exist_ok=True)
    conn = sqlite3.connect(DATABASE_URL)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_db():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# Valid job statuses per the specification
VALID_JOB_STATUSES = [
    "generated",
    "ready_to_publish",
    "scheduled",
    "authentication_required",
    "manual_publishing_required",
    "failed",
    "retry_scheduled",
    "published_automatically",
    "published_manually",
    "cancelled",
]

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS brands (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    description TEXT,
    enabled INTEGER NOT NULL DEFAULT 0,
    audience_age_min INTEGER,
    audience_age_max INTEGER,
    target_countries TEXT,
    primary_language TEXT DEFAULT 'en',
    available_languages TEXT,
    branding TEXT,
    content_config TEXT,
    schedule TEXT,
    rules TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id)
);

CREATE TABLE IF NOT EXISTS social_accounts (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT 'default',
    platform TEXT NOT NULL,
    remote_account_id TEXT,
    display_name TEXT,
    username TEXT,
    brand_id TEXT,
    authorization_status TEXT NOT NULL DEFAULT 'not_configured',
    publishing_mode TEXT NOT NULL DEFAULT 'automatic',
    granted_scopes TEXT,
    token_expires_at TEXT,
    token_reference TEXT,
    publishing_capabilities TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (workspace_id) REFERENCES workspaces(id),
    FOREIGN KEY (brand_id) REFERENCES brands(id)
);

CREATE TABLE IF NOT EXISTS encrypted_credentials (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    credential_type TEXT NOT NULL,
    encrypted_value TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (account_id) REFERENCES social_accounts(id)
);

CREATE TABLE IF NOT EXISTS topics (
    topic_id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    brand_id TEXT,
    age_min INTEGER,
    age_max INTEGER,
    evergreen INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    source_required INTEGER NOT NULL DEFAULT 0,
    review_required INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    url TEXT,
    enabled INTEGER NOT NULL DEFAULT 0,
    usage TEXT,
    attribution_required INTEGER NOT NULL DEFAULT 0,
    license_verification_required INTEGER NOT NULL DEFAULT 0,
    commercial_use_required INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS source_documents (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT,
    publication_info TEXT,
    source_url TEXT,
    license TEXT,
    commercial_reuse_permission INTEGER NOT NULL DEFAULT 0,
    attribution_requirements TEXT,
    verification_status TEXT DEFAULT 'unverified',
    file_path TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (source_id) REFERENCES sources(id)
);

CREATE TABLE IF NOT EXISTS content_plans (
    id TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL,
    topic_id TEXT,
    schedule_date TEXT NOT NULL,
    format_id TEXT,
    status TEXT NOT NULL DEFAULT 'planned',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (brand_id) REFERENCES brands(id),
    FOREIGN KEY (topic_id) REFERENCES topics(topic_id)
);

CREATE TABLE IF NOT EXISTS master_content (
    id TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL,
    topic_id TEXT,
    format_id TEXT,
    hook TEXT,
    headline TEXT,
    body_text TEXT,
    educational_explanation TEXT,
    puzzle_answer TEXT,
    image_search_keywords TEXT,
    source_references TEXT,
    media_requirements TEXT,
    review_status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (brand_id) REFERENCES brands(id),
    FOREIGN KEY (topic_id) REFERENCES topics(topic_id)
);

CREATE TABLE IF NOT EXISTS localized_variants (
    id TEXT PRIMARY KEY,
    master_content_id TEXT NOT NULL,
    language_code TEXT NOT NULL,
    hook TEXT,
    headline TEXT,
    body_text TEXT,
    educational_explanation TEXT,
    caption TEXT,
    call_to_action TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (master_content_id) REFERENCES master_content(id)
);

CREATE TABLE IF NOT EXISTS media_assets (
    id TEXT PRIMARY KEY,
    master_content_id TEXT,
    brand_id TEXT,
    file_path TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    format TEXT,
    template_id TEXT,
    language_code TEXT,
    license_record_id TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (master_content_id) REFERENCES master_content(id),
    FOREIGN KEY (brand_id) REFERENCES brands(id)
);

CREATE TABLE IF NOT EXISTS license_records (
    id TEXT PRIMARY KEY,
    source_id TEXT,
    asset_id TEXT,
    license_type TEXT,
    commercial_use_permitted INTEGER NOT NULL DEFAULT 0,
    attribution_required INTEGER NOT NULL DEFAULT 0,
    attribution_text TEXT,
    verification_status TEXT DEFAULT 'unverified',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS publishing_jobs (
    id TEXT PRIMARY KEY,
    brand_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    master_content_id TEXT,
    localized_variant_id TEXT,
    media_asset_id TEXT,
    platform TEXT NOT NULL,
    language_code TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'generated',
    scheduled_at TEXT,
    published_at TEXT,
    platform_post_id TEXT,
    platform_url TEXT,
    error_message TEXT,
    caption TEXT,
    hashtags TEXT,
    media_path TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    unique_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (brand_id) REFERENCES brands(id),
    FOREIGN KEY (account_id) REFERENCES social_accounts(id),
    FOREIGN KEY (master_content_id) REFERENCES master_content(id),
    FOREIGN KEY (localized_variant_id) REFERENCES localized_variants(id),
    FOREIGN KEY (media_asset_id) REFERENCES media_assets(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_publishing_jobs_unique_key ON publishing_jobs(unique_key);
CREATE INDEX IF NOT EXISTS idx_publishing_jobs_state ON publishing_jobs(state);
CREATE INDEX IF NOT EXISTS idx_publishing_jobs_scheduled_at ON publishing_jobs(scheduled_at);
CREATE INDEX IF NOT EXISTS idx_publishing_jobs_account ON publishing_jobs(account_id);
CREATE INDEX IF NOT EXISTS idx_publishing_jobs_brand ON publishing_jobs(brand_id);

CREATE TABLE IF NOT EXISTS published_posts (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    brand_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    platform_post_id TEXT,
    platform_url TEXT,
    published_at TEXT NOT NULL DEFAULT (datetime('now')),
    caption_snippet TEXT,
    publishing_mode TEXT NOT NULL DEFAULT 'automatic',
    FOREIGN KEY (job_id) REFERENCES publishing_jobs(id),
    FOREIGN KEY (brand_id) REFERENCES brands(id),
    FOREIGN KEY (account_id) REFERENCES social_accounts(id)
);

CREATE TABLE IF NOT EXISTS ai_usage (
    id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_ai_usage_date ON ai_usage(date);

CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT (datetime('now')),
    read INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS notification_dedup (
    id TEXT PRIMARY KEY,
    dedup_key TEXT NOT NULL UNIQUE,
    sent_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS config_hashes (
    config_file TEXT PRIMARY KEY,
    hash TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

INSERT OR IGNORE INTO workspaces (id, name) VALUES ('default', 'Default Workspace');
"""


def seed_brands(brands_data: list):
    """Seed brands from YAML configuration into the database."""
    with get_db() as conn:
        for brand in brands_data:
            branding = brand.get("branding", {})
            content = brand.get("content", {})
            schedule = brand.get("schedule", {})
            rules = brand.get("rules", {})
            languages = brand.get("languages", {})
            audience = brand.get("audience", {})
            destinations = brand.get("destinations", [])

            conn.execute(
                """INSERT OR IGNORE INTO brands (id, name, description, enabled, audience_age_min, audience_age_max,
                   target_countries, primary_language, available_languages, branding, content_config, schedule, rules, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    brand.get("id", ""),
                    brand.get("name", ""),
                    brand.get("description", ""),
                    1 if brand.get("enabled", False) else 0,
                    audience.get("age_min"),
                    audience.get("age_max"),
                    ",".join(audience.get("countries", [])),
                    languages.get("primary", "en"),
                    ",".join(languages.get("available", ["en"])),
                    json.dumps(branding),
                    json.dumps(content),
                    json.dumps(schedule),
                    json.dumps(rules),
                    datetime.now(timezone.utc).isoformat(),
                    datetime.now(timezone.utc).isoformat(),
                ),
            )


def init_db():
    with get_db() as conn:
        conn.executescript(SCHEMA)
    _migrate_db()


def _migrate_db():
    """Apply schema migrations for existing databases."""
    with get_db() as conn:
        # Check if publishing_mode column exists in social_accounts
        cols = [row[1] for row in conn.execute("PRAGMA table_info(social_accounts)").fetchall()]
        if "publishing_mode" not in cols:
            conn.execute("ALTER TABLE social_accounts ADD COLUMN publishing_mode TEXT NOT NULL DEFAULT 'automatic'")

        # Check new columns in publishing_jobs
        job_cols = [row[1] for row in conn.execute("PRAGMA table_info(publishing_jobs)").fetchall()]
        if "caption" not in job_cols:
            conn.execute("ALTER TABLE publishing_jobs ADD COLUMN caption TEXT")
        if "hashtags" not in job_cols:
            conn.execute("ALTER TABLE publishing_jobs ADD COLUMN hashtags TEXT")
        if "media_path" not in job_cols:
            conn.execute("ALTER TABLE publishing_jobs ADD COLUMN media_path TEXT")

        # Check publishing_mode in published_posts
        post_cols = [row[1] for row in conn.execute("PRAGMA table_info(published_posts)").fetchall()]
        if "publishing_mode" not in post_cols:
            conn.execute("ALTER TABLE published_posts ADD COLUMN publishing_mode TEXT NOT NULL DEFAULT 'automatic'")

        # Create notification_dedup table if not exists
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notification_dedup (
                id TEXT PRIMARY KEY,
                dedup_key TEXT NOT NULL UNIQUE,
                sent_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)


def seed_topics(topics_data: dict):
    """Seed topics from YAML configuration into the database."""
    topic_groups = topics_data.get("topic_groups", {})
    with get_db() as conn:
        for group_name, group_data in topic_groups.items():
            for topic in group_data.get("topics", []):
                conn.execute(
                    """INSERT OR IGNORE INTO topics (topic_id, category, brand_id, age_min, age_max, evergreen, enabled, source_required, review_required)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        topic.get("topic_id", ""),
                        group_name,
                        group_data.get("brand", ""),
                        topic.get("age_range", [0, 0])[0] if topic.get("age_range") else 0,
                        topic.get("age_range", [0, 0])[1] if topic.get("age_range") else 0,
                        1 if topic.get("evergreen", True) else 0,
                        1,
                        0,
                        0,
                    ),
                )


if __name__ == "__main__":
    init_db()
    print("Database initialized at", DATABASE_URL)
