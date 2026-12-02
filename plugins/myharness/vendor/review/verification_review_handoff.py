"""Reference adapter for repository-owned review hooks with a per-request character limit.

The caller supplies its complete existing review input, materialized candidate snapshot
and normal read-only provider callback. The callback must return findings validated by
the hook against its original policy and eligible evidence. Exceptions abort the hook.
"""
import hashlib
import json
import tempfile
from pathlib import Path


def _findings(submit, prompt, cwd):
    findings = submit(prompt, cwd)
    if not isinstance(findings, list) or not all(isinstance(item, dict) for item in findings):
        raise ValueError('review provider did not return a validated findings list')
    return findings


def review(prompt, snapshot, limit, submit):
    """Return all validated findings, including the mandatory cross-part assessment."""
    if type(limit) is not int or limit <= 0:
        raise ValueError('review input limit must be a positive character count')
    if len(prompt) <= limit:
        return submit(prompt, snapshot)
    snapshot = Path(snapshot).resolve(strict=True)
    raw = prompt.encode('utf-8')
    digest = hashlib.sha256(raw).hexdigest()
    with tempfile.TemporaryDirectory(prefix='review-input-', dir=snapshot.parent) as temp:
        handoff = Path(temp)
        artifact = handoff / 'full-input.txt'
        artifact.write_bytes(raw)
        artifact.chmod(0o400)
        # Work in the disposable parent. The handoff is a sibling, outside the exact source tree.
        base = snapshot.parent
        source = json.dumps(snapshot.name)
        complete = json.dumps(str(artifact.relative_to(base)))
        reports = handoff / 'findings.json'
        common = (f'Inspect the frozen candidate in {source}. The complete original review request is in {complete} '
                  f'(UTF-8 SHA-256 {digest}). Apply its exact rules, scope, accepted decisions and output contract. '
                  'Use the read-only snapshot and full input for surrounding context.\n')
        cross = (common + f'Review all cross-file, cross-part, and policy interactions across the complete change. '
                 f'The validated part findings are in {json.dumps(str(reports.relative_to(base)))}. '
                 'Return any additional findings under the original contract.')
        prefix = common + 'Review the following consecutive part of the original request, starting at character '
        capacity = limit - len(prefix) - len(str(len(prompt))) - len(':\n')
        if capacity <= 0 or len(cross) > limit:
            raise ValueError('review input limit cannot accommodate the handoff instructions')
        if len(prompt) > 64 * capacity:
            raise ValueError('review input exceeds the 64-part verification budget')
        findings = []
        for offset in range(0, len(prompt), capacity):
            portion = prefix + str(offset) + ':\n' + prompt[offset:offset + capacity]
            findings.extend(_findings(submit, portion, base))
        saved = json.dumps(findings, sort_keys=True, ensure_ascii=False).encode('utf-8')
        reports.write_bytes(saved)
        reports.chmod(0o400)
        findings.extend(_findings(submit, cross, base))
        if artifact.read_bytes() != raw or reports.read_bytes() != saved:
            raise ValueError('review handoff changed during inspection')
        unique = {json.dumps(f, sort_keys=True, ensure_ascii=False): f for f in findings}
        return list(unique.values())
