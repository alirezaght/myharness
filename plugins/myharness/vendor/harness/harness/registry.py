"""Decision Registry (SPEC §6.4): Git-versioned Markdown records, one file per version.

The current version lives at <dir>/DEC-NNNN-<slug>.md; superseded versions move to
<dir>/history/DEC-NNNN-v<N>-<slug>.md with only their Status line changed and a
Superseded by line added, so the whole chain stays readable from a plain clone.
"""

import os
import re
from pathlib import Path

from harness.db import utcnow
from harness.decisions import (
    HISTORY_DIR,
    DecisionParseError,
    DecisionRecord,
    DecisionStatus,
    decision_files,
    history_files,
    load_decisions,
    load_history,
    mark_superseded,
    parse_decision,
    render_record,
    slug,
)
from harness.md_record import scan_record

_ID_IN_NAME = re.compile(r"^DEC-(\d+)")
_ID_NUMBER = re.compile(r"^DEC-(\d+)$")


def _number(decision_id: str | None) -> int | None:
    match = _ID_NUMBER.match((decision_id or "").strip())
    return int(match.group(1)) if match else None


def _owners(path: Path) -> set[int]:
    """Decision numbers an unreadable file may hold: its ID field, if any, and its file name."""
    owners = set()
    if match := _ID_IN_NAME.match(path.name):
        owners.add(int(match.group(1)))
    try:
        _, fields, _ = scan_record(path.read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError, ValueError):
        return owners
    if (number := _number(fields.get("id"))) is not None:
        owners.add(number)
    return owners


def _create(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(text)


class DecisionRegistry:
    def __init__(self, directory: Path):
        self.directory = Path(directory)

    @property
    def history_dir(self) -> Path:
        return self.directory / HISTORY_DIR

    def records(self) -> list[DecisionRecord]:
        return load_decisions(self.directory)

    def readable(self) -> tuple[list[DecisionRecord], list[DecisionParseError]]:
        """Records that parse, and the errors of those that do not (each names its file)."""
        unreadable: list[DecisionParseError] = []
        return load_decisions(self.directory, unreadable), unreadable

    def get(self, decision_id: str) -> DecisionRecord:
        records, unreadable = self.readable()
        # An unreadable file that may hold this id is reported as itself: never as absent, and
        # never hidden behind a readable record of the same id that a write could then replace.
        number = _number(decision_id)
        own = [e for e in unreadable if number is not None and number in _owners(e.path)]
        if own:
            raise own[0]
        found = [r for r in records if r.id == decision_id]
        if not found:
            raise ValueError(f"{decision_id} is not a decision in {self.directory}")
        if len(found) > 1:
            paths = ", ".join(str(r.path) for r in found)
            raise ValueError(f"{decision_id} has more than one current record: {paths}")
        return found[0]

    def history(self, decision_id: str) -> list[DecisionRecord]:
        return load_history(self.directory, decision_id)

    def chain(self, decision_id: str) -> list[DecisionRecord]:
        current = self.get(decision_id)
        return [*self.history(decision_id), current]

    def next_id(self) -> str:
        files = [*decision_files(self.directory), *history_files(self.directory)]
        numbers = [int(m.group(1)) for p in files if (m := _ID_IN_NAME.match(p.name))]
        return f"DEC-{max(numbers, default=0) + 1:04d}"

    def references(self, decision_id: str) -> list[DecisionRecord]:
        pattern = re.compile(rf"\b{re.escape(decision_id)}\b")
        return [
            r
            for r in self.readable()[0]
            if r.id != decision_id
            and any(pattern.search(text) for text in (r.decision, r.rationale, r.impact))
        ]

    def record(
        self,
        title: str,
        content: str,
        rationale: str,
        scope: str | None = None,
        impact: str | None = None,
    ) -> DecisionRecord:
        """A brand-new approved decision at version 1; never overwrites an existing file."""
        decision_id = self.next_id()
        text = render_record(
            decision_id, title, 1, utcnow(), scope or "", None, content, rationale, impact or ""
        )
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{decision_id}-{slug(title)}.md"
        try:
            _create(path, text)
        except FileExistsError as error:
            raise ValueError(f"{path} already exists; refusing to overwrite it") from error
        return parse_decision(path)

    def supersede(
        self,
        decision_id: str,
        title: str,
        content: str,
        rationale: str,
        scope: str | None,
        impact: str | None,
        expected_version: int,
    ) -> DecisionRecord:
        """Record version N+1 and move version N, marked superseded, into history/."""
        return self.transition(
            decision_id, title, content, rationale, scope, impact, expected_version=expected_version
        )

    def transition(
        self,
        decision_id,
        title,
        content,
        rationale,
        scope,
        impact,
        *,
        expected_version,
        status=DecisionStatus.APPROVED,
        expected_status=DecisionStatus.APPROVED,
        mutations=None,
    ):
        from harness.registry_mutation import registry_mutation

        current = self.get(decision_id)
        status, expected_status = DecisionStatus(status), DecisionStatus(expected_status)
        if status not in {
            DecisionStatus.APPROVED,
            DecisionStatus.REJECTED,
        } or expected_status not in {DecisionStatus.APPROVED, DecisionStatus.REJECTED}:
            raise ValueError("Unsupported registry transition status")
        if current.status is not expected_status:
            raise ValueError(
                f"{decision_id} is {current.status}; only {expected_status} "
                "decisions can be changed"
            )
        if current.version != expected_version:
            raise ValueError(f"{decision_id} changed since the proposal (now v{current.version})")
        version = current.version + 1
        text = render_record(
            decision_id,
            title,
            version,
            utcnow(),
            scope or "",
            f"{decision_id} v{current.version}",
            content,
            rationale,
            impact or "",
            status=status,
        )
        old_text = current.path.read_text(encoding="utf-8")
        old_slug = current.path.stem.removeprefix(decision_id).lstrip("-") or slug(current.title)
        archived = mark_superseded(old_text, f"{decision_id} v{version}")
        history_path = self.history_dir / f"{decision_id}-v{current.version}-{old_slug}.md"
        same_title = " ".join(title.split()) == current.title
        new_path = self.directory / (
            current.path.name if same_title else f"{decision_id}-{slug(title)}.md"
        )
        if new_path != current.path and new_path.exists():
            raise ValueError(f"{new_path} already exists; refusing to overwrite it")
        self.history_dir.mkdir(parents=True, exist_ok=True)
        with registry_mutation() as changed:
            changed.capture(current.path)
            try:
                changed.create(history_path, archived, _create)
            except FileExistsError as error:
                raise ValueError(
                    f"{history_path} already exists; refusing to overwrite it"
                ) from error
            if new_path == current.path:
                staged = new_path.with_name(f".{new_path.name}.tmp")
                changed.create(staged, text, _create)
                os.replace(staged, new_path)
                changed.mark(new_path)
            else:
                changed.create(new_path, text, _create)
                current.path.unlink()
                changed.mark(current.path)
            record = parse_decision(new_path)
            if mutations is not None:
                mutations.merge(changed)
            return record
