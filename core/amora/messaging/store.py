from __future__ import annotations

from amora.latency_trace import trace_stage, trace_lock

import json
from datetime import datetime, timedelta
from uuid import UUID

from amora.storage.backend import execute_atomic_statement
from amora.time import Clock

from .generation_lifecycle import InboundGenerationLost
from .discord_voice import VOICE_REQUEST
from .session_identity import messaging_session_ref
from .detail_delivery import SECTION, discord_message_id, early_section_id
from .delivery_segments import CHECKPOINT, DeliveryCheckpoint, split_delivery_text
from .models import (
    AuditDirection,
    ChannelType,
    MessagingAuditRecord,
    MessagingPlatform,
    OutboundMessage,
    OutboundStatus,
    PresenceSnapshot,
    PresenceState,
    RoutingAction,
)


class MessagingStore:
    """Persistence facade over the canonical Amora database.

    Messaging history is intentionally separate from Memory. This store may keep
    private platform identifiers for operator audit, but callers must use explicit
    private/admin surfaces to reveal them. Health/state projections expose counts
    only.
    """

    def __init__(self, database, clock: Clock) -> None:
        self.database = database
        self.clock = clock

    @trace_stage("audit_persist")
    def append_audit(self, record: MessagingAuditRecord) -> bool:
        values = (
            str(record.id),
            record.platform.value,
            record.account_scope,
            record.conversation_id,
            record.message_id,
            record.direction.value,
            record.channel_type.value,
            record.sender_external_id,
            record.speaker_entity_id,
            record.text,
            record.reply_to_message_id,
            record.reply_to_author_entity_id,
            json.dumps(record.mentions, ensure_ascii=False, separators=(",", ":")),
            record.routing_action.value if record.routing_action else None,
            json.dumps(record.reason_codes, ensure_ascii=False, separators=(",", ":")),
            int(record.responded),
            record.timestamp.isoformat(),
            json.dumps(record.metadata, ensure_ascii=False, separators=(",", ":")),
        )
        with trace_lock(self.database._lock):
            try:
                cursor = execute_atomic_statement(
                    self.database.backend,
                    self.database._conn,
                    """INSERT INTO messaging_audit(
                           id, platform, account_scope, conversation_id, message_id,
                           direction, channel_type, sender_external_id, speaker_entity_id,
                           text, reply_to_message_id, reply_to_author_entity_id,
                           mentions_json, routing_action, reason_codes_json, responded,
                           timestamp, metadata_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    values,
                )
                if self.database.backend.capabilities.name == "postgres-candidate":
                    return cursor.rowcount == 1
                return True
            except Exception as exc:
                if "UNIQUE" not in str(exc).upper() and "DUPLICATE" not in str(exc).upper():
                    raise
                return False

    def get_audit(
        self,
        *,
        platform: MessagingPlatform | str,
        account_scope: str,
        conversation_id: str,
        message_id: str,
        direction: AuditDirection = AuditDirection.INBOUND,
    ) -> MessagingAuditRecord | None:
        platform_value = platform.value if isinstance(platform, MessagingPlatform) else str(platform)
        with trace_lock(self.database._lock):
            row = self.database._conn.execute(
                """SELECT * FROM messaging_audit
                   WHERE platform=? AND account_scope=? AND conversation_id=?
                     AND message_id=? AND direction=? LIMIT 1""",
                (platform_value, account_scope, conversation_id, message_id, direction.value),
            ).fetchone()
        return self._audit_from_row(row) if row is not None else None

    def has_audit(
        self,
        *,
        platform: MessagingPlatform | str,
        account_scope: str,
        conversation_id: str,
        message_id: str,
        direction: AuditDirection = AuditDirection.INBOUND,
    ) -> bool:
        return self.get_audit(
            platform=platform,
            account_scope=account_scope,
            conversation_id=conversation_id,
            message_id=message_id,
            direction=direction,
        ) is not None

    def mark_inbound_responded(
        self,
        *,
        platform: MessagingPlatform,
        account_scope: str,
        conversation_id: str,
        message_id: str,
    ) -> None:
        with trace_lock(self.database._lock):
            execute_atomic_statement(
                self.database.backend,
                self.database._conn,
                """UPDATE messaging_audit SET responded=1
                   WHERE platform=? AND account_scope=? AND conversation_id=?
                     AND message_id=? AND direction='inbound'""",
                (platform.value, account_scope, conversation_id, message_id),
            )

    def add_inbound_reason(
        self,
        *,
        platform: MessagingPlatform,
        account_scope: str,
        conversation_id: str,
        message_id: str,
        reason: str,
    ) -> None:
        with trace_lock(self.database._lock), self.database._conn:
            row = self.database._conn.execute(
                """SELECT reason_codes_json FROM messaging_audit
                   WHERE platform=? AND account_scope=? AND conversation_id=?
                     AND message_id=? AND direction='inbound'""",
                (platform.value, account_scope, conversation_id, message_id),
            ).fetchone()
            if row is None:
                return
            reasons = list(json.loads(row["reason_codes_json"] or "[]"))
            if reason not in reasons:
                reasons.append(reason[:120])
            self.database._conn.execute(
                """UPDATE messaging_audit SET reason_codes_json=?
                   WHERE platform=? AND account_scope=? AND conversation_id=?
                     AND message_id=? AND direction='inbound'""",
                (
                    json.dumps(reasons, ensure_ascii=False, separators=(",", ":")),
                    platform.value,
                    account_scope,
                    conversation_id,
                    message_id,
                ),
            )

    def count_audit(self) -> int:
        with trace_lock(self.database._lock):
            row = self.database._conn.execute("SELECT COUNT(*) FROM messaging_audit").fetchone()
        return int(row[0]) if row else 0

    def list_audit(
        self,
        *,
        platform: MessagingPlatform | None = None,
        conversation_id: str | None = None,
        limit: int = 100,
    ) -> tuple[MessagingAuditRecord, ...]:
        limit = max(1, min(500, int(limit)))
        clauses: list[str] = []
        params: list[object] = []
        if platform is not None:
            clauses.append("platform=?")
            params.append(platform.value)
        if conversation_id is not None:
            clauses.append("conversation_id=?")
            params.append(conversation_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with trace_lock(self.database._lock):
            rows = self.database._conn.execute(
                f"SELECT * FROM messaging_audit{where} ORDER BY timestamp DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return tuple(self._audit_from_row(row) for row in rows)

    def disclosure_is_current(self, message: OutboundMessage) -> bool:
        """Recheck the single-use grant against the current source version."""
        from amora.memory.disclosure import SHAREABLE_MEMORY_SQL
        from .explicit_memory import OWNER_ENTITY_ID
        grant = message.metadata.get("memory_disclosure")
        if not isinstance(grant, dict):
            return False
        now = self.clock.now().isoformat()
        session_id = messaging_session_ref(message.platform.value, message.account_scope, message.conversation_id)
        if (grant.get("session_id") != session_id
                or grant.get("turn_id") != message.metadata.get("cognitive_turn_id")
                or grant.get("owner_id") != OWNER_ENTITY_ID
                or message.target_entity_id != OWNER_ENTITY_ID
                or not grant.get("record_id") or not grant.get("updated_at")
                or not grant.get("expires_at") or grant["expires_at"] <= now):
            return False
        # Check both the exact authorized source and its conversational
        # expression. A wording change must never bypass a literal guard.
        from .disclosure import public_text_allowed, audience_text_allowed
        source_excerpt = grant.get("source_excerpt", message.text)
        if (not isinstance(source_excerpt, str)
                or not public_text_allowed(source_excerpt)
                or not audience_text_allowed(source_excerpt, audience_id=session_id)
                or not public_text_allowed(message.text)
                or not audience_text_allowed(message.text, audience_id=session_id)):
            return False
        with trace_lock(self.database._lock):
            row = self.database._conn.execute(
                "SELECT 1 FROM memory_records m WHERE " + SHAREABLE_MEMORY_SQL +
                " AND m.id=? AND m.updated_at=?",
                (OWNER_ENTITY_ID, now, now, grant["record_id"], grant["updated_at"]),
            ).fetchone()
        return row is not None

    def put_outbound(self, message: OutboundMessage, *, generation_lease=None) -> bool:
        values = (
            str(message.id), message.platform.value, message.account_scope, message.conversation_id,
            message.target_entity_id, message.text, message.reply_to_message_id,
            json.dumps(message.mention_actor_ids, separators=(",", ":")), message.source_message_id,
            message.created_at.isoformat(), message.status.value,
            json.dumps(message.metadata, ensure_ascii=False, separators=(",", ":")),
        )
        sql = """INSERT INTO messaging_outbound_queue(
                    id,platform,account_scope,conversation_id,target_entity_id,text,reply_to_message_id,
                    mention_actor_ids_json,source_message_id,created_at,status,metadata_json
                 ) """
        if generation_lease is None:
            sql += "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
        else:
            turn_id, token = generation_lease
            sql += """SELECT ?,?,?,?,?,?,?,?,?,?,?,? WHERE EXISTS (
                SELECT 1 FROM messaging_inbound_generation g
                WHERE g.turn_id=? AND g.lease_token=? AND g.lease_until>?
                AND NOT EXISTS (SELECT 1 FROM memory_reflection_invalidations x
                    WHERE x.session_id=g.session_id AND x.native_message_hash=g.native_message_hash
                    AND x.invalidated_through>=g.transport_revision))"""
            values += (turn_id, token, self.clock.now().isoformat())
        grant = message.metadata.get("memory_disclosure")
        if grant is not None:
            from amora.memory.disclosure import SHAREABLE_MEMORY_SQL
            from .explicit_memory import OWNER_ENTITY_ID
            if (generation_lease is None or not isinstance(grant, dict)
                    or grant.get("turn_id") != generation_lease[0]
                    or grant.get("owner_id") != OWNER_ENTITY_ID
                    or message.target_entity_id != OWNER_ENTITY_ID):
                raise InboundGenerationLost("MEMORY_DISCLOSURE_GRANT_INVALID")
            now = self.clock.now().isoformat()
            if not self.disclosure_is_current(message):
                raise InboundGenerationLost("MEMORY_DISCLOSURE_GRANT_INVALID")
            sql += " AND EXISTS (SELECT 1 FROM memory_records m WHERE " + SHAREABLE_MEMORY_SQL + " AND m.id=? AND m.updated_at=?)"
            values += (OWNER_ENTITY_ID, now, now, grant.get("record_id"), grant.get("updated_at"))
            sql += " AND EXISTS (SELECT 1 FROM messaging_inbound_generation g WHERE g.turn_id=? AND g.session_id=?)"
            values += (generation_lease[0], grant.get("session_id"))
        sql += " ON CONFLICT(id) DO NOTHING"
        with trace_lock(self.database._lock):
            cursor = execute_atomic_statement(self.database.backend, self.database._conn, sql, values)
            if cursor.rowcount == 1:
                return True
            if self.database._conn.execute("SELECT 1 FROM messaging_outbound_queue WHERE id=?",
                                           (str(message.id),)).fetchone():
                return False
            if generation_lease is not None:
                raise InboundGenerationLost("INBOUND_GENERATION_LEASE_LOST")
            raise RuntimeError("OUTBOUND_INSERT_UNEXPECTED_ROWCOUNT")

    @trace_stage("outbound_persist")
    def persist_prepared_reply(self, message, decision, outbound, reason_codes, *, lease, native_hash):
        native_source_id = message.native_source_message_id
        metadata = outbound.metadata
        inserted = (self.put_outbound(outbound, generation_lease=lease)
                    if lease is not None else self.put_outbound(outbound))
        if not inserted:
            existing = self.get_outbound(outbound.id)
            if existing is None:
                raise RuntimeError("deterministic outbound insert conflicted without readable row")
            outbound = existing
        self.append_audit(
            MessagingAuditRecord(
                platform=message.platform,
                account_scope=message.account_scope,
                conversation_id=message.conversation_id,
                message_id=str(outbound.id),
                direction=AuditDirection.OUTBOUND,
                channel_type=message.channel_type,
                speaker_entity_id="ENTITY_AMORA",
                text=outbound.text,
                reply_to_message_id=native_source_id,
                routing_action=RoutingAction.RESPOND,
                reason_codes=reason_codes,
                responded=True,
                timestamp=outbound.created_at,
                metadata={
                    "outbound_id": str(outbound.id),
                    "source_message_id_hash": native_hash,
                    "target_entity_id": decision.speaker_entity_id,
                    "transport_revision": message.transport_revision,
                    **{
                        key: value
                        for key, value in metadata.items()
                        if key.startswith("presence_control_") or key == "local_control"
                    },
                },
            )
        )
        self.mark_inbound_responded(
            platform=message.platform,
            account_scope=message.account_scope,
            conversation_id=message.conversation_id,
            message_id=message.message_id,
        )
        return outbound

    def get_outbound(self, message_id: UUID | str) -> OutboundMessage | None:
        with trace_lock(self.database._lock):
            row = self.database._conn.execute(
                "SELECT * FROM messaging_outbound_queue WHERE id=?",
                (str(message_id),),
            ).fetchone()
        return self._outbound_from_row(row) if row is not None else None

    def discord_voice_claim(self, message_id: UUID, account: str, lease: str) -> OutboundMessage | None:
        """Recheck the private source-owned outbox lease before and after rendering."""
        with trace_lock(self.database._lock):
            row = self.database._conn.execute(
                "SELECT * FROM messaging_outbound_queue WHERE id=?", (str(message_id),),
            ).fetchone()
            if (row is None or row["status"] != "claimed" or row["claimed_at"] != lease
                    or not row["claim_expires_at"]
                    or datetime.fromisoformat(row["claim_expires_at"]) <= self.clock.now()):
                return None
            item = self._outbound_from_row(row)
            if (item.platform != MessagingPlatform.DISCORD or item.account_scope != account
                    or item.target_entity_id != "PERSON_BK" or not item.source_message_id
                    or item.source_message_id != item.reply_to_message_id
                    or item.metadata.get(VOICE_REQUEST) is not True):
                return None
            return item

    def _detail_delivery_allowed(self, candidate):
        meta = candidate.metadata.get(SECTION)
        if not isinstance(meta, dict) or candidate.platform != MessagingPlatform.DISCORD:
            return False
        if (candidate.target_entity_id != "PERSON_BK" or not candidate.source_message_id
                or candidate.id != early_section_id(meta.get("turn_id"))
                or candidate.reply_to_message_id != candidate.source_message_id):
            return False
        from amora.storage.reply_job_sql import SQLITE_STATEMENTS
        sql = ("PG_REPLY_JOB_SECTION_ALLOWED" if self.database.backend.capabilities.name == "postgres-candidate"
               else SQLITE_STATEMENTS["SECTION_ALLOWED"])
        return self.database._conn.execute(sql, (meta.get("turn_id"), candidate.account_scope,
            candidate.conversation_id, candidate.source_message_id)).fetchone() is not None

    def _causal_group_delivery_allowed(self, candidate):
        members=candidate.metadata.get("causal_group_members")
        sources=candidate.metadata.get("causal_group_sources")
        if members is None and sources is None:
            return True
        if (not isinstance(members,list) or not 1<=len(members)<=3
                or not isinstance(sources,list) or len(sources)!=len(members)
                or any(not isinstance(item,dict) for item in sources)):
            return False
        anchor=candidate.metadata.get("cognitive_turn_id")
        if not isinstance(anchor,str) or anchor in members:
            return False
        try:
            expected={anchor:(candidate.source_message_id,int(candidate.metadata["transport_revision"]))}
            expected.update({item["turn_id"]:(item["source_message_id"],int(item["transport_revision"]))
                             for item in sources})
            if len(expected)!=len(members)+1 or set(expected)!={anchor,*members}:
                return False
        except (KeyError,TypeError,ValueError):
            return False
        from amora.storage.reply_job_sql import SQLITE_STATEMENTS
        sql=("PG_REPLY_JOB_GROUP_DELIVERY_ROWS" if self.database.backend.capabilities.name=="postgres-candidate"
             else SQLITE_STATEMENTS["GROUP_DELIVERY_ROWS"])
        rows=self.database._conn.execute(sql,(str(candidate.id),candidate.account_scope,
                                              candidate.conversation_id)).fetchall()
        return expected=={row["turn_id"]:(row["native_id"],int(row["transport_revision"])) for row in rows}

    def _selected_memories_deliverable(self, message, now):
        from amora.memory.project_catalog import project_recall_delivery_allowed
        from amora.memory.recall_delivery import explicit_recall_delivery_allowed
        if not explicit_recall_delivery_allowed(
                self.database._conn, message, now,
                postgres=self.database.backend.capabilities.name == "postgres-candidate"):
            return False
        if not project_recall_delivery_allowed(
                self.database._conn, message, now,
                postgres=self.database.backend.capabilities.name == "postgres-candidate"):
            return False
        ids = message.metadata.get("selected_memory_ids", [])
        if not isinstance(ids, list) or len(ids) > 32:
            return False
        sql = ("PG_MEMORY_GET" if self.database.backend.capabilities.name == "postgres-candidate"
               else "SELECT * FROM memory_records WHERE id=?")
        recipient = message.target_entity_id
        for id_ in ids:
            if not isinstance(id_, str) or not recipient:
                return False
            row = self.database._conn.execute(sql, (id_,)).fetchone()
            if (row is None or row["archived_at"] is not None or not row["remote_processing_allowed"]
                    or row["retrievability"] <= 0 or row["privacy_scope"] in {"AUTH", "SECRET"}
                    or (row["valid_from"] and datetime.fromisoformat(row["valid_from"]) > now)
                    or (row["valid_until"] and datetime.fromisoformat(row["valid_until"]) < now)):
                return False
            audience = json.loads(row["audience_json"] or "[]")
            owner = row["owner_entity_id"]
            if (row["privacy_scope"] != "PUBLIC" and recipient != owner and recipient not in audience
                    and (owner or audience or recipient != row["actor_id"])):
                return False
        return True

    def outbound_memory_send_allowed(self, outbound_id):
        now = self.clock.now()
        with trace_lock(self.database._lock), self.database._conn:
            row = self.database._conn.execute(
                "SELECT * FROM messaging_outbound_queue WHERE id=?", (str(outbound_id),),
            ).fetchone()
            if (row is None or row["status"] != "claimed" or not row["claim_expires_at"]
                    or datetime.fromisoformat(row["claim_expires_at"]) < now):
                return False
            candidate = self._outbound_from_row(row)
            reasons = candidate.metadata.get("cognitive_reason_codes", [])
            disclosure = ("memory_disclosure" in candidate.metadata
                          or isinstance(reasons, list) and "MEMORY_DISCLOSURE_AUTHORIZED" in reasons)
            if disclosure and not self.disclosure_is_current(candidate):
                self.cancel_outbound(outbound_id, reason="MEMORY_DISCLOSURE_STALE")
                return False
            if self._selected_memories_deliverable(candidate, now):
                return True
            self.cancel_outbound(outbound_id, reason="SELECTED_MEMORY_REVOKED")
            return False

    def realtime_final_item(self, outbound_id, account):
        """Reauthorize final delivery against the canonical claimed outbox."""
        with trace_lock(self.database._lock):
            row=self.database._conn.execute(
                "SELECT * FROM messaging_outbound_queue WHERE id=?",(str(outbound_id),)).fetchone()
            if (row is None or row["status"]!="claimed" or not row["claim_expires_at"]
                    or datetime.fromisoformat(row["claim_expires_at"])<self.clock.now()):
                return None
            candidate=self._outbound_from_row(row)
            if (candidate.platform!=MessagingPlatform.DISCORD or candidate.account_scope!=account
                    or candidate.target_entity_id!="PERSON_BK" or not candidate.metadata.get("realtime_v1")
                    or not candidate.metadata.get("durable_native_hash") or CHECKPOINT in candidate.metadata):
                return None
            from amora.storage.reply_job_sql import SQLITE_STATEMENTS
            sql=("PG_REPLY_JOB_DELIVERY_ALLOWED" if self.database.backend.capabilities.name=="postgres-candidate"
                 else SQLITE_STATEMENTS["DELIVERY_ALLOWED"])
            if self.database._conn.execute(sql,(str(candidate.id),candidate.account_scope,
                    candidate.conversation_id,candidate.source_message_id)).fetchone() is None:
                return None
            if not self._selected_memories_deliverable(candidate, self.clock.now()):
                return None
            return candidate if self._causal_group_delivery_allowed(candidate) else None

    @trace_stage("outbound_claim")
    def claim_outbound(
        self,
        *,
        platform: MessagingPlatform,
        account_scope: str,
        limit: int = 8,
        lease_seconds: int = 30,
        segmented_delivery: bool = False,
        realtime_delivery: bool = False,
    ) -> tuple[OutboundMessage, ...]:
        limit = max(1, min(32, int(limit)))
        now = self.clock.now()
        expires = now + timedelta(seconds=max(5, min(120, int(lease_seconds))))
        claimed: list[OutboundMessage] = []
        if self.database.backend.capabilities.remote:
            # Empty polls do not need a remote write transaction. This is
            # only a hint: the transaction below still re-reads candidates
            # and checks leases/disclosure before changing any row.
            with trace_lock(self.database._lock):
                ready = self.database._conn.execute(
                    """SELECT 1 FROM messaging_outbound_queue
                       WHERE platform=? AND account_scope=? AND status='queued'
                       UNION ALL
                       SELECT 1 FROM messaging_outbound_queue
                       WHERE platform=? AND account_scope=? AND status='claimed'
                         AND claim_expires_at < ?
                       LIMIT 1""",
                    (platform.value, account_scope,
                     platform.value, account_scope, now.isoformat()),
                ).fetchone()
            if ready is None:
                return ()
        with trace_lock(self.database._lock), self.database._conn:
            rows = self.database._conn.execute(
                """SELECT * FROM messaging_outbound_queue
                   WHERE platform=? AND account_scope=? AND (
                       status='queued' OR (status='claimed' AND claim_expires_at < ?)
                   ) ORDER BY created_at LIMIT ?""",
                (platform.value, account_scope, now.isoformat(), limit),
            ).fetchall()
            for row in rows:
                candidate = self._outbound_from_row(row)
                if candidate.metadata.get("realtime_v1") and not realtime_delivery:
                    continue
                if CHECKPOINT in candidate.metadata and not segmented_delivery:
                    continue
                if SECTION not in candidate.metadata and not self._selected_memories_deliverable(candidate, now):
                    self.cancel_outbound(candidate.id, reason="SELECTED_MEMORY_REVOKED")
                    continue
                if SECTION in candidate.metadata:
                    from .reply_jobs import ReplyJobRepository
                    meta = candidate.metadata[SECTION]
                    if row["status"] == "claimed":
                        # A crashed worker may have sent this section. Never try again.
                        self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET status='failed',error_code='DISCORD_DETAIL_DELIVERY_UNCERTAIN',"
                            "claim_expires_at=NULL WHERE id=? AND status='claimed'", (row["id"],))
                        continue
                    if (not self._selected_memories_deliverable(candidate, now)
                            or not self._detail_delivery_allowed(candidate)
                            or ReplyJobRepository(self.database, self.clock)._causal_snapshot(meta["session_id"])
                                != meta.get("causal_snapshot")):
                        meta["cancelled_before_claim"] = True
                        self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET status='cancelled',error_code='DISCORD_DETAIL_STALE',metadata_json=? "
                            "WHERE id=? AND status='queued' AND metadata_json=?",
                            (json.dumps(candidate.metadata, ensure_ascii=False, separators=(",", ":")),
                             row["id"], row["metadata_json"]))
                        continue
                if candidate.metadata.get("durable_native_hash"):
                    from amora.storage.reply_job_sql import SQLITE_STATEMENTS
                    sql = ("PG_REPLY_JOB_DELIVERY_ALLOWED"
                           if self.database.backend.capabilities.name == "postgres-candidate"
                           else SQLITE_STATEMENTS["DELIVERY_ALLOWED"])
                    allowed = (candidate.target_entity_id == "PERSON_BK"
                               and self.database._conn.execute(sql, (
                                   str(candidate.id), candidate.account_scope,
                                   candidate.conversation_id, candidate.source_message_id,
                               )).fetchone() is not None)
                    if not allowed or not self._causal_group_delivery_allowed(candidate):
                        self.cancel_outbound(candidate.id, reason="DURABLE_REPLY_STALE_OR_UNAUTHORIZED")
                        continue
                if candidate.metadata.get("agenda_id"):
                    from amora.agenda.service import agenda_claim_allowed
                    # A previously claimed send is ambiguous after a lost ACK:
                    # do not retry and risk sending an identical reminder twice.
                    if row["status"] == "claimed":
                        self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET status='failed',error_code='AGENDA_DELIVERY_UNCERTAIN',claim_expires_at=NULL WHERE id=? AND status='claimed'",
                            (row["id"],))
                        continue
                    if not agenda_claim_allowed(self.database._conn, candidate, now):
                        self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET status='cancelled',error_code='AGENDA_STALE_OR_UNAUTHORIZED',claim_expires_at=NULL WHERE id=? AND status='queued'",
                            (row["id"],))
                        continue
                if candidate.metadata.get("temporal_initiative"):
                    from .temporal_initiative import initiative_claim_allowed
                    if not initiative_claim_allowed(self.database._conn, candidate, now):
                        self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET status='cancelled',error_code='TEMPORAL_INITIATIVE_STALE',claim_expires_at=NULL WHERE id=? AND status IN ('queued','claimed')",
                            (row["id"],))
                        continue
                if candidate.metadata.get("memory_disclosure"):
                    from .disclosure import public_text_allowed, audience_text_allowed
                    if (not self.disclosure_is_current(candidate)
                            or not public_text_allowed(candidate.text)
                            or not audience_text_allowed(candidate.text, audience_id=candidate.metadata["memory_disclosure"].get("session_id"))):
                        self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET status='cancelled',error_code='MEMORY_DISCLOSURE_STALE',claim_expires_at=NULL WHERE id=? AND status IN ('queued','claimed')",
                            (row["id"],))
                        continue
                if row["status"] == "claimed" and candidate.metadata.get(VOICE_REQUEST) is True:
                    # Do not grant a second synthesis or upload after a potentially accepted POST.
                    self.ack_outbound(candidate.id, sent=False, error_code="DISCORD_VOICE_DELIVERY_UNCERTAIN")
                    continue
                cursor = self.database._conn.execute(
                    """UPDATE messaging_outbound_queue
                       SET status='claimed', claimed_at=?, claim_expires_at=?
                       WHERE id=? AND (status='queued' OR (status='claimed' AND claim_expires_at < ?))""",
                    (now.isoformat(), expires.isoformat(), row["id"], now.isoformat()),
                )
                if getattr(cursor, "rowcount", 1) == 0:
                    continue
                if (segmented_delivery and not candidate.metadata.get("realtime_v1")
                        and candidate.platform == MessagingPlatform.DISCORD
                        and candidate.metadata.get("durable_native_hash")
                        and not candidate.metadata.get(VOICE_REQUEST)
                        and not candidate.metadata.get("transport_expressions")
                        and not candidate.metadata.get("web_capture_requested")
                        and not candidate.metadata.get("web_capture_source")):
                    chunks = split_delivery_text(candidate.text)
                    if CHECKPOINT in candidate.metadata or (row["status"] == "queued" and len(chunks)>1):
                        checkpoint = DeliveryCheckpoint.model_validate(candidate.metadata.get(CHECKPOINT)
                            or {"count":len(chunks)})
                        if checkpoint.count != len(chunks) or len(checkpoint.receipts)>=checkpoint.count:
                            raise ValueError("DISCORD_DELIVERY_CHECKPOINT_INVALID")
                        candidate.metadata[CHECKPOINT] = checkpoint.model_dump(mode="json")
                        stored = json.dumps(candidate.metadata,ensure_ascii=False,separators=(",",":"))
                        if checkpoint.pending_lease is not None:
                            # A crash between dispatch and confirmation leaves
                            # an ambiguous external outcome. Discord nonces
                            # are not permanent receipts; never guess/replay.
                            self.database._conn.execute(
                                "UPDATE messaging_outbound_queue SET metadata_json=?,status=?,external_message_id=?,error_code=?,claim_expires_at=? "
                                "WHERE id=? AND status='claimed' AND claimed_at=? AND claim_expires_at>=? AND metadata_json=?",
                                (stored,"failed",checkpoint.receipts[0] if checkpoint.receipts else None,
                                 "DISCORD_SEGMENT_DELIVERY_UNCERTAIN",None,row["id"],now.isoformat(),
                                 now.isoformat(),row["metadata_json"]))
                            continue
                        cursor = self.database._conn.execute(
                            "UPDATE messaging_outbound_queue SET metadata_json=? WHERE id=? AND status='claimed' AND claimed_at=?",
                            (stored,row["id"],now.isoformat()))
                        if cursor.rowcount != 1:
                            raise RuntimeError("DISCORD_DELIVERY_CLAIM_LOST")
                        candidate.status = OutboundStatus.CLAIMED
                        candidate.metadata["discord_delivery_claim"] = {
                            "lease":now.isoformat(),"chunks":chunks,
                            "receipts":checkpoint.receipts}
                        claimed.append(candidate)
                        continue
                claimed_candidate = self._outbound_from_row(
                    dict(row) | {
                        "status": OutboundStatus.CLAIMED.value,
                        "claimed_at": now.isoformat(),
                        "claim_expires_at": expires.isoformat(),
                    }
                )
                # A screenshot POST is an external side effect. An expired
                # lease cannot prove that it was never sent. Signal recovery
                # instead of authorizing blind replay after worker restart.
                if (row["status"] == "claimed" and candidate.platform == MessagingPlatform.DISCORD
                        and (candidate.metadata.get("web_capture_requested")
                             or candidate.metadata.get("web_capture_source"))):
                    claimed_candidate.metadata["web_capture_reclaim"] = True
                if candidate.metadata.get(VOICE_REQUEST) is True:
                    claimed_candidate.metadata["discord_voice_lease"] = now.isoformat()
                claimed.append(claimed_candidate)
        return tuple(claimed)

    @trace_stage("outbound_ack")
    def ack_outbound(
        self,
        message_id: UUID | str,
        *,
        sent: bool,
        external_message_id: str | None = None,
        error_code: str | None = None,
    ) -> bool:
        status = OutboundStatus.SENT if sent else OutboundStatus.FAILED
        with trace_lock(self.database._lock):
            cursor = execute_atomic_statement(
                self.database.backend,
                self.database._conn,
                """UPDATE messaging_outbound_queue
                   SET status=?, external_message_id=?, error_code=?, claim_expires_at=NULL,
                       metadata_json=CASE WHEN ?='sent' THEN json_set(metadata_json,'$.delivery_confirmed_at',?) ELSE metadata_json END
                   WHERE id=? AND status IN ('queued','claimed')
                     AND json_extract(metadata_json,'$.discord_delivery_v1') IS NULL""",
                (status.value, external_message_id, error_code, status.value, self.clock.now().isoformat(), str(message_id)),
            )
        return getattr(cursor, "rowcount", 1) > 0

    def ack_detail_section(self, message_id, *, sent, external_message_id=None, error_code=None):
        status = OutboundStatus.SENT if sent else OutboundStatus.FAILED
        if sent and (not discord_message_id(external_message_id) or error_code):
            return False
        with trace_lock(self.database._lock), self.database._conn:
            row = self.database._conn.execute(
                "SELECT * FROM messaging_outbound_queue WHERE id=?", (str(message_id),)).fetchone()
            if (row is None or row["status"] != "claimed" or not row["claim_expires_at"]
                    or datetime.fromisoformat(row["claim_expires_at"]) < self.clock.now()):
                return False
            item = self._outbound_from_row(row)
            if not self._detail_delivery_allowed(item):
                return False
            if sent:
                item.metadata[SECTION]["message_id"] = external_message_id
                item.metadata["delivery_confirmed_at"] = self.clock.now().isoformat()
            cursor = self.database._conn.execute(
                "UPDATE messaging_outbound_queue SET metadata_json=?,status=?,external_message_id=?,error_code=?,claim_expires_at=? "
                "WHERE id=? AND status='claimed' AND claimed_at=? AND claim_expires_at>=? AND metadata_json=?",
                (json.dumps(item.metadata, ensure_ascii=False, separators=(",", ":")), status.value,
                 external_message_id, error_code, None, str(message_id), row["claimed_at"],
                 self.clock.now().isoformat(), row["metadata_json"]),
            )
            return cursor.rowcount == 1

    def ack_delivery_segment(self, message_id, segment, *, sent, external_message_id=None, error_code=None):
        """CAS on the active claim and durable prefix, not on worker memory."""
        now = self.clock.now()
        with trace_lock(self.database._lock), self.database._conn:
            row = self.database._conn.execute(
                "SELECT * FROM messaging_outbound_queue WHERE id=?",(str(message_id),)).fetchone()
            if row is None or row["status"]!="claimed" or row["claimed_at"]!=segment.lease:
                return False
            if not row["claim_expires_at"] or datetime.fromisoformat(row["claim_expires_at"]) < now:
                return False
            candidate = self._outbound_from_row(row)
            if (candidate.platform != MessagingPlatform.DISCORD or candidate.target_entity_id!="PERSON_BK"
                    or not candidate.metadata.get("durable_native_hash") or CHECKPOINT not in candidate.metadata):
                return False
            from amora.storage.reply_job_sql import SQLITE_STATEMENTS
            sql = ("PG_REPLY_JOB_DELIVERY_ALLOWED" if self.database.backend.capabilities.name=="postgres-candidate"
                   else SQLITE_STATEMENTS["DELIVERY_ALLOWED"])
            if self.database._conn.execute(sql,(str(candidate.id),candidate.account_scope,
                    candidate.conversation_id,candidate.source_message_id)).fetchone() is None:
                return False
            if not self._causal_group_delivery_allowed(candidate):
                return False
            cp = DeliveryCheckpoint.model_validate(candidate.metadata[CHECKPOINT])
            if cp.count!=len(split_delivery_text(candidate.text)) or segment.index>=cp.count:
                return False
            if segment.phase=="confirm" and segment.index<len(cp.receipts):
                return bool(sent and cp.receipts[segment.index]==external_message_id)
            if segment.index!=len(cp.receipts):
                return False
            state = "claimed"
            if segment.phase=="prepare":
                if sent or external_message_id or error_code:
                    return False
                if cp.pending_lease not in {None,segment.lease}:
                    return False
                cp.pending_lease=segment.lease
            elif cp.pending_lease!=segment.lease:
                return False
            elif sent:
                if (not external_message_id or not external_message_id.isascii()
                        or not external_message_id.isdecimal() or not 17<=len(external_message_id)<=20
                        or external_message_id in cp.receipts or error_code):
                    return False
                cp.receipts.append(external_message_id)
                cp.pending_lease=None
                if len(cp.receipts)==cp.count:
                    state="sent"
                    candidate.metadata["delivery_confirmed_at"]=now.isoformat()
            else:
                if external_message_id or not error_code:
                    return False
                state="failed"
                cp.pending_lease=None
            candidate.metadata[CHECKPOINT]=cp.model_dump(mode="json")
            expires=(now+timedelta(seconds=120)).isoformat() if state=="claimed" else None
            cursor=self.database._conn.execute(
                "UPDATE messaging_outbound_queue SET metadata_json=?,status=?,external_message_id=?,error_code=?,claim_expires_at=? "
                "WHERE id=? AND status='claimed' AND claimed_at=? AND claim_expires_at>=? AND metadata_json=?",
                (json.dumps(candidate.metadata,ensure_ascii=False,separators=(",",":")),state,
                 cp.receipts[0] if cp.receipts else None,error_code if state=="failed" else None,
                 expires,str(message_id),segment.lease,now.isoformat(),row["metadata_json"]))
            return cursor.rowcount>0

    def cancel_outbound(self, message_id: UUID | str, *, reason: str) -> bool:
        with trace_lock(self.database._lock):
            cursor = execute_atomic_statement(
                self.database.backend,
                self.database._conn,
                """UPDATE messaging_outbound_queue
                   SET status='cancelled', error_code=?, claim_expires_at=NULL
                   WHERE id=? AND status IN ('queued','claimed')""",
                (reason[:120], str(message_id)),
            )
        return getattr(cursor, "rowcount", 1) > 0

    def cancel_outbound_by_source(
        self,
        *,
        platform: MessagingPlatform,
        account_scope: str,
        conversation_id: str,
        source_message_id: str,
        reason: str,
        through_revision: int = 1_000_000,
    ) -> int:
        """Cancel queued/claimed replies anchored to a stale native revision."""
        with trace_lock(self.database._lock):
            cursor = execute_atomic_statement(
                self.database.backend,
                self.database._conn,
                """UPDATE messaging_outbound_queue
                   SET status='cancelled', error_code=?, claim_expires_at=NULL
                   WHERE platform=? AND account_scope=? AND conversation_id=?
                     AND source_message_id=? AND status IN ('queued','claimed')
                     AND COALESCE(json_extract(metadata_json,'$.transport_revision'),1)<=?""",
                (
                    reason[:120],
                    platform.value,
                    account_scope,
                    conversation_id,
                    source_message_id, through_revision,
                ),
            )
        return max(0, int(getattr(cursor, "rowcount", 0) or 0))

    def pending_outbound_count(self) -> int:
        with trace_lock(self.database._lock):
            row = self.database._conn.execute(
                "SELECT COUNT(*) FROM messaging_outbound_queue WHERE status IN ('queued','claimed')"
            ).fetchone()
        return int(row[0]) if row else 0

    def get_presence(
        self,
        platform: MessagingPlatform,
        account_scope: str = "primary",
    ) -> PresenceSnapshot | None:
        with trace_lock(self.database._lock):
            row = self.database._conn.execute(
                "SELECT * FROM platform_presence WHERE platform=? AND account_scope=?",
                (platform.value, account_scope),
            ).fetchone()
        return self._presence_from_row(row) if row else None

    def put_presence(self, snapshot: PresenceSnapshot) -> PresenceSnapshot:
        with trace_lock(self.database._lock):
            execute_atomic_statement(
                self.database.backend,
                self.database._conn,
                """INSERT INTO platform_presence(
                       platform, account_scope, state, desired_connected, check_requested,
                       generation, updated_at, last_connected_at, last_disconnected_at,
                       last_error_code
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(platform, account_scope) DO UPDATE SET
                       state=excluded.state,
                       desired_connected=excluded.desired_connected,
                       check_requested=excluded.check_requested,
                       generation=excluded.generation,
                       updated_at=excluded.updated_at,
                       last_connected_at=excluded.last_connected_at,
                       last_disconnected_at=excluded.last_disconnected_at,
                       last_error_code=excluded.last_error_code""",
                (
                    snapshot.platform.value,
                    snapshot.account_scope,
                    snapshot.state.value,
                    int(snapshot.desired_connected),
                    int(snapshot.check_requested),
                    snapshot.generation,
                    snapshot.updated_at.isoformat(),
                    snapshot.last_connected_at.isoformat() if snapshot.last_connected_at else None,
                    snapshot.last_disconnected_at.isoformat() if snapshot.last_disconnected_at else None,
                    snapshot.last_error_code,
                ),
            )
        return snapshot

    def list_presence(self) -> tuple[PresenceSnapshot, ...]:
        with trace_lock(self.database._lock):
            rows = self.database._conn.execute(
                "SELECT * FROM platform_presence ORDER BY platform, account_scope"
            ).fetchall()
        return tuple(self._presence_from_row(row) for row in rows)

    @staticmethod
    def _audit_from_row(row) -> MessagingAuditRecord:
        return MessagingAuditRecord(
            id=UUID(str(row["id"])),
            platform=MessagingPlatform(row["platform"]),
            account_scope=row["account_scope"],
            conversation_id=row["conversation_id"],
            message_id=row["message_id"],
            direction=AuditDirection(row["direction"]),
            channel_type=ChannelType(row["channel_type"]),
            sender_external_id=row["sender_external_id"],
            speaker_entity_id=row["speaker_entity_id"],
            text=row["text"],
            reply_to_message_id=row["reply_to_message_id"],
            reply_to_author_entity_id=row["reply_to_author_entity_id"],
            mentions=list(json.loads(row["mentions_json"] or "[]")),
            routing_action=RoutingAction(row["routing_action"]) if row["routing_action"] else None,
            reason_codes=list(json.loads(row["reason_codes_json"] or "[]")),
            responded=bool(row["responded"]),
            timestamp=datetime.fromisoformat(row["timestamp"]),
            metadata=dict(json.loads(row["metadata_json"] or "{}")),
        )

    @staticmethod
    def _outbound_from_row(row) -> OutboundMessage:
        return OutboundMessage(
            id=UUID(str(row["id"])),
            platform=MessagingPlatform(row["platform"]),
            account_scope=row["account_scope"],
            conversation_id=row["conversation_id"],
            target_entity_id=row["target_entity_id"],
            text=row["text"],
            reply_to_message_id=row["reply_to_message_id"],
            mention_actor_ids=list(json.loads(row["mention_actor_ids_json"] or "[]")),
            source_message_id=row["source_message_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
            status=OutboundStatus(row["status"]),
            metadata=dict(json.loads(row["metadata_json"] or "{}")),
        )

    @staticmethod
    def _presence_from_row(row) -> PresenceSnapshot:
        return PresenceSnapshot(
            platform=MessagingPlatform(row["platform"]),
            account_scope=row["account_scope"],
            state=PresenceState(row["state"]),
            desired_connected=bool(row["desired_connected"]),
            check_requested=bool(row["check_requested"]),
            generation=int(row["generation"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            last_connected_at=(
                datetime.fromisoformat(row["last_connected_at"])
                if row["last_connected_at"] else None
            ),
            last_disconnected_at=(
                datetime.fromisoformat(row["last_disconnected_at"])
                if row["last_disconnected_at"] else None
            ),
            last_error_code=row["last_error_code"],
        )