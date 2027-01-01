from __future__ import annotations

from amora.latency_trace import trace_stage, trace_lock

import json
import sqlite3
import threading
from pathlib import Path
from uuid import UUID

from amora.events import PrivacyScope
from amora.storage.backend import SQLiteBackend, StorageBackend, execute_atomic_statement, is_duplicate_error
from amora.time import Clock

from .models import CognitiveJournalEntry, ConversationMessage, MessageSource, MessageStatus, SpeechSegment


class CognitiveStore:
    """Persistent conversation/journal store.

    AUTH/SECRET content is intentionally redacted before persistence. The row can
    still prove that a stage occurred without turning observability into a secret log.
    """

    def __init__(self, database_path: Path, clock: Clock, *, backend: StorageBackend | None = None) -> None:
        self.database_path = database_path
        self.clock = clock
        self._lock = threading.RLock()
        self.backend = backend or SQLiteBackend()
        self._conn = self.backend.connect(database_path)
        self.async_lane = None

    def start_async_lane(self):
        if self.backend.capabilities.remote and self.async_lane is None:
            from .storage_lane import CognitiveStorageLane
            self.async_lane = CognitiveStorageLane(self)

    async def stop_async_lane(self):
        lane = self.async_lane
        if lane is not None:
            try:
                await lane.close()
            finally:
                self.async_lane = None

    def close(self) -> None:
        with trace_lock(self._lock):
            self._conn.close()

    @staticmethod
    def _is_redacted(scope: PrivacyScope) -> bool:
        return scope in {PrivacyScope.SECRET, PrivacyScope.AUTH}


    def _message_values(self, item: ConversationMessage):
        redacted = self._is_redacted(item.privacy_scope)
        metadata = dict(item.metadata)
        if redacted:
            metadata = {"content_redacted": True}
        return (
            str(item.id), str(item.turn_id), item.speaker_id, item.addressee_id, item.source.value,
            None if redacted else item.raw_text,
            None if redacted else item.normalized_text,
            None if redacted else item.spoken_text,
            item.privacy_scope.value, int(item.remote_processing_allowed and not redacted), item.stt_confidence,
            item.provider, item.model, item.status.value, int(item.interrupted),
            str(item.source_event_id) if item.source_event_id else None, item.session_id,
            item.started_at.isoformat(), item.finished_at.isoformat() if item.finished_at else None,
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")), item.dedupe_key,
        )

    @trace_stage("message_persist")
    def put_message(self, item: ConversationMessage) -> bool:
        values = self._message_values(item)
        with trace_lock(self._lock):
            try:
                cursor = execute_atomic_statement(
                    self.backend,
                    self._conn,
                    """INSERT INTO conversation_messages(
                        id, turn_id, speaker_id, addressee_id, source, raw_text, normalized_text, spoken_text,
                        privacy_scope, remote_processing_allowed, stt_confidence, provider, model, status, interrupted,
                        source_event_id, session_id, started_at, finished_at, metadata_json, dedupe_key
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    values,
                )
                if self.backend.capabilities.name == "postgres-candidate":
                    return cursor.rowcount == 1
            except sqlite3.IntegrityError as exc:
                if not is_duplicate_error(exc):
                    raise
                return False
        return True

    def get_message_by_dedupe(self, dedupe_key: str) -> ConversationMessage | None:
        with trace_lock(self._lock):
            row = self._conn.execute("SELECT * FROM conversation_messages WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
        return self._message_from_row(row) if row else None

    @trace_stage("history_read")
    def list_messages(
        self,
        *,
        limit: int = 40,
        speaker_id: str | None = None,
        turn_id: UUID | str | None = None,
        session_id: str | None = None,
        exclude_invalidated: bool = False,
    ) -> list[ConversationMessage]:
        clauses: list[str] = []
        args: list[object] = []
        if speaker_id is not None:
            clauses.append("speaker_id = ?")
            args.append(speaker_id)
        if turn_id is not None:
            clauses.append("turn_id = ?")
            args.append(str(turn_id))
        if session_id is not None:
            clauses.append("session_id = ?")
            args.append(session_id)
        if exclude_invalidated:
            # Autonomous drafts are not dialogue until a real transport ACK.
            clauses.append("""(COALESCE(json_extract(conversation_messages.metadata_json,'$.temporal_initiative'),0) != 1
                OR (conversation_messages.speaker_id='ENTITY_AMORA' AND EXISTS (
                    SELECT 1 FROM messaging_outbound_queue sent WHERE sent.id=conversation_messages.turn_id
                    AND sent.status='sent')))""")
            clauses.append("""NOT EXISTS (
                SELECT 1 FROM conversation_messages original
                JOIN memory_reflection_invalidations x ON x.session_id=original.session_id
                AND x.native_message_hash=json_extract(original.metadata_json,'$.native_message_id_hash')
                WHERE original.turn_id=conversation_messages.turn_id
                AND original.dedupe_key='cognitive-input:' || original.turn_id
                AND COALESCE(json_extract(original.metadata_json,'$.transport_revision'),1)<=x.invalidated_through
            )""")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        args.append(max(1, min(500, int(limit))))
        with trace_lock(self._lock):
            rows = self._conn.execute(
                f"SELECT * FROM conversation_messages{where} ORDER BY started_at DESC LIMIT ?", tuple(args)
            ).fetchall()
        return [self._message_from_row(row) for row in reversed(rows)]

    @trace_stage("history_read")
    def owner_day_conversations(
        self, owner_id: str, start_utc, end_utc, *, terms=frozenset(),
        limit: int = 4, scan_limit: int = 512, include_delivery_evidence: bool = False,
    ) -> tuple[list[dict], bool]:
        """Retrieve real owner DM inputs and sent Amora replies, read-only.

        SQL scopes the principal, privacy, transport and invalidations *before*
        any content leaves storage. Historical transport timestamps are
        checked by the same trusted observed_timestamp as normal Core history.
        """
        from amora.cognition.temporal import observed_timestamp
        from amora.memory.recall_delivery import history_source_reference, sent_reply_reference
        from amora.memory.recall_intent import topic_terms
        from amora.messaging.session_identity import messaging_session_ref

        if (not owner_id or start_utc.tzinfo is None or end_utc.tzinfo is None
                or not start_utc < end_utc):
            raise ValueError("INVALID_OWNER_DAY_QUERY")
        limit = max(1, min(6, int(limit)))
        scan_limit = max(limit, min(512, int(scan_limit)))
        rows = self._owner_day_source_rows(
            owner_id, start_utc.isoformat(), end_utc.isoformat(), scan_limit,
        )
        scanned_complete = len(rows) <= scan_limit
        selected = []
        for row in rows[:scan_limit]:
            message = self._message_from_row(row)
            instant, _ = observed_timestamp(message)
            if instant is None or not start_utc <= instant < end_utc:
                continue
            text = (message.raw_text or message.normalized_text or "").strip()
            if not text or (terms and not terms <= topic_terms(text)):
                continue
            selected.append({
                "turn_id": str(message.turn_id),
                "session_id": message.session_id,
                "at": instant,
                "user_text": text,
                "reply_text": None,
                **({"delivery_evidence": {"source": history_source_reference(row)}}
                   if include_delivery_evidence else {}),
            })
        # Never describe a queued, cancelled or failed draft as "she said".
        visible = selected[:limit]
        if visible:
            by_turn = {entry["turn_id"]: entry for entry in visible}
            reply_rows = self._owner_day_outbound_rows(owner_id, tuple(by_turn))
            for reply in reply_rows:
                metadata = json.loads(reply["metadata_json"] or "{}")
                entry = by_turn.get(str(metadata.get("cognitive_turn_id") or ""))
                if (entry is not None and entry["reply_text"] is None
                        and entry["session_id"] == messaging_session_ref(
                            "discord", reply["account_scope"], reply["conversation_id"])
                        and reply["text"] and reply["text"].strip()):
                    entry["reply_text"] = reply["text"].strip()
                    if include_delivery_evidence:
                        entry["delivery_evidence"]["reply"] = sent_reply_reference(reply)
        return visible, scanned_complete


    def _owner_day_source_rows(self, owner_id, start, end, scan_limit):
        sql = """
            SELECT m.* FROM conversation_messages m
            WHERE m.speaker_id=? AND m.addressee_id='ENTITY_AMORA'
              AND m.dedupe_key='cognitive-input:' || m.turn_id
              AND m.session_id IS NOT NULL AND m.status='received'
              AND m.privacy_scope IN ('PERSONAL', 'PRIVATE')
              AND json_extract(m.metadata_json,'$.surface')='platform_messaging'
              AND json_extract(m.metadata_json,'$.platform')='discord'
              AND json_extract(m.metadata_json,'$.channel_type')='dm'
              AND COALESCE(json_extract(m.metadata_json,'$.test_mode'),0)=0
              AND COALESCE(json_extract(m.metadata_json,'$.observed_only'),0)=0
              AND NOT EXISTS (
                SELECT 1 FROM memory_reflection_invalidations x
                WHERE x.session_id=m.session_id
                  AND x.native_message_hash=json_extract(m.metadata_json,'$.native_message_id_hash')
                  AND x.invalidated_through>=COALESCE(
                      json_extract(m.metadata_json,'$.transport_revision'),1)
              )
              AND (
                (julianday(m.started_at)>=julianday(?) AND julianday(m.started_at)<julianday(?))
                OR (julianday(json_extract(m.metadata_json,'$.platform_sent_at'))>=julianday(?)
                    AND julianday(json_extract(m.metadata_json,'$.platform_sent_at'))<julianday(?))
              )
            ORDER BY julianday(m.started_at), m.id LIMIT ?
        """
        with trace_lock(self._lock):
            rows = self._conn.execute(
                sql, (owner_id, start, end, start, end, scan_limit + 1),
            ).fetchall()

        return rows

    def _owner_day_outbound_rows(self, owner_id, turn_ids):
        placeholders = ",".join("?" for _ in turn_ids)
        with trace_lock(self._lock):
            reply_rows = self._conn.execute(
                "SELECT id,account_scope,conversation_id,text,metadata_json "
                "FROM messaging_outbound_queue "
                "WHERE platform='discord' AND target_entity_id=? AND status='sent' "
                "AND json_extract(metadata_json,'$.cognitive_turn_id') IN (" + placeholders + ") "
                "ORDER BY created_at,id",
                (owner_id, *turn_ids),
            ).fetchall()
        return reply_rows

    @trace_stage("history_read")
    def owner_turn_conversations(self, owner_id: str, turn_ids, *, include_delivery_evidence: bool = False) -> dict[str, dict]:
        """Join an eligible memory's source turn to delivered DM speech.

        Uses the original, never rewritten, persisted user utterance and sent
        outbound. Returns only validated owner-private sources. No inference,
        remote provider, or storage side effect is involved.
        """
        from uuid import UUID
        from amora.memory.recall_delivery import history_source_reference, sent_reply_reference
        from amora.cognition.temporal import observed_timestamp
        from amora.messaging.session_identity import messaging_session_ref

        if not owner_id:
            return {}
        valid = set()
        for value in tuple(turn_ids)[:12]:
            try:
                valid.add(str(UUID(str(value))))
            except (ValueError, TypeError, AttributeError):
                continue
        turns = tuple(sorted(valid))[:6]
        if not turns:
            return {}
        source_rows = self._owner_turn_source_rows(owner_id, turns)
        matches = {}
        for row in source_rows:
            message = self._message_from_row(row)
            instant, _ = observed_timestamp(message)
            content = (message.raw_text or message.normalized_text or "").strip()
            if not content or instant is None:
                continue
            matches[str(message.turn_id)] = {
                "at": instant,
                "user_text": content,
                "session_id": message.session_id,
                "remote_processing_allowed": bool(message.remote_processing_allowed),
                "privacy_scope": message.privacy_scope.value,
                "reply_text": None,
                **({"delivery_evidence": {"source": history_source_reference(row)}}
                   if include_delivery_evidence else {}),
            }
        if matches:
            reply_rows = self._owner_day_outbound_rows(owner_id, tuple(matches))
            for reply in reply_rows:
                metadata = json.loads(reply["metadata_json"] or "{}")
                found = matches.get(str(metadata.get("cognitive_turn_id") or ""))
                if (found is not None and found["reply_text"] is None
                        and found["session_id"] == messaging_session_ref(
                            "discord", reply["account_scope"], reply["conversation_id"])
                        and reply["text"] and reply["text"].strip()):
                    found["reply_text"] = reply["text"].strip()
                    if include_delivery_evidence:
                        found["delivery_evidence"]["reply"] = sent_reply_reference(reply)
        return matches

    def _owner_turn_source_rows(self, owner_id, turn_ids):
        marks = ",".join("?" for _ in turn_ids)
        sql = """
            SELECT m.* FROM conversation_messages m
            WHERE m.speaker_id=? AND m.addressee_id='ENTITY_AMORA'
              AND m.turn_id IN (""" + marks + """)
              AND m.dedupe_key='cognitive-input:' || m.turn_id
              AND m.session_id IS NOT NULL AND m.status='received'
              AND m.privacy_scope IN ('PERSONAL','PRIVATE')
              AND json_extract(m.metadata_json,'$.surface')='platform_messaging'
              AND json_extract(m.metadata_json,'$.platform')='discord'
              AND json_extract(m.metadata_json,'$.channel_type')='dm'
              AND COALESCE(json_extract(m.metadata_json,'$.test_mode'),0)=0
              AND COALESCE(json_extract(m.metadata_json,'$.observed_only'),0)=0
              AND NOT EXISTS (
                SELECT 1 FROM memory_reflection_invalidations x
                WHERE x.session_id=m.session_id
                  AND x.native_message_hash=json_extract(m.metadata_json,'$.native_message_id_hash')
                  AND x.invalidated_through>=COALESCE(
                      json_extract(m.metadata_json,'$.transport_revision'),1)
              )
            ORDER BY m.started_at,m.id LIMIT 6
        """
        with trace_lock(self._lock):
            return self._conn.execute(sql, (owner_id, *turn_ids)).fetchall()


    def owner_topic_source_rows(self,owner_id,*,remote=False,session=None,before=None,limit=64,offset=0,
                                project_only=False):
        if owner_id!="PERSON_BK" or (remote and (not session or before is None or project_only)):
            return []
        stamp=before.isoformat() if before is not None else None
        sql = """
            SELECT m.* FROM conversation_messages m
            WHERE m.speaker_id=? AND m.addressee_id='ENTITY_AMORA'
              AND m.dedupe_key='cognitive-input:' || m.turn_id
              AND m.session_id IS NOT NULL AND m.status='received'
              AND m.privacy_scope IN ('PERSONAL','PRIVATE')
              AND json_extract(m.metadata_json,'$.surface')='platform_messaging'
              AND json_extract(m.metadata_json,'$.platform')='discord'
              AND json_extract(m.metadata_json,'$.channel_type')='dm'
              AND COALESCE(json_extract(m.metadata_json,'$.test_mode'),0)=0
              AND COALESCE(json_extract(m.metadata_json,'$.observed_only'),0)=0
              AND NOT EXISTS (
                SELECT 1 FROM memory_reflection_invalidations x
                WHERE x.session_id=m.session_id
                  AND x.native_message_hash=json_extract(m.metadata_json,'$.native_message_id_hash')
                  AND x.invalidated_through>=COALESCE(
                      json_extract(m.metadata_json,'$.transport_revision'),1)
              )
              AND (?=0 OR (m.remote_processing_allowed=1 AND m.privacy_scope='PERSONAL'))
              AND (? IS NULL OR m.session_id=?)
              AND (? IS NULL OR julianday(m.started_at)<julianday(?))
              AND (?=0 OR instr(lower(m.raw_text), 'projet')>0)
            ORDER BY m.started_at DESC,m.id DESC LIMIT ? OFFSET ?
        """
        with trace_lock(self._lock):
            return self._conn.execute(sql,(owner_id,int(remote),session,session,stamp,stamp,int(project_only),
                max(1,min(64,int(limit))),max(0,min(448,int(offset))))).fetchall()

    def source_invalidated(self, session_id, native_message_hash, revision):
        with trace_lock(self._lock):
            row = self._conn.execute(
                "SELECT 1 FROM memory_reflection_invalidations WHERE session_id=? "
                "AND native_message_hash=? AND invalidated_through>=?",
                (session_id, native_message_hash, revision),
            ).fetchone()
        return row is not None

    def reflection_lease_valid(self, turn_id, lease_token):
        with trace_lock(self._lock):
            row = self._conn.execute(
                "SELECT 1 FROM memory_reflection_jobs WHERE turn_id=? AND status='claimed' "
                "AND lease_token=? AND lease_until>?",
                (str(turn_id), lease_token, self.clock.now().isoformat()),
            ).fetchone()
        return row is not None

    def update_message_delivery(
        self,
        message_id: UUID | str,
        *,
        status: MessageStatus,
        spoken_text: str | None = None,
        interrupted: bool | None = None,
    ) -> bool:
        with trace_lock(self._lock), self._conn:
            row = self._conn.execute("SELECT privacy_scope FROM conversation_messages WHERE id = ?", (str(message_id),)).fetchone()
            if row is None:
                return False
            redacted = row["privacy_scope"] in {PrivacyScope.SECRET.value, PrivacyScope.AUTH.value}
            cur = self._conn.execute(
                """UPDATE conversation_messages
                   SET status = ?, spoken_text = COALESCE(?, spoken_text), interrupted = COALESCE(?, interrupted),
                       finished_at = CASE WHEN ? IN ('spoken','interrupted','failed') THEN ? ELSE finished_at END
                   WHERE id = ?""",
                (
                    status.value,
                    None if redacted else spoken_text,
                    None if interrupted is None else int(interrupted),
                    status.value,
                    self.clock.now().isoformat(),
                    str(message_id),
                ),
            )
            return cur.rowcount > 0


    def _journal_values(self, entry: CognitiveJournalEntry):
        redacted = self._is_redacted(entry.privacy_scope)
        summary = "REDACTED" if redacted and entry.summary else entry.summary
        payload = {} if redacted else entry.payload
        metadata = dict(entry.metadata)
        if redacted:
            metadata = {"content_redacted": True}
        return (
            str(entry.id), str(entry.turn_id), entry.stage.value, entry.timestamp.isoformat(), entry.source,
            summary, json.dumps(entry.reason_codes, ensure_ascii=False),
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")), entry.privacy_scope.value,
            entry.provider, entry.model, entry.duration_ms,
            str(entry.correlation_id) if entry.correlation_id else None, entry.error_code,
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")), entry.dedupe_key,
        )

    @trace_stage("journal_persist")
    def put_journal(self, entry: CognitiveJournalEntry) -> bool:
        values = self._journal_values(entry)
        with trace_lock(self._lock):
            cursor = execute_atomic_statement(
                self.backend,
                self._conn,
                """INSERT INTO cognitive_journal(
                    id, turn_id, stage, timestamp, source, summary, reason_codes_json, payload_json,
                    privacy_scope, provider, model, duration_ms, correlation_id, error_code, metadata_json, dedupe_key
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(dedupe_key) DO NOTHING""",
                values,
            )
            if cursor.rowcount not in {0, 1}:
                raise sqlite3.DatabaseError("SQL_UNEXPECTED_ROWCOUNT")
        return cursor.rowcount == 1

    @trace_stage("text_final_journals")
    def put_text_final_journals(self, entries):
        """Keep both journal contracts, but persist them in one SQL statement."""
        if len(entries) != 2 or any(
                entry.stage.value != "response_planned"
                or entry.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}
                for entry in entries):
            raise ValueError("INVALID_TEXT_FINAL_JOURNALS")
        values = tuple(value for entry in entries for value in self._journal_values(entry))
        with trace_lock(self._lock):
            execute_atomic_statement(
                self.backend, self._conn,
                """INSERT INTO cognitive_journal(
                    id, turn_id, stage, timestamp, source, summary, reason_codes_json, payload_json,
                    privacy_scope, provider, model, duration_ms, correlation_id, error_code, metadata_json, dedupe_key
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?), (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(dedupe_key) DO NOTHING""", values,
            )

    def journal_for_turn(self, turn_id: UUID | str) -> list[CognitiveJournalEntry]:
        with trace_lock(self._lock):
            rows = self._conn.execute(
                "SELECT * FROM cognitive_journal WHERE turn_id = ? ORDER BY timestamp, rowid", (str(turn_id),)
            ).fetchall()
        return [self._journal_from_row(row) for row in rows]

    def recent_journal(self, *, limit: int = 100) -> list[CognitiveJournalEntry]:
        with trace_lock(self._lock):
            rows = self._conn.execute(
                "SELECT * FROM cognitive_journal ORDER BY timestamp DESC LIMIT ?", (max(1, min(1000, int(limit))),)
            ).fetchall()
        return [self._journal_from_row(row) for row in reversed(rows)]

    @staticmethod
    def _segment_values(segment: SpeechSegment):
        return (
            str(segment.id), str(segment.turn_id), segment.ordinal, segment.display_text, segment.speech_text,
            segment.status.value, segment.tts_provider, segment.voice_id, segment.queued_at.isoformat(),
            segment.started_at.isoformat() if segment.started_at else None,
            segment.finished_at.isoformat() if segment.finished_at else None, int(segment.interrupted),
            json.dumps(segment.metadata, ensure_ascii=False, separators=(",", ":")),
        )

    @trace_stage("segment_persist")
    def put_segment(self, segment: SpeechSegment) -> bool:
        with trace_lock(self._lock):
            try:
                cursor = execute_atomic_statement(
                    self.backend,
                    self._conn,
                    """INSERT INTO speech_segments(
                        id, turn_id, ordinal, display_text, speech_text, status, tts_provider, voice_id,
                        queued_at, started_at, finished_at, interrupted, metadata_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    self._segment_values(segment),
                )
                if self.backend.capabilities.name == "postgres-candidate":
                    return cursor.rowcount == 1
            except sqlite3.IntegrityError as exc:
                if not is_duplicate_error(exc):
                    raise
                return False
        return True

    @trace_stage("text_batch_persist")
    def persist_text_batch(self, records, *, session_id, native_hash, revision):
        """Commit fresh text-only history atomically; never retry uncertain writes.

        Each record contains the legacy segment, history row and journal.
        Existing partial turns use the original recovery path instead.
        """
        if not records:
            return False
        turn_id = str(records[0][0].turn_id)
        if any(str(segment.turn_id) != turn_id or str(message.turn_id) != turn_id
               or str(entry.turn_id) != turn_id
               or message.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}
               for segment, message, entry in records):
            raise ValueError("INVALID_TEXT_BATCH")
        with trace_lock(self._lock), self._conn:
            if session_id and native_hash and isinstance(revision, int):
                if self.source_invalidated(session_id, native_hash, revision):
                    from amora.messaging.generation_lifecycle import InboundGenerationLost
                    raise InboundGenerationLost("INBOUND_SOURCE_INVALIDATED")
            if self._conn.execute(
                    "SELECT 1 FROM speech_segments WHERE turn_id=? "
                    "UNION ALL SELECT 1 FROM conversation_messages "
                    "WHERE turn_id=? AND speaker_id='ENTITY_AMORA' LIMIT 1",
                    (turn_id, turn_id)).fetchone() is not None:
                return False
            for sql, values in (
                ("""INSERT INTO speech_segments(
                        id, turn_id, ordinal, display_text, speech_text, status, tts_provider, voice_id,
                        queued_at, started_at, finished_at, interrupted, metadata_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 [self._segment_values(segment) for segment, _, _ in records]),
                ("""INSERT INTO conversation_messages(
                        id, turn_id, speaker_id, addressee_id, source, raw_text, normalized_text, spoken_text,
                        privacy_scope, remote_processing_allowed, stt_confidence, provider, model, status, interrupted,
                        source_event_id, session_id, started_at, finished_at, metadata_json, dedupe_key
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 [self._message_values(message) for _, message, _ in records]),
                ("""INSERT INTO cognitive_journal(
                    id, turn_id, stage, timestamp, source, summary, reason_codes_json, payload_json,
                    privacy_scope, provider, model, duration_ms, correlation_id, error_code, metadata_json, dedupe_key
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(dedupe_key) DO NOTHING""",
                 [self._journal_values(entry) for _, _, entry in records]),
            ):
                self._conn.executemany(sql, values)
        return True

    @trace_stage("segments_read")
    def list_segments(self, turn_id: UUID | str) -> list[SpeechSegment]:
        with trace_lock(self._lock):
            rows = self._conn.execute(
                "SELECT * FROM speech_segments WHERE turn_id = ? ORDER BY ordinal", (str(turn_id),)
            ).fetchall()
        return [self._segment_from_row(row) for row in rows]

    def set_segment_status(self, segment_id: UUID | str, status: MessageStatus, *, interrupted: bool = False) -> bool:
        now = self.clock.now().isoformat()
        started = now if status == MessageStatus.SPEAKING else None
        finished = now if status in {MessageStatus.SPOKEN, MessageStatus.INTERRUPTED, MessageStatus.FAILED} else None
        with trace_lock(self._lock):
            cur = execute_atomic_statement(
                self.backend,
                self._conn,
                """UPDATE speech_segments SET status=?, interrupted=?,
                   started_at=COALESCE(started_at, ?), finished_at=COALESCE(finished_at, ?)
                   WHERE id=?""",
                (status.value, int(interrupted), started, finished, str(segment_id)),
            )
            return cur.rowcount > 0

    def record_usage(
        self,
        *,
        provider: str,
        model: str,
        task_class: str,
        success: bool,
        turn_id: UUID | str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: float | None = None,
        status_code: int | None = None,
        remaining_requests: int | None = None,
        remaining_tokens: int | None = None,
        metadata: dict[str, object] | None = None,
    ) -> None:
        with trace_lock(self._lock), self._conn:
            self._conn.execute(
                """INSERT INTO model_usage(timestamp, provider, model, task_class, success, input_tokens, output_tokens,
                   latency_ms, status_code, rate_limit_remaining_requests, rate_limit_remaining_tokens, turn_id, metadata_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.clock.now().isoformat(), provider, model, task_class, int(success), input_tokens, output_tokens,
                    latency_ms, status_code, remaining_requests, remaining_tokens, str(turn_id) if turn_id else None,
                    json.dumps(metadata or {}, ensure_ascii=False, separators=(",", ":")),
                ),
            )

    def message_count(self) -> int:
        with trace_lock(self._lock):
            row = self._conn.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()
            return int(row[0]) if row else 0

    def journal_count(self) -> int:
        with trace_lock(self._lock):
            row = self._conn.execute("SELECT COUNT(*) FROM cognitive_journal").fetchone()
            return int(row[0]) if row else 0

    @staticmethod
    def _message_from_row(row: sqlite3.Row) -> ConversationMessage:
        return ConversationMessage(
            id=row["id"], turn_id=row["turn_id"], speaker_id=row["speaker_id"], addressee_id=row["addressee_id"],
            source=MessageSource(row["source"]), raw_text=row["raw_text"], normalized_text=row["normalized_text"],
            spoken_text=row["spoken_text"], privacy_scope=PrivacyScope(row["privacy_scope"]),
            remote_processing_allowed=bool(row["remote_processing_allowed"]), stt_confidence=row["stt_confidence"],
            provider=row["provider"], model=row["model"], status=MessageStatus(row["status"]),
            interrupted=bool(row["interrupted"]), source_event_id=row["source_event_id"], session_id=row["session_id"],
            started_at=row["started_at"], finished_at=row["finished_at"], metadata=json.loads(row["metadata_json"]),
            dedupe_key=row["dedupe_key"],
        )

    @staticmethod
    def _journal_from_row(row: sqlite3.Row) -> CognitiveJournalEntry:
        return CognitiveJournalEntry(
            id=row["id"], turn_id=row["turn_id"], stage=row["stage"], timestamp=row["timestamp"], source=row["source"],
            summary=row["summary"], reason_codes=json.loads(row["reason_codes_json"]), payload=json.loads(row["payload_json"]),
            privacy_scope=PrivacyScope(row["privacy_scope"]), provider=row["provider"], model=row["model"],
            duration_ms=row["duration_ms"], correlation_id=row["correlation_id"], error_code=row["error_code"],
            metadata=json.loads(row["metadata_json"]), dedupe_key=row["dedupe_key"],
        )

    @staticmethod
    def _segment_from_row(row: sqlite3.Row) -> SpeechSegment:
        return SpeechSegment(
            id=row["id"], turn_id=row["turn_id"], ordinal=row["ordinal"], display_text=row["display_text"],
            speech_text=row["speech_text"], status=MessageStatus(row["status"]), tts_provider=row["tts_provider"],
            voice_id=row["voice_id"], queued_at=row["queued_at"], started_at=row["started_at"],
            finished_at=row["finished_at"], interrupted=bool(row["interrupted"]), metadata=json.loads(row["metadata_json"]),
        )