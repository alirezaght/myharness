"""Chunks stay within authorized evidence spans and preserve original UTF-8 byte offsets."""

import re
from dataclasses import dataclass

from harness.knowledge.models import digest

CHUNKER_VERSION = "evidence-structure-1"
MAX_CHUNK_BYTES = 4096
MAX_CHUNKS = 96


@dataclass(frozen=True)
class SemanticChunk:
    start: int
    end: int
    sha256: str
    text: str
    assertions: tuple[str, ...]


def chunks(raw, kind, evidence):
    units = sorted(
        {(e["start_byte"], e["end_byte"]) for e in evidence if e["predicate"] == "defines"}
    )
    if not units:
        units = sorted({(e["start_byte"], e["end_byte"]) for e in evidence})
    elif kind == "python":
        definitions = tuple(units)
        for ref in evidence:
            if ref["predicate"] == "defines":
                continue
            cursor, end = ref["start_byte"], ref["end_byte"]
            for left, right in definitions:
                if cursor < left < end:
                    units.append((cursor, min(left, end)))
                if left <= end:
                    cursor = max(cursor, right)
            if cursor < end:
                units.append((cursor, end))
        units = sorted(set(units))
    result, seen = [], set()
    for start, end in units:
        if not 0 <= start < end <= len(raw):
            continue
        # Paragraph/heading boundaries are byte positions, never decoded character offsets.
        boundaries = [start]
        if kind != "python":
            boundaries.extend(
                start + m.end() for m in re.finditer(rb"\n\s*\n|\n(?=#+ )", raw[start:end])
            )
        boundaries.append(end)
        for left, right in zip(boundaries, boundaries[1:], strict=False):
            while left < right and len(result) < MAX_CHUNKS:
                stop = min(right, left + MAX_CHUNK_BYTES)
                while stop > left:
                    try:
                        text = raw[left:stop].decode("utf-8")
                        break
                    except UnicodeDecodeError:
                        stop -= 1
                if stop == left:
                    break
                associations = tuple(
                    sorted(
                        {
                            e["assertion_id"]
                            for e in evidence
                            if e["start_byte"] <= left
                            and stop <= e["end_byte"]
                            and (
                                e["predicate"] == "defines"
                                or not any(
                                    d["predicate"] == "defines"
                                    and d["start_byte"] <= left
                                    and stop <= d["end_byte"]
                                    for d in evidence
                                )
                            )
                        }
                    )
                )[:16]
                if text.strip() and associations and (left, stop) not in seen:
                    result.append(
                        SemanticChunk(left, stop, digest(raw[left:stop]), text, associations)
                    )
                    seen.add((left, stop))
                left = stop
    return tuple(result)
