"""Bounded operator-controlled scene steps with source-bound NPC decisions."""
import json
from uuid import UUID, uuid5

from .privacy import safe_metadata, safe_text
from .selection import words
from .store import Conflict, Missing


class Play:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _state(db, campaign):
        row = db.execute("SELECT * FROM continuity_play WHERE campaign_id=?", (campaign,)).fetchone()
        if row is None:
            return {"campaign_id": campaign, "revision": 0, "scene": "", "role": "observer",
                    "controlled": None, "paused": True}
        return {**dict(row), "scene": row["scene"] if safe_metadata(row["scene"]) else "",
                "paused": bool(row["paused"])}

    def state(self, campaign):
        with self.store.connect() as db:
            self.store._roster(db, campaign)
            return self._state(db, campaign)

    def control(self, campaign, command):
        if not safe_metadata(command.scene):
            raise Conflict("CONTINUITY_DISCLOSURE_DENIED")
        with self.store.connect(write=True) as db:
            roster = self.store._roster(db, campaign)
            controlled = str(command.controlled) if command.controlled else None
            if controlled and controlled not in roster:
                raise Conflict("CHARACTER_OUTSIDE_CAMPAIGN")
            old = self._state(db, campaign)
            if old["revision"] != command.expected_revision:
                raise Conflict("STALE_CAMPAIGN_REVISION")
            new = {"campaign_id": campaign, "revision": old["revision"] + 1, "scene": command.scene,
                   "role": command.role, "controlled": controlled, "paused": command.paused}
            db.execute("INSERT INTO continuity_play VALUES (?,?,?,?,?,?) ON CONFLICT(campaign_id) DO UPDATE SET "
                       "revision=excluded.revision,scene=excluded.scene,role=excluded.role,"
                       "controlled=excluded.controlled,paused=excluded.paused", (campaign, new["revision"], command.scene, command.role, controlled, int(command.paused)))
        return new

    def add_rule(self, campaign, rule):
        if not all(safe_metadata(item) for item in [rule.decision, *rule.clues]):
            raise Conflict("CONTINUITY_DISCLOSURE_DENIED")
        with self.store.connect(write=True) as db:
            roster = self.store._roster(db, campaign)
            if not {str(rule.character), str(rule.target)} <= roster.keys():
                raise Conflict("CHARACTER_OUTSIDE_CAMPAIGN")
            current = db.execute("SELECT spec FROM continuity_rule WHERE campaign_id=? AND id=?",
                                 (campaign, str(rule.id))).fetchone()
            if current:
                if json.loads(current[0]) != rule.model_dump(mode="json"):
                    raise Conflict("RULE_ID_CONFLICT")
                return {"id": rule.id, "created": False}
            total = db.execute("SELECT count(*) FROM continuity_rule WHERE campaign_id=?", (campaign,)).fetchone()[0]
            if total >= 32:
                raise Conflict("CAMPAIGN_RULE_LIMIT")
            db.execute("INSERT INTO continuity_rule VALUES (?,?,?)",
                       (campaign, str(rule.id), rule.model_dump_json()))
        return {"id": rule.id, "created": True}

    def _active(self, db, campaign, outcome):
        character = outcome["character"]
        if not safe_text(outcome["decision"], campaign, viewer=character) or not safe_metadata(outcome["scene"]):
            return False
        for id_ in outcome["evidence_ids"]:
            row = self.store._event(db, campaign, id_)
            if row is None or not self.store._authorized(db, campaign, row, character):
                return False
        return True

    def decisions(self, campaign, character):
        with self.store.connect() as db:
            if character not in self.store._roster(db, campaign):
                raise Missing("CHARACTER_NOT_FOUND")
            self.store.viewer_guard(db, campaign, character)
            rows = db.execute("SELECT outcome FROM continuity_decision WHERE campaign_id=? "
                              "ORDER BY ordinal DESC LIMIT 128", (campaign,))
            active = []
            targets = set()
            for row in rows:
                item = json.loads(row[0])
                if item["character"] != character or item["target"] in targets:
                    continue
                targets.add(item["target"])
                if self._active(db, campaign, item):
                    active.append(item)
            return active

    def play_turn(self, campaign, utterance):
        # The human acts only as the character currently under their control.
        with self.store.connect(write=True) as db:
            state = self._state(db, campaign)
            if state["role"] != "character" or state["controlled"] != str(utterance.subject):
                raise Conflict("CHARACTER_NOT_CONTROLLED")
            if utterance.scene != state["scene"]:
                raise Conflict("SCENE_MISMATCH")
            return self.store.add_in_transaction(db, campaign, utterance)

    def scene_view(self, campaign):
        with self.store.connect() as db:
            roster = self.store._roster(db, campaign)
            state = self._state(db, campaign)
            if state["role"] != "narrator":
                raise Conflict("CAMPAIGN_NARRATOR_REQUIRED")
            rows = db.execute("SELECT id FROM continuity_event WHERE campaign_id=? AND scene=? "
                              "ORDER BY stored_at DESC, id DESC LIMIT 24", (campaign, state["scene"]))
            return {"state": state, "roster": {id_: name for id_, name in roster.items() if safe_metadata(name)}, "world": [
                row for item in rows if (row := self.store._event(db, campaign, item["id"]))
                and self.store._authorized(db, campaign, row, None)
            ]}

    def _sources(self, db, campaign, rule):
        character = rule["character"]
        records = []
        for id_ in self.store.evidence_ids(db, campaign, character, subject=rule["target"]):
            row = self.store._event(db, campaign, id_)
            if (row["subject"] == rule["target"] and row["kind"] in {"observation", "report", "correction"}
                    and self.store._authorized(db, campaign, row, character)):
                records.append((row, words(row["text"])))
        # Pair each clause with one independently witnessed scene. Search is
        # bounded by the 256-event window and the rule's four clauses.
        options = []
        for clue in rule["clues"]:
            terms = words(clue)
            matches = [row for row, tokens in records if terms and terms <= tokens][:6]
            if not matches:
                return []
            options.append(matches)

        def assign(index, seen):
            if index == len(options):
                return []
            for row in options[index]:
                if row["scene"] in seen:
                    continue
                rest = assign(index + 1, {*seen, row["scene"]})
                if rest is not None:
                    return [row["id"], *rest]
            return None

        return assign(0, set()) or []

    def advance(self, campaign, step):
        with self.store.connect(write=True) as db:
            self.store._roster(db, campaign)
            state = self._state(db, campaign)
            old = db.execute("SELECT result FROM continuity_step WHERE campaign_id=? AND id=?",
                             (campaign, str(step.id))).fetchone()
            input_ = step.model_dump(mode="json")
            if old:
                replay = json.loads(old[0])
                if replay["request"] != input_:
                    raise Conflict("STEP_ID_CONFLICT")
                result = replay["result"]
                if not safe_metadata(result["state"]["scene"]):
                    result["state"]["scene"] = ""
                return {**result, "decisions": [
                    row for row in result["decisions"]
                    if self._active(db, campaign, row) and not state["controlled"]
                ]}
            if state["revision"] != step.expected_revision or state["paused"]:
                raise Conflict("CAMPAIGN_PAUSED_OR_STALE")
            if state["role"] == "observer":
                raise Conflict("CAMPAIGN_OBSERVE_ONLY")
            protected = {row[0] for row in db.execute(
                "SELECT id FROM continuity_character WHERE campaign_id=? AND human_only=1", (campaign,))}
            protected.add(state["controlled"])
            rules = [json.loads(row[0]) for row in db.execute(
                "SELECT spec FROM continuity_rule WHERE campaign_id=? ORDER BY id LIMIT 32", (campaign,))]
            outcomes = []
            ordinal = db.execute("SELECT COALESCE(max(ordinal),0) FROM continuity_decision WHERE campaign_id=?",
                                 (campaign,)).fetchone()[0]
            for rule in rules:
                if rule["character"] in protected:
                    continue
                sources = self._sources(db, campaign, rule)
                if not sources:
                    continue
                previous = db.execute("SELECT outcome FROM continuity_decision WHERE campaign_id=? "
                                      "AND rule_id=? ORDER BY ordinal DESC LIMIT 1", (campaign, rule["id"])).fetchone()
                if previous and json.loads(previous[0])["evidence_ids"] == sources:
                    continue
                id_ = str(uuid5(UUID(rule["id"]), str(step.id)))
                outcome = {"id": id_, "scene": state["scene"], "kind": "inference",
                           "character": rule["character"], "target": rule["target"],
                           "decision": rule["decision"], "emotion": rule["emotion"],
                           "relationship": rule["relationship"], "evidence_ids": sources,
                           "recorded_at": self.store.core.clock.now().isoformat()}
                ordinal += 1
                db.execute("INSERT INTO continuity_decision VALUES (?,?,?,?,?,?)",
                           (campaign, id_, rule["id"], str(step.id), json.dumps(outcome, ensure_ascii=False), ordinal))
                outcomes.append(outcome)
                if len(outcomes) >= step.count:
                    break
            state["revision"] += 1
            db.execute("UPDATE continuity_play SET revision=? WHERE campaign_id=?", (state["revision"], campaign))
            result = {"state": state, "decisions": outcomes if not state["controlled"] else [],
                      "advanced_count": len(outcomes)}
            db.execute("INSERT INTO continuity_step VALUES (?,?,?)", (
                campaign, str(step.id), json.dumps({"request": input_, "result": result}, ensure_ascii=False),
            ))
        return result
