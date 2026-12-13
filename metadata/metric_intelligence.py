"""Shared registry for declarative, versioned business metric domain packs."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import string


@dataclass(frozen=True)
class DomainPack:
    """An immutable deployment-owned metric pack."""

    payload: dict

    @property
    def pack_id(self):
        return self.payload["pack_id"]

    @property
    def version(self):
        return self.payload["version"]

    @property
    def concepts(self):
        return tuple(self.payload.get("concepts", ()))


class DomainPackRegistry:
    """Load and validate packs without changing the analytical engine."""

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory or Path(__file__).parent / "ontology")

    def load(self) -> tuple[dict, ...]:
        packs = []
        for path in sorted(self.directory.glob("unified.v1.json")):
            payload = json.loads(path.read_text(encoding="utf-8"))
            self._validate(payload, path)
            packs.append(payload)
        return tuple(packs)

    @staticmethod
    def _validate(payload, path):
        if not isinstance(payload, dict) or not isinstance(payload.get("pack_id"), str) or not payload.get("pack_id"):
            raise ValueError(f"Metric pack {path} has no pack_id")
        if not isinstance(payload.get("version"), str) or not payload["version"].startswith("1."):
            raise ValueError(f"Metric pack {path} has an invalid version")
        roles = payload.get("roles") or {}
        concepts = payload.get("concepts") or []
        ids = {concept.get("id") for concept in concepts}
        if len(ids) != len(concepts) or None in ids:
            raise ValueError(f"Metric pack {path} has duplicate or missing concept ids")
        for concept in concepts:
            if not concept.get("aliases") or not concept.get("definition"):
                raise ValueError(f"Metric pack {path} has an incomplete concept")
            if not set(concept.get("dependencies", ())) <= ids:
                raise ValueError(f"Metric pack {path} references an unknown dependency")
            for template in concept.get("templates", ()):
                operands = set(template.get("operands", ()))
                if not operands <= roles.keys():
                    raise ValueError(f"Metric pack {path} references an unknown operand role")
                names = {name for _, name, _, _ in string.Formatter().parse(template.get("expression", "")) if name}
                if names != operands:
                    raise ValueError(f"Metric pack {path} has an operand/template mismatch")

    def packs(self) -> tuple[dict, ...]:
        return self.load()

    def by_id(self, pack_id: str) -> dict | None:
        return next((pack for pack in self.load() if pack["pack_id"] == pack_id), None)


def registry(directory: str | Path | None = None) -> DomainPackRegistry:
    return DomainPackRegistry(directory)


class MetricResolutionInterface:
    """Stable adapter boundary for planning and declarative domain packs."""

    def resolve(self, question: str, schema: dict, existing=()):
        from metadata.ontology import candidates
        return candidates(question, schema, existing)
