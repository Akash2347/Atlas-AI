"""Versioned, user-managed definitions/relationships; never populated by an LLM."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sqlite3
import config

from pydantic import Field

from agent.reasoning.analytical_ir import SourceReference, StrictModel
from config import AUTO_AUTHORIZE_INFERRED
from metadata.ontology import GroundingProposal, schema_fingerprint

class RelationshipEnd(StrictModel):
    source: SourceReference
    columns: list[str] = Field(min_length=1, max_length=16)


class VerifiedRelationship(StrictModel):
    left: RelationshipEnd
    right: RelationshipEnd


class VerifiedKey(StrictModel):
    source: SourceReference
    columns: list[str] = Field(min_length=1, max_length=16)


class BusinessMetadata(StrictModel):
    definitions: dict[str, str] = Field(default_factory=dict, max_length=128)
    inferred_definitions: dict[str, str] = Field(default_factory=dict, max_length=8)
    allow_inferred_metrics: bool = False
    authorized_inferred_metrics: list[str] = Field(default_factory=list, max_length=128)
    ontology_groundings: list[GroundingProposal] = Field(default_factory=list, max_length=8)
    definition_schema_fingerprint: str | None = None
    definition_evidence: dict[str, list[dict]] = Field(default_factory=dict, max_length=136)
    relationships: list[VerifiedRelationship] = Field(default_factory=list, max_length=128)
    keys: list[VerifiedKey] = Field(default_factory=list, max_length=128)


class BusinessMetadataStore:
    def __init__(self, db_path):
        self.path = str(db_path)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS analytical_metadata (user_id INTEGER PRIMARY KEY, version INTEGER NOT NULL, payload TEXT NOT NULL)")

    def get(self, user_id):
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT version,payload FROM analytical_metadata WHERE user_id=?", (int(user_id),)).fetchone()
        return {"version": row[0], "metadata": json.loads(row[1])} if row else {"version": 0, "metadata": BusinessMetadata().model_dump()}

    def put(self, user_id, metadata):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO analytical_metadata(user_id,version,payload) VALUES (?,1,?) ON CONFLICT(user_id) DO UPDATE SET version=version+1,payload=excluded.payload",
                       (int(user_id), metadata.model_dump_json()))
        return self.get(user_id)


def apply_metadata(schema, envelope, sheets, *, allow_inactive=False):
    metadata = BusinessMetadata.model_validate_json(json.dumps(envelope["metadata"]))
    result = copy.deepcopy(schema)

    inactive = []
    def table_for(source):
        if source.kind == "sql":
            table = (((result.get("sql") or {}).get("databases") or {}).get(source.source_id, {}).get("tables") or {}).get(source.table)
        else:
            table = result.get("excel", {}).get(source.source_id) if source.table == source.source_id else None
        if table is None:
            if not allow_inactive:
                raise ValueError("Business metadata references an unavailable source")
            address = source.model_dump(mode="json")
            if address not in inactive:
                inactive.append(address)
        return table

    active_relationships = []
    for relationship in metadata.relationships:
        if len(relationship.left.columns) != len(relationship.right.columns):
            raise ValueError("Relationship key lengths do not match")
        endpoints = [(end, table_for(end.source)) for end in (relationship.left, relationship.right)]
        if any(table is None for _, table in endpoints):
            continue
        for end, table in endpoints:
            if not set(end.columns) <= table.get("columns", {}).keys():
                raise ValueError("Relationship contains an unknown physical column")
        active_relationships.append(relationship)
    for key in metadata.keys:
        table = table_for(key.source)
        if table is None:
            continue
        if not set(key.columns) <= table.get("columns", {}).keys():
            raise ValueError("Declared key contains an unknown physical column")
        if key.source.kind != "excel":
            raise ValueError("SQL keys must be established by database metadata")
        frame = sheets.get(key.source.source_id)
        if frame is None or frame[key.columns].isna().any().any() or frame.duplicated(key.columns).any():
            raise ValueError("Declared spreadsheet key is not unique and non-NULL in the current complete data")
        table["unique_constraints"] = list(table.get("unique_constraints") or [])
        table["unique_constraints"].append({"column_names": key.columns})
        for column in key.columns:
            info = table["columns"][column]
            table["columns"][column] = {**(info if isinstance(info, dict) else {"type": info}), "nullable": False}
    
    current = schema_fingerprint(schema)
    stale = metadata.definition_schema_fingerprint not in {None, current}
    result["verified_definitions"] = {} if stale else metadata.definitions
    result["inferred_definitions"] = {} if stale else metadata.inferred_definitions
    result["allow_inferred_metrics"] = metadata.allow_inferred_metrics and not stale
    result["auto_authorize_inferred"] = bool(getattr(config, "AUTO_AUTHORIZE_INFERRED", False))
    result["authorized_inferred_metrics"] = [] if stale else metadata.authorized_inferred_metrics
    result["_ontology_proposals"] = [] if stale else [p.model_dump(mode="json") for p in metadata.ontology_groundings]
    if stale:
        result["inactive_metric_definitions"] = "Saved definitions require revalidation against the changed source schema."
    result["verified_relationships"] = [r.model_dump(mode="json") for r in active_relationships]
    result["business_metadata_version"] = envelope["version"]
    if inactive:
        result["inactive_business_metadata_sources"] = inactive
    return result
