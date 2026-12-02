"""The repository hook retains full source, every finding and a cross-part review."""
import json
import re

import pytest

from al.verification_review_handoff import review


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
            return [{'finding': 'part concern'}]
        assert ''.join(segments) == prompt
        reports = json.loads(artifact.with_name('findings.json').read_text())
        assert len(reports) == len(segments) and all(f == {'finding': 'part concern'} for f in reports)
        assert (snapshot / 'caller').read_text()[-1] != (snapshot / 'provider').read_text()[-1]
        return [{'finding': 'cross-file mismatch'}]

    assert review(prompt, snapshot, 1400, provider) == [{'finding': 'part concern'}, {'finding': 'cross-file mismatch'}]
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
        if phase == 'cross' and stop == 'altered':
            artifact = next(cwd.glob('review-input-*/full-input.txt'))
            artifact.chmod(0o600)
            artifact.write_bytes(b'changed')
        return []
    with pytest.raises((RuntimeError, ValueError), match='provider unavailable|changed during inspection'):
        review('a' * 7200, snapshot, 1200, provider)
    assert seen and (seen[-1] == 'part' if stop == 'part' else seen[-1] == 'cross')


def test_budget_or_missing_typed_result_fails_before_success(tmp_path):
    snapshot = tmp_path / 'snapshot'
    snapshot.mkdir()
    def unexpected(*args):
        pytest.fail('oversize input must stop before any provider call')
    with pytest.raises(ValueError, match='64-part'):
        review('x' * 200_000, snapshot, 1200, unexpected)
    with pytest.raises(ValueError, match='findings list'):
        review('x' * 2_000, snapshot, 1200, lambda text, cwd: {})
