"""Continuity journal and a rebuildable legacy locator.

Canonical personal memories are always read through the original MemoryService.
The legacy locator holds identifiers and checksums, not a second copy of text.
"""
from contextlib import contextmanager
from datetime import timezone
from hashlib import sha256
import json
import sqlite3

from .privacy import safe_metadata, safe_text
from .schema import MIGRATIONS, VERSION


class Conflict(ValueError):
    pass


class Missing(LookupError):
    pass


def fingerprint(record):
    data = record.model_dump(mode="json", exclude={"access_count", "last_accessed_at"})
    data["audience"] = sorted(record.audience)
    data["tags"] = sorted(record.tags)
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class ContinuityStore:
    def __init__(self, journal, core, *, postgres=None):
        self.journal = journal
        self.core = core
        self.postgres = postgres
        if postgres is not None:
            postgres.migrate()
            return
        with self.connect(write=True) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > VERSION:
                raise RuntimeError("CONTINUITY_SCHEMA_UNSUPPORTED")
            for target in range(version + 1, VERSION + 1):
                for statement in MIGRATIONS[target].strip().split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version={target}")

    @contextmanager
    def connect(self, *, write=False):
        if self.postgres is not None:
            with self.postgres.connect(write=write) as conn:
                yield conn
            return
        conn = sqlite3.connect(self.journal, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
        finally:
            conn.close()

    def create_campaign(self, campaign):
        campaign_id = str(campaign.id)
        if not all(safe_metadata(text) for text in [campaign.title, *(p.name for p in campaign.characters)]):
            raise Conflict("CONTINUITY_DISCLOSURE_DENIED")
        roster = sorted((str(p.id), p.name, int(p.human_only)) for p in campaign.characters)
        with self.connect(write=True) as conn:
            row = conn.execute("SELECT title FROM continuity_campaign WHERE id=?", (campaign_id,)).fetchone()
            if row:
                previous = conn.execute(
                    "SELECT id, name, human_only FROM continuity_character WHERE campaign_id=? ORDER BY id", (campaign_id,)
                )
                if row["title"] != campaign.title or [tuple(p) for p in previous] != roster:
                    raise Conflict("CAMPAIGN_ID_CONFLICT")
                return False
            conn.execute("INSERT INTO continuity_campaign VALUES (?,?,?)",
                         (campaign_id, campaign.title, self.core.clock.now().isoformat()))
            conn.executemany("INSERT INTO continuity_character(id,campaign_id,name,human_only) VALUES (?,?,?,?)",
                             ((id_, campaign_id, name, human) for id_, name, human in roster))
        return True

    @staticmethod
    def _roster(conn, campaign_id):
        roster = {row["id"]: row["name"] for row in conn.execute(
            "SELECT id, name FROM continuity_character WHERE campaign_id=?", (campaign_id,)
        )}
        if not roster:
            raise Missing("CAMPAIGN_NOT_FOUND")
        return roster

    @staticmethod
    def _event(conn, campaign_id, event_id):
        row = conn.execute("SELECT * FROM continuity_event WHERE campaign_id=? AND id=?",
                           (campaign_id, event_id)).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["share_with_provider"] = bool(data["share_with_provider"])
        data["world_visible"] = bool(data["world_visible"])
        data.pop("supersedes", None)
        for key in ("audience", "parents"):
            data[key] = json.loads(data[key])
        return data

    @staticmethod
    def _withdrawn(conn, campaign_id, event_id):
        return conn.execute(
            "SELECT 1 FROM continuity_event e "
            "WHERE e.campaign_id=? AND e.supersedes=? LIMIT 1",
            (campaign_id, event_id),
        ).fetchone() is not None

    def _authorized(self, conn, campaign_id, item, viewer, *, remote=False):
        pending = [(item, False)]
        visited = set()
        while pending:
            row, historical_revision = pending.pop()
            key = (row["id"], historical_revision)
            if key in visited:
                continue
            visited.add(key)
            if (len(visited) > 64
                    or (viewer is not None and viewer not in row["audience"])
                    or (viewer is None and not row["world_visible"])
                    or (remote and not row["share_with_provider"])
                    or not (safe_metadata(row["text"]) if viewer is None
                            else safe_text(row["text"], campaign_id, viewer=viewer))
                    or not safe_metadata(row["scene"])):
                return False
            if row["kind"] in {"question", "withdrawal"}:
                return False
            if not historical_revision and self._withdrawn(conn, campaign_id, row["id"]):
                return False
            for parent in row["parents"]:
                source = self._event(conn, campaign_id, parent)
                if source is None:
                    return False
                pending.append((source, row["kind"] == "correction"))
        return True

    def add(self, campaign_id, item):
        with self.connect(write=True) as conn:
            return self.add_in_transaction(conn, campaign_id, item)

    def add_in_transaction(self, conn, campaign_id, item):
        id_ = str(item.id)
        subject = str(item.subject)
        audience = sorted(str(a) for a in item.audience)
        parents = [str(p) for p in item.parents]
        now = self.core.clock.now().astimezone(timezone.utc)
        happened = item.happened_at.isoformat() if item.happened_at else None
        roster = self._roster(conn, campaign_id)
        if not safe_metadata(item.scene):
            raise Conflict("CONTINUITY_DISCLOSURE_DENIED")
        if item.world_visible and (audience and set(audience) != roster.keys()
                                   or not safe_metadata(item.text)):
            raise Conflict("WORLD_DISCLOSURE_DENIED")
        if not (all(safe_text(item.text, campaign_id, viewer=viewer) for viewer in audience)
                if audience else safe_text(item.text, campaign_id)):
            raise Conflict("CONTINUITY_DISCLOSURE_DENIED")
        if subject not in roster or not set(audience) <= roster.keys():
            raise Conflict("CHARACTER_OUTSIDE_CAMPAIGN")
        previous = self._event(conn, campaign_id, id_)
        learned = (item.learned_at.isoformat() if item.learned_at else
                   (previous["learned_at"] if previous else now.isoformat()))
        fields = dict(scene=item.scene, subject=subject, kind=item.kind, text=item.text,
                      happened_at=happened, learned_at=learned, audience=audience, parents=parents,
                      share_with_provider=item.share_with_provider, world_visible=item.world_visible, effect=item.effect)
        if previous:
            if any(previous[key] != value for key, value in fields.items()):
                raise Conflict("EVIDENCE_ID_CONFLICT")
            return previous
        if (item.happened_at and item.happened_at.isoformat() > learned) or learned > now.isoformat():
            raise Conflict("EVIDENCE_TIME_INVALID")
        for parent in parents:
            source = self._event(conn, campaign_id, parent)
            if (source is None or self._withdrawn(conn, campaign_id, parent)
                    or source["learned_at"] > learned or not set(audience) <= set(source["audience"])
                    or (item.share_with_provider and not source["share_with_provider"])
                    or (item.world_visible and not source["world_visible"])
                    or any(not self._authorized(conn, campaign_id, source, viewer,
                                                remote=item.share_with_provider) for viewer in audience)):
                raise Conflict("EVIDENCE_PARENT_DENIED")
            if item.kind in {"correction", "withdrawal"} and source["subject"] != subject:
                raise Conflict("REVISION_SUBJECT_MISMATCH")
        conn.execute("INSERT INTO continuity_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            campaign_id, id_, item.scene, subject, item.kind, item.text, happened, learned, now.isoformat(),
            json.dumps(audience), json.dumps(parents), int(item.share_with_provider), int(item.world_visible), item.effect,
            parents[0] if item.kind in {"correction", "withdrawal"} else None,
        ))
        conn.executemany("INSERT INTO continuity_audience VALUES (?,?,?,?)",
                         ((campaign_id, viewer, id_, learned) for viewer in audience))
        return {"campaign_id": campaign_id, "id": id_, "stored_at": now.isoformat(), **fields}

    @staticmethod
    def viewer_guard(conn, campaign_id, character_id):
        state = conn.execute("SELECT role,controlled FROM continuity_play WHERE campaign_id=?",
                             (campaign_id,)).fetchone()
        if state and state["role"] == "character" and state["controlled"] != character_id:
            raise Missing("CHARACTER_NOT_FOUND")

    @staticmethod
    def evidence_ids(conn, campaign_id, viewer, *, before=None, subject=None, limit=512):
        sql = ("SELECT a.event_id FROM continuity_audience a JOIN continuity_event e"
               " ON e.campaign_id=a.campaign_id AND e.id=a.event_id"
               " WHERE a.campaign_id=? AND a.viewer=?")
        values = [campaign_id, viewer]
        if before:
            sql += " AND a.learned_at<=?"
            values.append(before)
        if subject:
            sql += " AND e.subject=?"
            values.append(subject)
        recent = [row[0] for row in conn.execute(
            sql + " ORDER BY a.learned_at DESC,a.event_id DESC LIMIT ?", (*values, limit))]
        if len(recent) < limit or before:
            return recent
        # A small historical reserve prevents new scenes from exhausting the
        # whole candidate window. Page by date to inspect any omitted middle.
        oldest = [row[0] for row in conn.execute(
            sql + " ORDER BY a.learned_at,a.event_id LIMIT ?", (*values, limit // 6))]
        return list(dict.fromkeys([*recent[:limit - len(oldest)], *oldest]))

    def inspect(self, campaign_id, character_id, limit):
        with self.connect() as conn:
            if character_id not in self._roster(conn, campaign_id):
                raise Missing("CHARACTER_NOT_FOUND")
            self.viewer_guard(conn, campaign_id, character_id)
            output = []
            for event_id in self.evidence_ids(conn, campaign_id, character_id):
                event = self._event(conn, campaign_id, event_id)
                if self._authorized(conn, campaign_id, event, character_id):
                    output.append(event)
                    if len(output) == limit:
                        break
            return output

    def _legacy_available(self, record):
        now = self.core.clock.now()
        return bool(
            record and record.owner_entity_id == "PERSON_BK" and record.archived_at is None
            and record.privacy_scope.value in {"PERSONAL", "PUBLIC"} and record.retrievability > 0
            and (record.valid_from is None or record.valid_from <= now)
            and (record.valid_until is None or now <= record.valid_until)
        )

    def refresh_legacy(self, after, limit):
        # The ID-only cursor avoids access-count side effects.
        # No ownership, timing, dialogue scope or provenance is inferred.
        ids = self.core.memory.store.scan_ids(after, limit + 1)
        with self.connect(write=True) as conn:
            for id_ in ids[:limit]:
                record = self.core.memory.get(id_)
                if self._legacy_available(record):
                    conn.execute("INSERT INTO continuity_legacy_source VALUES (?,?) "
                                 "ON CONFLICT(memory_id) DO UPDATE SET fingerprint=excluded.fingerprint",
                                 (id_, fingerprint(record)))
                else:
                    conn.execute("DELETE FROM continuity_legacy_source WHERE memory_id=?", (id_,))
        return {"processed": len(ids[:limit]), "next": ids[limit - 1] if len(ids) > limit else None}

    def legacy(self, id_):
        record = self.core.memory.get(id_)
        if not self._legacy_available(record):
            raise Missing("LEGACY_SOURCE_NOT_AVAILABLE")
        with self.connect() as conn:
            row = conn.execute("SELECT fingerprint FROM continuity_legacy_source WHERE memory_id=?",
                               (id_,)).fetchone()
        return {"source": "canonical", "indexed": bool(row and row[0] == fingerprint(record)),
                "memory_id": id_, "kind": record.kind.value,
                "provenance_kind": record.provenance.kind.value, "happened_at": None,
                "valid_from": record.valid_from, "valid_until": record.valid_until}
