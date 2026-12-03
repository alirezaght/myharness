"""Explicit, cited engineering declarations; never infer architectural entailment."""

import json
import re
from pathlib import PurePosixPath

from harness.knowledge.models import Assertion, Extraction

_BLOCK = re.compile(r"^```engineering-links\n(.*?)\n```[ \t]*$", re.M | re.S)
_RELATIONS = {"governed-by", "implements", "relevant-test"}
_PREFIXES = {"file", "module", "symbol", "decision", "requirement", "event", "endpoint"}


def _reference(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and value.split(":", 1)[0] in _PREFIXES
        and ":" in value
        and not any(ord(c) < 32 for c in value)
    )


def declarations(source):
    """Only a dedicated fenced JSON block declares applicability or test relevance.

    This is attributed source evidence of a declaration. Existence and truth of its
    external targets are not proved by the declaration and never become verified-by.
    """
    text = source.raw.decode("utf-8")
    assertions, coverage = [], []
    for match in _BLOCK.finditer(text):
        start = len(text[: match.start()].encode())
        end = len(text[: match.end()].encode())
        try:
            record = json.loads(match[1])
            if not isinstance(record, dict) or record.get("schema") != 1:
                raise ValueError("unsupported declaration schema")
            links = record["links"]
            if not isinstance(links, list) or len(links) > 40:
                raise ValueError("declaration link limit")
            pending = []
            for link in links:
                if (
                    not isinstance(link, dict)
                    or link.get("relation") not in _RELATIONS
                    or not _reference(link.get("subject"))
                    or not _reference(link.get("target"))
                    or not isinstance(link.get("support"), str)
                    or not link["support"].strip()
                    or len(link["support"]) > 2048
                ):
                    raise ValueError("invalid engineering declaration")
                for ref in (link["subject"], link["target"]):
                    if ref.startswith("file:"):
                        path = PurePosixPath(ref[5:])
                        if path.is_absolute() or ".." in path.parts or path.as_posix() != ref[5:]:
                            raise ValueError("invalid source reference")
                pending.append(
                    Assertion(
                        link["subject"],
                        link["relation"],
                        link["target"],
                        {"support": link["support"]},
                        link["support"],
                        start,
                        end,
                        origin="attributed-inference",
                        verification="unverified",
                        applicability={
                            "evidence_kind": "declaration",
                            "target_resolution": "unresolved",
                            "caveat": (
                                "Declared applicability; external target and entailment "
                                "require source checking"
                            ),
                        },
                    )
                )
            assertions.extend(pending)
        except (ValueError, KeyError, TypeError):
            coverage.append(
                {
                    "locator": source.locator,
                    "status": "unresolved",
                    "reason": "invalid-engineering-declaration",
                }
            )
    return Extraction(tuple(assertions), tuple(coverage))
