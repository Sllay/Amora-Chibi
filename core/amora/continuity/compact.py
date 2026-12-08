"""Discardable, versioned scene summaries; never a canonical evidence source."""
from collections import Counter
from hashlib import sha256
import json

from .models import Recall
from .store import Missing

FORMAT = 1


def digest(row):
    return sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Compactor:
    def __init__(self, store, selector):
        self.store = store
        self.selector = selector

    @staticmethod
    def _scope(campaign, character, id_):
        return campaign, character, id_

    def create(self, campaign, character, id_, query):
        selection = self.selector.select(campaign, character, Recall(query=query), remote=False)
        payload = {
            "id": id_, "format": FORMAT, "state": selection.state,
            "scenes": sorted({row["scene"] for row in selection.records}),
            "kind_counts": dict(Counter(row["kind"] for row in selection.records)),
            "references": [{"id": row["id"], "origin_hash": digest(row)} for row in selection.records],
        }
        with self.store.connect(write=True) as conn:
            if not self._valid(conn, campaign, character, payload):
                raise Missing("COMPACT_SOURCE_CHANGED")
            conn.execute("INSERT INTO continuity_compact VALUES (?,?,?,?,?) "
                         "ON CONFLICT(campaign_id,character_id,id) DO UPDATE SET "
                         "schema=excluded.schema,payload=excluded.payload",
                         (*self._scope(campaign, character, id_), FORMAT, json.dumps(payload, ensure_ascii=False)))
        return payload

    def _valid(self, conn, campaign, character, payload):
        self.store.viewer_guard(conn, campaign, character)
        for source in payload["references"]:
            row = self.store._event(conn, campaign, source["id"])
            if (row is None or not self.store._authorized(conn, campaign, row, character)
                    or digest(row) != source["origin_hash"]):
                return False
        return True

    def read(self, campaign, character, id_):
        where = " WHERE campaign_id=? AND character_id=? AND id=?"
        keys = self._scope(campaign, character, id_)
        with self.store.connect(write=True) as conn:
            row = conn.execute("SELECT schema,payload FROM continuity_compact" + where, keys).fetchone()
            if row is None:
                raise Missing("COMPACT_NOT_FOUND")
            payload = json.loads(row["payload"])
            if row["schema"] == FORMAT and self._valid(conn, campaign, character, payload):
                return payload
            conn.execute("DELETE FROM continuity_compact" + where, keys)
        raise Missing("COMPACT_SOURCE_CHANGED")

    def discard(self, campaign, character, id_):
        with self.store.connect(write=True) as conn:
            self.store.viewer_guard(conn, campaign, character)
            return conn.execute("DELETE FROM continuity_compact WHERE campaign_id=? AND character_id=? AND id=?",
                                self._scope(campaign, character, id_)).rowcount == 1
