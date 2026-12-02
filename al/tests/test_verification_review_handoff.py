"""The repository hook retains full source, every finding and a cross-part review."""
import hashlib
import json
import re

import pytest

from al.verification_review_handoff import review


def complete(request, cwd, findings):
    receipt = None
    if 'starting at character ' not in request:
        nonce = re.search(r'ASCII nonce ([a-f0-9]{32}),', request)[1]
        artifact = next(cwd.glob('review-input-*/full-input.txt'))
        receipt = hashlib.sha256(nonce.encode() + artifact.read_bytes()
                                 + artifact.with_name('findings.json').read_bytes()).hexdigest()
    return {'status': 'complete', 'artifact_receipt': receipt, 'findings': findings}


def original_provider(*args):
    pytest.fail('oversized input reached the ordinary provider')


def test_over_budget_transports_exact_input_and_preserves_cross_file_result(tmp_path):
    snapshot = tmp_path / 'candidate'
    snapshot.mkdir()
    (snapshot / 'caller').write_text('uses X')
    (snapshot / 'provider').write_text('supplies Y')
    prompt = 'Always inspect caller/provider together.\n' + ('input αβγ\n' * 1800) + 'END'
    segments = []
    calls = []

    def provider(request, cwd):
        calls.append(request)
        assert len(request) <= 1400 and cwd == tmp_path
        artifact = next(cwd.glob('review-input-*/full-input.txt'))
        assert artifact.read_text() == prompt
        assert artifact.stat().st_mode & 0o222 == 0
        assert set(p.name for p in (cwd / 'candidate').iterdir()) == {'caller', 'provider'}
        part = re.search(r'starting at character (\d+):\n', request)
        if part:
            assert int(part[1]) == sum(map(len, segments))
            segments.append(request[part.end():])
            return complete(request, cwd, [{'finding': 'part concern'}])
        assert ''.join(segments) == prompt
        reports = json.loads(artifact.with_name('findings.json').read_text())
        assert len(reports) == len(segments) and all(f == {'finding': 'part concern'} for f in reports)
        assert (snapshot / 'caller').read_text()[-1] != (snapshot / 'provider').read_text()[-1]
        return complete(request, cwd, [{'finding': 'cross-file mismatch'}])

    assert review(prompt, snapshot, 1400, original_provider, inspect=provider) == [
        {'finding': 'part concern'}, {'finding': 'cross-file mismatch'}]
    assert len(calls) == len(segments) + 1 and len(segments) > 1
    assert list(tmp_path.iterdir()) == [snapshot]


def test_short_input_uses_original_provider_contract(tmp_path):
    calls = []
    def provider(prompt, cwd):
        calls.append((prompt, cwd))
        return [{'original': True}]
    assert review('abc', tmp_path, 3, provider) == [{'original': True}]
    assert calls == [('abc', tmp_path)] and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('stop', ['part', 'cross', 'altered'])
def test_unavailable_or_altered_review_is_never_returned_as_clean(tmp_path, stop):
    snapshot = tmp_path / 'candidate'
    snapshot.mkdir()
    seen = []
    def provider(request, cwd):
        phase = 'part' if 'starting at character' in request else 'cross'
        seen.append(phase)
        if phase == stop:
            raise RuntimeError('provider unavailable')
        response = complete(request, cwd, [])
        if phase == 'cross' and stop == 'altered':
            artifact = next(cwd.glob('review-input-*/full-input.txt'))
            artifact.chmod(0o600)
            artifact.write_bytes(b'changed')
        return response
    with pytest.raises((RuntimeError, ValueError), match='provider unavailable|changed during inspection'):
        review('a' * 7200, snapshot, 1200, original_provider, inspect=provider)
    assert seen and (seen[-1] == 'part' if stop == 'part' else seen[-1] == 'cross')


def test_budget_or_missing_typed_result_fails_before_success(tmp_path):
    snapshot = tmp_path / 'snapshot'
    snapshot.mkdir()
    def unexpected(*args):
        pytest.fail('oversize input must stop before any provider call')
    with pytest.raises(ValueError, match='64-part'):
        review('x' * 200_000, snapshot, 1200, unexpected)
    with pytest.raises(ValueError, match='completion-aware'):
        review('x' * 2_000, snapshot, 1200, unexpected)
    with pytest.raises(ValueError, match='inspection result'):
        review('x' * 2_000, snapshot, 1200, unexpected, inspect=lambda text, cwd: [])


@pytest.mark.parametrize('bad', ['part-incomplete', 'cross-incomplete', 'copied-digest', 'reports-only',
                                 'stale-receipt', 'missing-receipt', 'invalid-findings'])
def test_unfinished_or_unread_review_cannot_report_clean(tmp_path, bad):
    snapshot = tmp_path / 'candidate'
    snapshot.mkdir()
    prompt = 'public text α\n' * 300
    previous_receipts = []
    def provider(request, cwd):
        response = complete(request, cwd, [])
        part = 'starting at character ' in request
        if part:
            if bad == 'part-incomplete':
                response['status'] = 'incomplete'
            return response
        if bad == 'stale-receipt' and not previous_receipts:
            previous_receipts.append(response['artifact_receipt'])
            return response
        if bad == 'cross-incomplete':
            response['status'] = 'incomplete'
        if bad == 'invalid-findings':
            response['findings'] = None
        if bad == 'copied-digest':
            response['artifact_receipt'] = hashlib.sha256(prompt.encode()).hexdigest()
            assert response['artifact_receipt'] in request
        if bad == 'reports-only':
            report = next(cwd.glob('review-input-*/findings.json'))
            response['artifact_receipt'] = hashlib.sha256(report.read_bytes()).hexdigest()
        if bad == 'stale-receipt':
            response['artifact_receipt'] = previous_receipts[0]
        if bad == 'missing-receipt':
            response['artifact_receipt'] = None
        return response
    if bad == 'stale-receipt':
        assert review(prompt, snapshot, 1400, original_provider, inspect=provider) == []
    with pytest.raises(ValueError, match='did not complete|invalid artifact receipt|findings list'):
        review(prompt, snapshot, 1400, original_provider, inspect=provider)
