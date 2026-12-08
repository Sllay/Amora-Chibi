"""Additive schema for the optional, local continuity journal."""

VERSION = 6

DDL = """
CREATE TABLE continuity_campaign (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE continuity_character (
    id TEXT NOT NULL,
    campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
    name TEXT NOT NULL,
    PRIMARY KEY (campaign_id, id)
);
CREATE TABLE continuity_event (
    campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
    id TEXT NOT NULL,
    scene TEXT NOT NULL,
    subject TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    happened_at TEXT,
    learned_at TEXT NOT NULL,
    stored_at TEXT NOT NULL,
    audience TEXT NOT NULL,
    parents TEXT NOT NULL,
    PRIMARY KEY (campaign_id, id)
);
CREATE INDEX continuity_event_scene ON continuity_event(campaign_id, scene, stored_at);
CREATE TABLE continuity_legacy_source (
    memory_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL
);
"""

MIGRATIONS = {
    1: DDL,
    2: "ALTER TABLE continuity_event ADD COLUMN share_with_provider INTEGER NOT NULL DEFAULT 0;",
    3: """
        ALTER TABLE continuity_character ADD COLUMN human_only INTEGER NOT NULL DEFAULT 0;
        CREATE TABLE continuity_play (
            campaign_id TEXT PRIMARY KEY REFERENCES continuity_campaign(id),
            revision INTEGER NOT NULL,
            scene TEXT NOT NULL,
            role TEXT NOT NULL,
            controlled TEXT,
            paused INTEGER NOT NULL
        );
        CREATE TABLE continuity_rule (
            campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
            id TEXT NOT NULL,
            spec TEXT NOT NULL,
            PRIMARY KEY (campaign_id,id)
        );
        CREATE TABLE continuity_step (
            campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
            id TEXT NOT NULL,
            result TEXT NOT NULL,
            PRIMARY KEY (campaign_id,id)
        );
        CREATE TABLE continuity_decision (
            campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
            id TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            outcome TEXT NOT NULL,
            PRIMARY KEY (campaign_id,id)
        );
        CREATE INDEX continuity_decision_rule ON continuity_decision(campaign_id,rule_id);
    """,
    4: """
        CREATE INDEX continuity_event_revision
            ON continuity_event(campaign_id, json_extract(parents,'$[0]'))
            WHERE kind IN ('correction','withdrawal');
        CREATE INDEX continuity_event_recent ON continuity_event(campaign_id,learned_at DESC,id DESC);
        CREATE TABLE continuity_compact (
            campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
            character_id TEXT NOT NULL,
            id TEXT NOT NULL,
            schema INTEGER NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (campaign_id,character_id,id)
        );
    """,
    5: """
        ALTER TABLE continuity_event ADD COLUMN world_visible INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE continuity_event ADD COLUMN effect TEXT NOT NULL DEFAULT 'none';
        CREATE TABLE continuity_audience (
            campaign_id TEXT NOT NULL,
            viewer TEXT NOT NULL,
            event_id TEXT NOT NULL,
            learned_at TEXT NOT NULL,
            PRIMARY KEY(campaign_id,viewer,event_id),
            FOREIGN KEY(campaign_id,event_id) REFERENCES continuity_event(campaign_id,id)
        );
        CREATE INDEX continuity_audience_time
            ON continuity_audience(campaign_id,viewer,learned_at DESC,event_id DESC);
        INSERT INTO continuity_audience(campaign_id,viewer,event_id,learned_at)
            SELECT e.campaign_id,a.value,e.id,e.learned_at FROM continuity_event e,json_each(e.audience) AS a;
        CREATE TABLE continuity_narration (
            campaign_id TEXT NOT NULL REFERENCES continuity_campaign(id),
            id TEXT NOT NULL,
            next_id INTEGER NOT NULL,
            actor_id TEXT NOT NULL,
            scene TEXT NOT NULL,
            body TEXT NOT NULL,
            PRIMARY KEY(campaign_id,id),
            UNIQUE(campaign_id,next_id)
        );
        CREATE TABLE continuity_inference (
            campaign_id TEXT NOT NULL,
            draft_id TEXT NOT NULL,
            approved_at TEXT NOT NULL,
            PRIMARY KEY(campaign_id,draft_id),
            FOREIGN KEY(campaign_id,draft_id) REFERENCES continuity_narration(campaign_id,id)
        );
    """,
    6: """
        ALTER TABLE continuity_event ADD COLUMN supersedes TEXT;
        UPDATE continuity_event SET supersedes=json_extract(parents,'$[0]')
            WHERE kind IN ('correction','withdrawal');
        CREATE INDEX continuity_event_supersedes ON continuity_event(campaign_id,supersedes);
        ALTER TABLE continuity_decision ADD COLUMN ordinal INTEGER NOT NULL DEFAULT 0;
        UPDATE continuity_decision SET ordinal=rowid;
        CREATE UNIQUE INDEX continuity_decision_order ON continuity_decision(campaign_id,ordinal);
    """,
}
