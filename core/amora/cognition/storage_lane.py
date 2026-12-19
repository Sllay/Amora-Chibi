"""Dedicated cognition connection and bounded memory recall execution."""
from __future__ import annotations

import asyncio
from amora.storage.owned_lane import OwnedStorageLane


class CognitiveStorageLane(OwnedStorageLane):
    allowed = frozenset({"list_messages", "get_message_by_dedupe", "put_message",
                         "put_journal", "journal_for_turn", "list_segments", "source_invalidated",
                         "persist_text_batch", "put_text_final_journals"})
    trace_name = "cognitive_db_lane"

    def __init__(self, store):
        super().__init__(thread_name="amora-cognitive-db")
        self.store = store
        self.compile_lock = asyncio.Lock()

    def _make_worker(self):
        return type(self.store)(self.store.database_path, self.store.clock,
                                backend=self.store.backend)

    async def recall(self, service, query):
        # Execute the original recall in one lane operation. The memory store
        # retains its own connection locks and transaction boundaries.
        return await self._submit(service.recall, query)

    async def selected_memories_allowed(self, compiler, ids, recipient_id):
        return await self._submit(compiler.selected_memories_allowed, ids, recipient_id)
