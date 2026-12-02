"""Reference adapter for repository-owned review hooks with a per-request character limit.

The caller supplies its complete existing review input, materialized candidate snapshot
and normal read-only provider callback. For oversized inputs a separate inspection
callback returns the provider's completion status, artifact receipt and findings
validated against the original policy and eligible evidence. Exceptions abort the hook.
"""
import hashlib
import json
import secrets
import tempfile
from pathlib import Path


def _findings(inspect, prompt, cwd, receipt):
    result = inspect(prompt, cwd)
    if not isinstance(result, dict) or set(result) != {'status', 'artifact_receipt', 'findings'}:
        raise ValueError('review provider did not return an inspection result')
    if result['status'] != 'complete':
        raise ValueError('review provider did not complete its assigned inspection')
    if result['artifact_receipt'] != receipt:
        raise ValueError('review provider returned an invalid artifact receipt')
    findings = result['findings']
    if not isinstance(findings, list) or not all(isinstance(item, dict) for item in findings):
        raise ValueError('review provider did not return a validated findings list')
    return findings


def review(prompt, snapshot, limit, submit, *, inspect=None):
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
        nonce = secrets.token_hex(16)
        common = (f'Inspect the frozen candidate in {source}. The complete original review request is in {complete} '
                  f'(UTF-8 SHA-256 {digest}). Apply its exact rules, scope and accepted decisions. '
                  'Return status complete only after assessing the assigned scope. If necessary material is unavailable '
                  'or inspection cannot finish, return status incomplete. Keep findings in the original format.\n')
        cross = (common + f'Review all cross-file, cross-part, and policy interactions across the complete change. '
                 f'The validated part findings are in {json.dumps(str(reports.relative_to(base)))}. '
                 f'Return additional findings and an artifact_receipt: lowercase hex SHA-256 of these bytes in order, '
                 f'with no separators: the ASCII nonce {nonce}, the entire original input file, the entire part findings file.')
        prefix = (common + 'Report artifact_receipt as null for this inline part. '
                  'Review the following consecutive part of the original request, starting at character ')
        capacity = limit - len(prefix) - len(str(len(prompt))) - len(':\n')
        if capacity <= 0 or len(cross) > limit:
            raise ValueError('review input limit cannot accommodate the handoff instructions')
        if len(prompt) > 64 * capacity:
            raise ValueError('review input exceeds the 64-part verification budget')
        if not callable(inspect):
            raise ValueError('oversized review requires a completion-aware inspection callback')
        findings = []
        for offset in range(0, len(prompt), capacity):
            portion = prefix + str(offset) + ':\n' + prompt[offset:offset + capacity]
            findings.extend(_findings(inspect, portion, base, None))
        saved = json.dumps(findings, sort_keys=True, ensure_ascii=False).encode('utf-8')
        reports.write_bytes(saved)
        reports.chmod(0o400)
        proof = hashlib.sha256(nonce.encode('ascii'))
        proof.update(raw)
        proof.update(saved)
        findings.extend(_findings(inspect, cross, base, proof.hexdigest()))
        if artifact.read_bytes() != raw or reports.read_bytes() != saved:
            raise ValueError('review handoff changed during inspection')
        unique = {json.dumps(f, sort_keys=True, ensure_ascii=False): f for f in findings}
        return list(unique.values())
