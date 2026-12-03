"""Summary adapter over the same profile-verified no-tool native authoring transport."""

from harness.authoring_native import NativeAuthor
from harness.knowledge.models import canonical
from harness.knowledge.summary_contract import MAX_EVIDENCE_BYTES, PROMPT, validate_output


class NativeSummaryProvider:
    def __init__(self, host="codex", *, executable=None, timeout=180, model="gpt-6.1-sol"):
        self.model = model
        self.author = NativeAuthor(host, executable=executable, timeout=timeout)

    @property
    def identity(self):
        # Profile includes the pinned executable, catalog and exact model configuration.
        import tempfile
        from pathlib import Path

        from harness.authoring_policy import build_profile

        with tempfile.TemporaryDirectory(prefix="harness-summary-probe-") as directory:
            profile = build_profile(
                self.author.host, Path(directory), executable=self.author.executable
            )
        return {
            "model": self.model,
            "host": self.author.host,
            "profile_identity": profile["identity"],
            "executable": profile["executable"],
            "catalog_hash": profile["catalog_hash"],
        }

    def generate(self, evidence, *, cancelled=lambda: False):
        context = canonical(evidence)
        if len(context.encode()) > MAX_EVIDENCE_BYTES:
            raise ValueError("summary evidence exceeds budget")
        value = self.author._run_bounded(
            {
                "native_profile": {
                    "available": True,
                    "profile_identity": self.identity["profile_identity"],
                }
            },
            PROMPT + context,
            lambda raw: validate_output(raw, evidence),
            cancelled=cancelled,
            observed=lambda process: None,
            model=self.model,
        )
        return value, {
            "usage": self.author.usage,
            "cost": None,
            "profile_identity": self.author.profile_identity,
        }
