"""Immutable public knowledge contracts. These describe context, never execution authority."""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECTION_CONTRACT_VERSION = 2
PROJECTION_READER_NOTICE = (
    "This project's knowledge projection requires the current reader. "
    "The pinned execution remains authorized; its older knowledge capability is unavailable."
)
EXTRACTOR_VERSION = "6"  # 6: typed engineering relations and explicit declarations
# A code source whose import/endpoint edges came from AL's code facts (#34) is a distinct,
# richer extraction of the same bytes. Per-file edges depend only on path and bytes, so once
# published it stays valid while the bytes do: a later refresh without AL keeps it.
CODE_FACTS_EXTRACTOR = EXTRACTOR_VERSION + "+al-code-facts-6"
V5_CODE_FACTS_EXTRACTOR = EXTRACTOR_VERSION + "+al-code-facts-5"
V4_CODE_FACTS_EXTRACTOR = EXTRACTOR_VERSION + "+al-code-facts-4"
V3_CODE_FACTS_EXTRACTOR = EXTRACTOR_VERSION + "+al-code-facts-3"
PREVIOUS_CODE_FACTS_EXTRACTOR = EXTRACTOR_VERSION + "+al-code-facts-2"
EARLIER_CODE_FACTS_EXTRACTOR = EXTRACTOR_VERSION + "+al-code-facts-1"
ENGINEERING_FACTS_CAPABILITY = "engineering-sse-v6"
LEGACY_CODE_FACTS_EXTRACTOR = "5+al-code-facts-1"
EXTRACTORS = (
    EXTRACTOR_VERSION,
    CODE_FACTS_EXTRACTOR,
    V5_CODE_FACTS_EXTRACTOR,
    V4_CODE_FACTS_EXTRACTOR,
    V3_CODE_FACTS_EXTRACTOR,
    PREVIOUS_CODE_FACTS_EXTRACTOR,
    EARLIER_CODE_FACTS_EXTRACTOR,
    LEGACY_CODE_FACTS_EXTRACTOR,
)
MAX_SOURCE_BYTES = 1_048_576
MAX_REFRESH_BYTES = 67_108_864


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def identity(*parts: str) -> str:
    return digest(canonical(parts).encode())


def version_identity(source_id, sha, extractor, kind, visibility="project"):
    parts = (source_id, sha, extractor, kind)
    return identity(*parts, visibility) if visibility != "project" else identity(*parts)


def projection_identity(repository: Path) -> str:
    """Version the derived projection contract without rekeying project/history/authority IDs.

    Older sealed readers require a raw path identity, and refuse this representation.
    Their execution remains authorized; only incompatible knowledge access is unavailable.
    """
    return canonical(
        ["harness-knowledge-projection", PROJECTION_CONTRACT_VERSION, str(repository.resolve())]
    )


@dataclass(frozen=True)
class KnowledgeScope:
    project_id: str
    repository: Path
    principal_id: str
    purpose: str = "operator"
    task_id: str | None = None
    execution_id: str | None = None
    epoch_id: str | None = None
    authority_generation: int = 0
    policy_generation: int = 0
    role: str = "operator"
    permitted_source_versions: frozenset[str] | None = None
    packet_hash: str | None = None
    snapshot_id: str | None = None
    permitted_digest: str | None = None
    review_id: str | None = None


@dataclass(frozen=True)
class RefreshRequest:
    # None indexes every eligible file. Large inventories are processed incrementally:
    # unchanged sources are hashed and dropped, changed ones publish in bounded batches.
    max_files: int | None = None
    max_file_bytes: int = MAX_SOURCE_BYTES
    included_paths: tuple[str, ...] = ()
    commit: str | None = None


@dataclass(frozen=True)
class SourceVersion:
    source_id: str
    version_id: str
    locator: str
    kind: str
    content_sha256: str
    raw: bytes
    observation: dict
    material_class: str = "repository"
    visibility: str = "project"
    # False when the bytes were hashed but not retained because the version's extraction is
    # already cached: such a source publishes membership only and never new evidence.
    raw_retained: bool = True
    # In-memory only: the lstat identity observed around the read, never persisted.
    stat: tuple | None = field(default=None, compare=False)
    # The extractor this version names (EXTRACTOR_VERSION, or CODE_FACTS_EXTRACTOR for code
    # whose edges are AL's); it is part of the version identity.
    extractor: str = EXTRACTOR_VERSION


@dataclass(frozen=True)
class SourceInventory:
    sources: tuple[SourceVersion, ...]
    complete: bool
    coverage: tuple[dict, ...]
    observation: dict
    names: frozenset[str] | None = None
    names_complete: bool = True
    diagnostics: dict = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Assertion:
    subject: str
    predicate: str
    object: str | None
    value: Any
    text: str
    start_byte: int
    end_byte: int
    origin: str = "structured"
    verification: str = "source-backed"
    confidence: float = 1.0
    applicability: dict = field(default_factory=dict)
    derivation_parents: tuple[str, ...] = ()


@dataclass(frozen=True)
class Extraction:
    assertions: tuple[Assertion, ...]
    coverage: tuple[dict, ...] = ()


@dataclass(frozen=True)
class PreparedSnapshot:
    scope: KnowledgeScope
    inventory: SourceInventory
    extractions: tuple[Extraction, ...]
    expected_policy_generation: int
    unknown: tuple[dict, ...] = ()
    names: frozenset[str] | None = None
    names_complete: bool = True
    cursor: dict | None = None
    rows: tuple | None = None
    reused: frozenset[str] = frozenset()
    carry_forward: bool = False
    contribution: tuple | None = None


@dataclass(frozen=True)
class RefreshResult:
    snapshot_id: str | None
    status: str
    coverage: tuple[dict, ...]
    diagnostics: dict = field(default_factory=dict)


@dataclass(frozen=True)
class QueryLimits:
    bytes: int = 32768
    assertions: int = 40
    hops: int = 2
    examined_edges: int = 200

    def validate(self) -> None:
        if not (
            1024 <= self.bytes <= 32768
            and 1 <= self.assertions <= 40
            and 0 <= self.hops <= 2
            and 0 <= self.examined_edges <= 200
        ):
            raise ValueError("knowledge limits exceed supported bounds")


@dataclass(frozen=True)
class ContextRequest:
    query: str = ""
    entity_refs: tuple[str, ...] = ()
    as_of_snapshot: str | None = None
    limits: QueryLimits = field(default_factory=QueryLimits)
    retrieval_mode: str = field(default="auto", kw_only=True)
    request_version: int = field(default=1, kw_only=True)
    objective: str = field(default="", kw_only=True)
    stage: str | None = field(default=None, kw_only=True)
    affected_entities: tuple[str, ...] = field(default=(), kw_only=True)
    estimated_tokens: int | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class ContextBundle:
    bundle_hash: str
    payload: dict
    receipt_id: str | None = None

    def to_dict(self) -> dict:
        result = {"bundle_hash": self.bundle_hash, **self.payload}
        if self.receipt_id is not None:
            result["receipt_id"] = self.receipt_id
        return result
