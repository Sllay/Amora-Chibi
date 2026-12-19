from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
import logging
from uuid import uuid4

from fastapi import Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, ValidationError

from amora.world.models import RelationshipState
from amora.identity.models import Entity, EntityRegistry, EntityType, Relationship, normalize_alias
from amora.identity.profiles import (
    IdentityBindingsFile,
    PeopleProfileCatalog,
    PersonProfileSeed,
    PlatformIdentityBinding,
    SeedRelationship,
)


_LOG = logging.getLogger(__name__)

FAMILY_RELATION_TYPES = frozenset(
    {
        "father_of",
        "mother_of",
        "child_of",
        "sibling_of",
        "cousin_of",
        "uncle_of",
        "aunt_of",
        "nephew_of",
        "niece_of",
        "grandfather_of",
        "grandmother_of",
        "grandchild_of",
    }
)
SYMMETRIC_RELATION_TYPES = frozenset({"sibling_of", "cousin_of"})


class ProfileMutation(BaseModel):
    profile: PersonProfileSeed
    confirm_family_authority_change: bool = False


SINGULAR_PARENTS = frozenset({"mother_of", "father_of"})


class RelationshipKey(BaseModel):
    source_id: str = Field(min_length=1, max_length=96)
    relation_type: str = Field(min_length=1, max_length=80)
    target_id: str = Field(min_length=1, max_length=96)


class RelationshipMutation(RelationshipKey):
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    mirror: bool = True
    confirm_revision: bool = False
    observed_revision: str | None = Field(default=None, max_length=96)
    replaces: RelationshipKey | None = None


class PublicImportRequest(BaseModel):
    catalog: PeopleProfileCatalog
    replace_family_relationships: bool = True
    confirm: bool = False


class PrivateImportRequest(BaseModel):
    payload: IdentityBindingsFile
    replace: bool = False
    confirm: bool = False


def _require_operator(request: Request) -> None:
    if getattr(request.state, "security_role", None) not in {"operator", "admin"}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="operator capability required")


def _refresh_family_authority(core) -> None:
    learner = getattr(getattr(core.cognition, "compiler", None), "relationship_learning", None)
    if learner is not None:
        learner.family_authority_ids = core.profiles.family_authorities()


def _entity_payload(core, entity_id: str) -> dict[str, object]:
    entity = core.identities.get(entity_id)
    return {
        "id": entity_id,
        "name": entity.canonical_name if entity else entity_id,
        "entity_type": entity.entity_type.value if entity else "unknown",
    }


def _binding_ref(binding: PlatformIdentityBinding) -> str:
    material = json.dumps(
        [
            binding.platform.value,
            binding.identifier_type,
            binding.external_actor_id,
            binding.account_scope,
            binding.entity_id,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _masked_identifier(value: str) -> str:
    if len(value) <= 4:
        return "•" * len(value)
    return "••••" + value[-4:]


def _binding_summary(binding: PlatformIdentityBinding) -> dict[str, object]:
    return {
        "ref": _binding_ref(binding),
        "platform": binding.platform.value,
        "identifier_type": binding.identifier_type,
        "masked_external_actor_id": _masked_identifier(binding.external_actor_id),
        "entity_id": binding.entity_id,
        "account_scope": binding.account_scope,
        "trust": binding.trust.value,
        "confidence": binding.confidence,
        "enabled": binding.enabled,
    }


def _operator_binding_summaries(core, entity_id: str) -> list[dict[str, object]]:
    """Project valid and legacy-invalid rows without promoting invalid IDs.

    Raw external identifiers never leave this operator-only projection. Invalid
    records remain visible for repair, but cannot pass authoritative validation.
    """
    summaries: list[dict[str, object]] = []
    for raw in core.database.platform_binding_admin_rows_for(entity_id):
        fields = {
            "platform": raw["platform"],
            "identifier_type": raw["identifier_type"],
            "external_actor_id": raw["external_actor_id"],
            "account_scope": raw["account_scope"],
            "entity_id": raw["entity_id"],
            "trust": raw["trust"],
            "confidence": raw["confidence"],
            "enabled": bool(raw["enabled"]),
        }
        try:
            binding = PlatformIdentityBinding.model_validate(fields)
        except ValidationError as exc:
            # Keep the original DB row untouched; invalid Discord names are NOT
            # trusted as identities and are not auto-converted to numeric IDs.
            invalid_fields = sorted({
                str(error["loc"][0]) if error["loc"] else "model"
                for error in exc.errors()
            })
            material = json.dumps(
                [str(raw[key]) for key in ("platform", "identifier_type",
                  "external_actor_id", "account_scope", "entity_id")],
                ensure_ascii=False, separators=(",", ":"),
            )
            summaries.append({
                "ref": hashlib.sha256(material.encode("utf-8")).hexdigest(),
                "platform": str(raw["platform"]),
                "identifier_type": str(raw["identifier_type"]),
                "masked_external_actor_id": _masked_identifier(str(raw["external_actor_id"])),
                "entity_id": entity_id,
                "account_scope": str(raw["account_scope"]),
                "trust": str(raw["trust"]),
                "confidence": raw["confidence"],
                "enabled": bool(raw["enabled"]),
                "invalid": True,
                "validation_fields": invalid_fields,
            })
            _LOG.warning(
                "operator_binding_validation_failed entity_id=%s identifier_type=%s validation_fields=%s",
                entity_id, raw["identifier_type"], ",".join(invalid_fields),
            )
        else:
            summaries.append({**_binding_summary(binding), "invalid": False})
    return summaries


def _find_binding(core, entity_id: str, ref: str) -> PlatformIdentityBinding | None:
    for binding in core.profiles.bindings_for(entity_id):
        if _binding_ref(binding) == ref:
            return binding
    return None


def _validate_family_relation(core, source_id: str, relation_type: str, target_id: str) -> None:
    if relation_type not in FAMILY_RELATION_TYPES:
        raise HTTPException(status_code=422, detail="unsupported family relation type")
    if source_id == target_id:
        raise HTTPException(status_code=422, detail="relationship endpoints must differ")
    source = core.identities.get(source_id)
    target = core.identities.get(target_id)
    if source is None or target is None:
        raise HTTPException(status_code=422, detail="relationship endpoints must be canonical entities")
    allowed = {EntityType.PERSON, EntityType.AI_PERSONA, EntityType.EXTERNAL_AI}
    if source.entity_type not in allowed or target.entity_type not in allowed:
        raise HTTPException(status_code=422, detail="family relationships require person/persona endpoints")


def _retire_relation(core, source_id: str, relation_type: str, target_id: str) -> bool:
    now = core.clock.now()
    current = core.world_store.current_relationship(source_id, relation_type, target_id, at=now)
    changed = False
    if current is not None:
        changed = core.world_store.expire_relationship(current.id, now) or changed
    changed = core.identities.remove_relationship(source_id, relation_type, target_id) or changed
    # The registry table is a projection. Remove the retired edge explicitly so
    # bootstrap cannot see and resurrect it before temporal restoration.
    with core.database._lock, core.database._conn:
        cursor = core.database._conn.execute(
            "DELETE FROM relationships WHERE source = ? AND relation_type = ? AND target = ?",
            (source_id, relation_type, target_id),
        )
        changed = cursor.rowcount > 0 or changed
    return changed


def _active_family_relationships(core) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    now = core.clock.now()
    for relation in core.identities.relationships:
        if relation.relation_type not in FAMILY_RELATION_TYPES:
            continue
        revision = core.world_store.current_relationship(
            relation.source,
            relation.relation_type,
            relation.target,
            at=now,
        )
        rows.append(
            {
                "source_id": relation.source,
                "source_name": _entity_payload(core, relation.source)["name"],
                "relation_type": relation.relation_type,
                "target_id": relation.target,
                "target_name": _entity_payload(core, relation.target)["name"],
                "confidence": relation.confidence,
                "source_of_truth": revision.source_of_truth if revision else "registry",
                "valid_from": revision.valid_from.isoformat() if revision else None,
                "revision": str(revision.id) if revision else None,
            }
        )
    rows.sort(
        key=lambda item: (
            str(item["source_name"]),
            str(item["relation_type"]),
            str(item["target_name"]),
        )
    )
    return rows


def _relationship_key(value: RelationshipKey) -> tuple[str, str, str]:
    return value.source_id, value.relation_type, value.target_id


def _write_singular_parent(core, request: RelationshipMutation) -> dict[str, object]:
    """Compare and swap the active parent plus its registry projection."""
    db = core.database
    key = _relationship_key(request)
    conn = db._conn
    conflict = HTTPException(status_code=409, detail="active relationship changed; reload People")
    with db._lock:
        with conn:
            # SQLite/libSQL transactions serialize writers. In PostgreSQL
            # serialize even if the slot has no active revision yet.
            if db.backend.capabilities.name == "postgres-candidate":
                conn.execute("SELECT id FROM entities WHERE id = ? FOR UPDATE", (request.target_id,)).fetchone()
            now = core.clock.now()
            instant = now.isoformat()
            rows = conn.execute(
                """SELECT * FROM relationship_revisions WHERE relation_type = ? AND target_id = ?
                   AND valid_from <= ? AND (valid_until IS NULL OR valid_until > ?)""",
                (request.relation_type, request.target_id, instant, instant),
            ).fetchall()
            if len(rows) > 1:
                raise conflict
            old = rows[0] if rows else None
            old_key = (old["source_id"], old["relation_type"], old["target_id"]) if old else None
            old_revision = str(old["id"]) if old else None
            if "observed_revision" in request.model_fields_set and request.observed_revision != old_revision:
                raise conflict
            replacement = _relationship_key(request.replaces) if request.replaces else None
            is_swap = old is not None and old_key != key
            if is_swap:
                if replacement != old_key or not request.confirm_revision or request.observed_revision != old_revision:
                    raise conflict
            elif replacement is not None:
                raise conflict
            if old is not None and old_key == key:
                if float(old["confidence"]) == request.confidence:
                    relation = core.world_store._hydrate_relationship(old)
                    return {"relationship": relation.model_dump(mode="json"), "mirrored": None}
                if not request.confirm_revision:
                    raise HTTPException(status_code=409, detail="relationship revision requires explicit confirmation")
            if old is not None:
                conn.execute(
                    """UPDATE relationship_revisions SET valid_until = ?
                       WHERE id = ? AND (valid_until IS NULL OR valid_until > ?)""",
                    (instant, old_revision, instant),
                )
                if is_swap:
                    conn.execute("DELETE FROM relationships WHERE source = ? AND relation_type = ? AND target = ?", old_key)
            relation = RelationshipState(
                source_id=key[0], relation_type=key[1], target_id=key[2],
                confidence=request.confidence, source_of_truth="operator:web", valid_from=now, created_at=now,
                supersedes_id=old_revision, metadata={"operator_edit": True},
            )
            conn.execute(
                """INSERT INTO relationship_revisions(
                    id, source_id, relation_type, target_id, confidence, source_of_truth,
                    valid_from, valid_until, created_at, supersedes_id, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(relation.id), *key, request.confidence, relation.source_of_truth, instant, None,
                 instant, old_revision, json.dumps(relation.metadata)),
            )
            conn.execute(
                """INSERT INTO relationships(source, relation_type, target, confidence) VALUES (?, ?, ?, ?)
                   ON CONFLICT(source, relation_type, target) DO UPDATE SET confidence=excluded.confidence""",
                (*key, request.confidence),
            )
        core.identities.project_singular_parent(
            Relationship(source=key[0], relation_type=key[1], target=key[2], confidence=request.confidence)
        )
    return {"relationship": relation.model_dump(mode="json"), "mirrored": None}


def _authorized_parent_history(core) -> list[dict[str, object]]:
    # Called only by the protected operator route on explicit request. Not
    # part of cognition, the ordinary list, or any public people export.
    with core.database._lock:
        rows = core.database._conn.execute(
            """SELECT source_id, relation_type, target_id, valid_from, valid_until, id
               FROM relationship_revisions WHERE valid_until <= ?
               AND relation_type IN ('mother_of', 'father_of')
               ORDER BY valid_until DESC, id LIMIT 100""",
            (core.clock.now().isoformat(),),
        ).fetchall()
    return [
        {"source_id": row["source_id"], "target_id": row["target_id"], "relation_type": row["relation_type"],
         "source_name": _entity_payload(core, row["source_id"])["name"],
         "target_name": _entity_payload(core, row["target_id"])["name"],
         "valid_from": row["valid_from"], "valid_until": row["valid_until"],
         "revision": str(row["id"]), "history_authorized": True}
        for row in rows
    ]


def _catalog_diff(core, catalog: PeopleProfileCatalog, *, replace: bool) -> dict[str, object]:
    current_profiles = {item.entity_id: item for item in core.profiles.profiles()}
    incoming_profiles = {item.entity_id: item for item in catalog.profiles}
    added = sorted(set(incoming_profiles) - set(current_profiles))
    changed = sorted(
        entity_id
        for entity_id in set(incoming_profiles) & set(current_profiles)
        if incoming_profiles[entity_id] != current_profiles[entity_id]
    )
    unchanged = sorted((set(incoming_profiles) & set(current_profiles)) - set(changed))

    current_relations = {
        (item.source, item.relation_type, item.target): item.confidence
        for item in core.identities.relationships
        if item.relation_type in FAMILY_RELATION_TYPES
    }
    incoming_relations = {
        (item.source, item.relation_type, item.target): item.confidence
        for item in catalog.relationships
    }
    relation_add = sorted(key for key in incoming_relations if key not in current_relations)
    relation_change = sorted(
        key
        for key in incoming_relations
        if key in current_relations and incoming_relations[key] != current_relations[key]
    )
    managed = set(incoming_profiles) | {"ENTITY_AMORA", "ENTITY_CHATGPT"}
    relation_remove: list[tuple[str, str, str]] = []
    if replace:
        relation_remove = sorted(
            key
            for key in current_relations
            if key[0] in managed and key[2] in managed and key not in incoming_relations
        )
    return {
        "profile_add": added,
        "profile_change": changed,
        "profile_unchanged": unchanged,
        "relationship_add": [list(key) for key in relation_add],
        "relationship_change": [list(key) for key in relation_change],
        "relationship_remove": [list(key) for key in relation_remove],
    }


def _stage_catalog(core, catalog: PeopleProfileCatalog, *, replace: bool) -> EntityRegistry:
    staged: EntityRegistry = deepcopy(core.identities)
    for profile in catalog.profiles:
        staged.upsert_entity(
            Entity(
                id=profile.entity_id,
                canonical_name=profile.canonical_name,
                aliases=set(profile.aliases),
                entity_type=EntityType.PERSON,
            )
        )
    managed = {profile.entity_id for profile in catalog.profiles} | {"ENTITY_AMORA", "ENTITY_CHATGPT"}
    if replace:
        for relation in tuple(staged.relationships):
            if (
                relation.relation_type in FAMILY_RELATION_TYPES
                and relation.source in managed
                and relation.target in managed
            ):
                staged.remove_relationship(relation.source, relation.relation_type, relation.target)
    for item in catalog.relationships:
        if item.relation_type not in FAMILY_RELATION_TYPES:
            raise ValueError(f"unsupported family relation type: {item.relation_type}")
        if item.source == item.target:
            raise ValueError("relationship endpoints must differ")
        source = staged.get(item.source)
        target = staged.get(item.target)
        allowed = {EntityType.PERSON, EntityType.AI_PERSONA, EntityType.EXTERNAL_AI}
        if source is None or target is None or source.entity_type not in allowed or target.entity_type not in allowed:
            raise ValueError("family relationships require canonical person/persona endpoints")
        staged.upsert_relationship(
            Relationship(
                source=item.source,
                relation_type=item.relation_type,
                target=item.target,
                confidence=item.confidence,
            )
        )
    return staged


def _apply_catalog_atomic(core, catalog: PeopleProfileCatalog, *, replace: bool) -> None:
    """Commit profiles + family state in one SQL transaction.

    Semantic validation happens against a staged EntityRegistry first. The SQL
    transaction then writes profile/alias projections and temporal relationship
    revisions on the database's authoritative connection. Only after commit is
    the shared in-memory registry synchronized.
    """
    _stage_catalog(core, catalog, replace=replace)
    now: datetime = core.clock.now()
    now_text = now.isoformat()
    managed = {profile.entity_id for profile in catalog.profiles} | {"ENTITY_AMORA", "ENTITY_CHATGPT"}
    desired = {
        (item.source, item.relation_type, item.target): item.confidence
        for item in catalog.relationships
    }
    source_revision = f"operator:web:{catalog.revision}"
    db = core.database

    with db._lock, db._conn:
        for profile in catalog.profiles:
            db._conn.execute(
                """INSERT INTO entities(id, canonical_name, entity_type, payload_json)
                   VALUES (?, ?, ?, '{}')
                   ON CONFLICT(id) DO UPDATE SET
                     canonical_name=excluded.canonical_name,
                     entity_type=excluded.entity_type""",
                (profile.entity_id, profile.canonical_name, EntityType.PERSON.value),
            )
            db._conn.execute("DELETE FROM aliases WHERE entity_id = ?", (profile.entity_id,))
            for alias in set(profile.aliases) | {profile.canonical_name}:
                db._conn.execute(
                    "INSERT INTO aliases(normalized_alias, entity_id) VALUES (?, ?)",
                    (normalize_alias(alias), profile.entity_id),
                )
            profile_json = json.dumps(
                profile.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            db._conn.execute(
                """INSERT INTO person_profiles(entity_id, profile_json, source_revision, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(entity_id) DO UPDATE SET
                     profile_json=excluded.profile_json,
                     source_revision=excluded.source_revision,
                     updated_at=excluded.updated_at""",
                (profile.entity_id, profile_json, source_revision, now_text),
            )

        active_rows = db._conn.execute(
            """SELECT id, source_id, relation_type, target_id, confidence
               FROM relationship_revisions
               WHERE valid_from <= ? AND (valid_until IS NULL OR valid_until > ?)""",
            (now_text, now_text),
        ).fetchall()
        active = {
            (row["source_id"], row["relation_type"], row["target_id"]): row
            for row in active_rows
            if row["relation_type"] in FAMILY_RELATION_TYPES
        }

        if replace:
            for key, row in active.items():
                if key[0] in managed and key[2] in managed and key not in desired:
                    db._conn.execute(
                        "UPDATE relationship_revisions SET valid_until = ? WHERE id = ?",
                        (now_text, row["id"]),
                    )
                    db._conn.execute(
                        "DELETE FROM relationships WHERE source = ? AND relation_type = ? AND target = ?",
                        key,
                    )

        for key, confidence in desired.items():
            current = active.get(key)
            supersedes_id = current["id"] if current is not None else None
            needs_revision = current is None or float(current["confidence"]) != float(confidence)
            if current is not None and needs_revision:
                db._conn.execute(
                    "UPDATE relationship_revisions SET valid_until = ? WHERE id = ?",
                    (now_text, current["id"]),
                )
            if needs_revision:
                db._conn.execute(
                    """INSERT INTO relationship_revisions(
                           id, source_id, relation_type, target_id, confidence,
                           source_of_truth, valid_from, valid_until, created_at,
                           supersedes_id, metadata_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
                    (
                        str(uuid4()),
                        key[0],
                        key[1],
                        key[2],
                        confidence,
                        "operator:web:import",
                        now_text,
                        now_text,
                        supersedes_id,
                        json.dumps({"catalog_revision": catalog.revision}, separators=(",", ":")),
                    ),
                )
            db._conn.execute(
                """INSERT INTO relationships(source, relation_type, target, confidence)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(source, relation_type, target)
                   DO UPDATE SET confidence=excluded.confidence""",
                (key[0], key[1], key[2], confidence),
            )

    # Keep existing object references valid for cognition/social modules.
    for profile in catalog.profiles:
        core.identities.upsert_entity(
            Entity(
                id=profile.entity_id,
                canonical_name=profile.canonical_name,
                aliases=set(profile.aliases),
                entity_type=EntityType.PERSON,
            )
        )
    if replace:
        for relation in tuple(core.identities.relationships):
            key = (relation.source, relation.relation_type, relation.target)
            if (
                relation.relation_type in FAMILY_RELATION_TYPES
                and relation.source in managed
                and relation.target in managed
                and key not in desired
            ):
                core.identities.remove_relationship(*key)
    for key, confidence in desired.items():
        core.identities.upsert_relationship(
            Relationship(source=key[0], relation_type=key[1], target=key[2], confidence=confidence)
        )
    _refresh_family_authority(core)


def _private_import_diff(core, payload: IdentityBindingsFile, *, replace: bool) -> dict[str, object]:
    incoming_refs = {_binding_ref(item) for item in payload.bindings}
    current = [
        binding
        for profile in core.profiles.profiles()
        for binding in core.profiles.bindings_for(profile.entity_id)
    ]
    current_refs = {_binding_ref(item) for item in current}
    return {
        "incoming_count": len(payload.bindings),
        "add_or_update_count": len(incoming_refs - current_refs),
        "already_present_count": len(incoming_refs & current_refs),
        "remove_count": len(current_refs - incoming_refs) if replace else 0,
    }


def _validate_private_bindings(core, payload: IdentityBindingsFile) -> None:
    for binding in payload.bindings:
        entity = core.identities.get(binding.entity_id)
        if entity is None or entity.entity_type != EntityType.PERSON:
            raise ValueError(f"binding references unknown person: {binding.entity_id}")


def _apply_private_bindings_atomic(core, payload: IdentityBindingsFile, *, replace: bool) -> None:
    _validate_private_bindings(core, payload)
    now = core.clock.now().isoformat()
    db = core.database
    with db._lock, db._conn:
        if replace:
            db._conn.execute("DELETE FROM platform_identity_bindings")
        for binding in payload.bindings:
            db._conn.execute(
                """INSERT INTO platform_identity_bindings(
                       platform, identifier_type, external_actor_id, account_scope,
                       entity_id, trust, confidence, enabled, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(platform, identifier_type, account_scope, external_actor_id)
                   DO UPDATE SET
                       entity_id=excluded.entity_id,
                       trust=excluded.trust,
                       confidence=excluded.confidence,
                       enabled=excluded.enabled,
                       updated_at=excluded.updated_at""",
                (
                    binding.platform.value,
                    binding.identifier_type,
                    binding.external_actor_id,
                    binding.account_scope,
                    binding.entity_id,
                    binding.trust.value,
                    binding.confidence,
                    int(binding.enabled),
                    now,
                    now,
                ),
            )


def register_people_admin_routes(app, core, require_auth) -> None:
    protected = [Depends(require_auth), Depends(_require_operator)]

    @app.get("/v1/operator/people", dependencies=protected)
    def operator_people() -> dict[str, object]:
        # Keep failures attributable to a specific read-model stage. Do not
        # silently seed, overwrite or skip corrupt canonical records.
        try:
            stored_profiles = core.profiles.profiles()
        except Exception:
            _LOG.exception("operator_people_read_failed stage=profiles")
            raise HTTPException(status_code=503, detail="people profiles unavailable (stage: profiles)") from None
        profiles = []
        for profile in stored_profiles:
            try:
                binding_count = len(_operator_binding_summaries(core, profile.entity_id))
            except Exception:
                _LOG.exception("operator_people_read_failed stage=bindings entity_id=%s", profile.entity_id)
                raise HTTPException(status_code=503, detail="people profiles unavailable (stage: bindings)") from None
            profiles.append({**profile.model_dump(mode="json"), "binding_count": binding_count})
        try:
            entities = [
                _entity_payload(core, entity.id)
                for entity in core.identities.entities
                if entity.entity_type in {EntityType.PERSON, EntityType.AI_PERSONA, EntityType.EXTERNAL_AI}
            ]
            family_authority_ids = sorted(core.profiles.family_authorities())
        except Exception:
            _LOG.exception("operator_people_read_failed stage=entities_or_authorities")
            raise HTTPException(status_code=503, detail="people profiles unavailable (stage: entities_or_authorities)") from None
        return {
            "profiles": profiles,
            "entities": entities,
            "family_relation_types": sorted(FAMILY_RELATION_TYPES),
            "symmetric_relation_types": sorted(SYMMETRIC_RELATION_TYPES),
            "family_authority_ids": family_authority_ids,
        }

    @app.put("/v1/operator/people/{entity_id}", dependencies=protected)
    def operator_put_person(entity_id: str, request: ProfileMutation) -> dict[str, object]:
        if request.profile.entity_id != entity_id:
            raise HTTPException(status_code=422, detail="profile entity_id does not match path")
        current = core.profiles.profile(entity_id)
        authority_changed = (
            current is None and request.profile.can_define_amora_family
        ) or (
            current is not None
            and current.can_define_amora_family != request.profile.can_define_amora_family
        )
        if authority_changed and not request.confirm_family_authority_change:
            raise HTTPException(status_code=409, detail="family authority change requires explicit confirmation")
        try:
            saved = core.profiles.upsert_profile(request.profile)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _refresh_family_authority(core)
        return saved.model_dump(mode="json")

    @app.get("/v1/operator/relationships", dependencies=protected)
    def operator_relationships(include_history: bool = False) -> dict[str, object]:
        with core.database._lock:
            result = {"relationships": _active_family_relationships(core)}
            if include_history:
                result["history"] = _authorized_parent_history(core)
            return result

    @app.put("/v1/operator/relationships", dependencies=protected)
    def operator_put_relationship(request: RelationshipMutation) -> dict[str, object]:
        _validate_family_relation(core, request.source_id, request.relation_type, request.target_id)
        if request.relation_type in SINGULAR_PARENTS:
            return _write_singular_parent(core, request)
        if request.replaces is not None:
            raise HTTPException(status_code=422, detail="replacement only applies to singular parent relationships")
        current = core.world_store.current_relationship(
            request.source_id,
            request.relation_type,
            request.target_id,
        )
        if ("observed_revision" in request.model_fields_set
                and request.observed_revision != (str(current.id) if current else None)):
            raise HTTPException(status_code=409, detail="active relationship changed; reload People")
        if current is not None and current.confidence != request.confidence and not request.confirm_revision:
            raise HTTPException(status_code=409, detail="relationship revision requires explicit confirmation")
        relation = core.relationships.record(
            request.source_id,
            request.relation_type,
            request.target_id,
            confidence=request.confidence,
            source_of_truth="operator:web",
            metadata={"operator_edit": True},
        )
        mirrored = None
        if request.mirror and request.relation_type in SYMMETRIC_RELATION_TYPES:
            mirrored = core.relationships.record(
                request.target_id,
                request.relation_type,
                request.source_id,
                confidence=request.confidence,
                source_of_truth="operator:web",
                metadata={"operator_edit": True, "mirrored": True},
            )
        return {
            "relationship": relation.model_dump(mode="json"),
            "mirrored": mirrored.model_dump(mode="json") if mirrored else None,
        }

    @app.delete("/v1/operator/relationships", dependencies=protected)
    def operator_delete_relationship(
        source_id: str = Query(..., min_length=1, max_length=96),
        relation_type: str = Query(..., min_length=1, max_length=80),
        target_id: str = Query(..., min_length=1, max_length=96),
        mirror: bool = Query(default=True),
        confirm: bool = Query(default=False),
    ) -> dict[str, object]:
        if not confirm:
            raise HTTPException(status_code=409, detail="relationship removal requires explicit confirmation")
        _validate_family_relation(core, source_id, relation_type, target_id)
        changed = _retire_relation(core, source_id, relation_type, target_id)
        mirrored = False
        if mirror and relation_type in SYMMETRIC_RELATION_TYPES:
            mirrored = _retire_relation(core, target_id, relation_type, source_id)
        return {"removed": changed, "mirrored_removed": mirrored}

    @app.get("/v1/operator/people/{entity_id}/bindings", dependencies=protected)
    def operator_bindings(entity_id: str) -> dict[str, object]:
        if core.profiles.profile(entity_id) is None:
            raise HTTPException(status_code=404, detail="person profile not found")
        return {"bindings": _operator_binding_summaries(core, entity_id)}

    @app.get("/v1/operator/people/{entity_id}/bindings/{binding_ref}", dependencies=protected)
    def operator_reveal_binding(entity_id: str, binding_ref: str) -> dict[str, object]:
        item = _find_binding(core, entity_id, binding_ref)
        if item is None:
            raise HTTPException(status_code=404, detail="binding not found")
        return item.model_dump(mode="json")

    @app.post("/v1/operator/people/{entity_id}/bindings", dependencies=protected)
    def operator_add_binding(entity_id: str, binding: PlatformIdentityBinding) -> dict[str, object]:
        if binding.entity_id != entity_id:
            raise HTTPException(status_code=422, detail="binding entity_id does not match path")
        try:
            saved = core.profiles.upsert_binding(binding)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _binding_summary(saved)

    @app.put("/v1/operator/people/{entity_id}/bindings/{binding_ref}", dependencies=protected)
    def operator_edit_binding(entity_id: str, binding_ref: str, binding: PlatformIdentityBinding) -> dict[str, object]:
        if binding.entity_id != entity_id:
            raise HTTPException(status_code=422, detail="binding entity_id does not match path")
        previous = _find_binding(core, entity_id, binding_ref)
        if previous is None:
            raise HTTPException(status_code=404, detail="binding not found")
        if _binding_ref(previous) != _binding_ref(binding):
            core.profiles.upsert_binding(previous.model_copy(update={"enabled": False}))
        saved = core.profiles.upsert_binding(binding)
        return _binding_summary(saved)

    @app.delete("/v1/operator/people/{entity_id}/bindings/{binding_ref}", dependencies=protected)
    def operator_disable_binding(
        entity_id: str,
        binding_ref: str,
        confirm: bool = Query(default=False),
    ) -> dict[str, object]:
        if not confirm:
            raise HTTPException(status_code=409, detail="binding disable requires explicit confirmation")
        previous = _find_binding(core, entity_id, binding_ref)
        if previous is None:
            raise HTTPException(status_code=404, detail="binding not found")
        saved = core.profiles.upsert_binding(previous.model_copy(update={"enabled": False}))
        return _binding_summary(saved)

    @app.get("/v1/operator/people/export", dependencies=protected)
    def operator_people_export() -> dict[str, object]:
        relationships = [
            SeedRelationship(
                source=item.source,
                relation_type=item.relation_type,
                target=item.target,
                confidence=item.confidence,
            )
            for item in core.identities.relationships
            if item.relation_type in FAMILY_RELATION_TYPES
        ]
        catalog = PeopleProfileCatalog(
            schema_version=1,
            revision=core.clock.now().strftime("operator-export-%Y%m%dT%H%M%SZ"),
            profiles=list(core.profiles.profiles()),
            relationships=relationships,
        )
        return catalog.model_dump(mode="json")

    @app.get("/v1/operator/bindings/export", dependencies=protected)
    def operator_bindings_export() -> dict[str, object]:
        payload = IdentityBindingsFile(
            schema_version=1,
            bindings=[
                binding
                for profile in core.profiles.profiles()
                for binding in core.profiles.bindings_for(profile.entity_id)
            ],
        )
        return payload.model_dump(mode="json")

    @app.post("/v1/operator/people/import/preview", dependencies=protected)
    def operator_people_import_preview(request: PublicImportRequest) -> dict[str, object]:
        try:
            _stage_catalog(core, request.catalog, replace=request.replace_family_relationships)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _catalog_diff(core, request.catalog, replace=request.replace_family_relationships)

    @app.post("/v1/operator/people/import/apply", dependencies=protected)
    def operator_people_import_apply(request: PublicImportRequest) -> dict[str, object]:
        if not request.confirm:
            raise HTTPException(status_code=409, detail="people import requires explicit confirmation")
        diff = _catalog_diff(core, request.catalog, replace=request.replace_family_relationships)
        try:
            _apply_catalog_atomic(core, request.catalog, replace=request.replace_family_relationships)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"applied": True, "diff": diff}

    @app.post("/v1/operator/bindings/import/preview", dependencies=protected)
    def operator_bindings_import_preview(request: PrivateImportRequest) -> dict[str, object]:
        try:
            _validate_private_bindings(core, request.payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _private_import_diff(core, request.payload, replace=request.replace)

    @app.post("/v1/operator/bindings/import/apply", dependencies=protected)
    def operator_bindings_import_apply(request: PrivateImportRequest) -> dict[str, object]:
        if not request.confirm:
            raise HTTPException(status_code=409, detail="private bindings import requires explicit confirmation")
        diff = _private_import_diff(core, request.payload, replace=request.replace)
        try:
            _apply_private_bindings_atomic(core, request.payload, replace=request.replace)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"applied": True, "diff": diff, "binding_count": len(request.payload.bindings)}
