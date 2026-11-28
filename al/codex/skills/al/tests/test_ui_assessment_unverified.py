"""A host that cannot attach a browser reports the UI check unverified, never passed (#64)."""
import json
from pathlib import Path

import pytest

import al_assessments

UI_PATH = 'apps/web/src/client/navigation.js'  # a rendered path, so the UI assessment applies
CANDIDATE = {'changed_paths': [UI_PATH], 'diff': ''}
ROLLOUT_OFF = {'applicable': False, 'reason': 'No rollout surface in this change.'}
UNVERIFIED = {'applicable': True, 'reason': 'The change edits client navigation.', 'status': 'UNVERIFIED',
              'host_limitation': 'Browser attachment requires a network policy. Update the desktop app.',
              'attempted': 'createBrowserTab on an owned about:blank tab; the orphan tab was closed.'}


def report(ui):
    return {'assessments': {'rollout': dict(ROLLOUT_OFF), 'ui': ui}}


def test_unverified_ui_with_host_limitation_is_accepted():
    assert al_assessments.triggers(CANDIDATE)[1] is True
    al_assessments.validate(report(dict(UNVERIFIED)), CANDIDATE)


@pytest.mark.parametrize('field', ['host_limitation', 'attempted'])
def test_unverified_ui_must_name_the_limitation_and_the_attempt(field):
    ui = dict(UNVERIFIED)
    del ui[field]
    with pytest.raises(SystemExit, match='unverified UI assessment needs ' + field):
        al_assessments.validate(report(ui), CANDIDATE)


def test_unknown_status_and_unevidenced_ui_still_refuse():
    with pytest.raises(SystemExit, match='unknown UI assessment status'):
        al_assessments.validate(report(dict(UNVERIFIED, status='PASSED', host_limitation='x', attempted='y')
                                       | {'browser': 'b', 'viewport': 'v', 'functional_checks': ['f'],
                                          'alignment_observations': ['a'], 'ux_observations': ['u'], 'artifacts': []}),
                                CANDIDATE)
    plain = {k: v for k, v in UNVERIFIED.items() if k not in {'status', 'host_limitation', 'attempted'}}
    with pytest.raises(SystemExit, match='rendered UI metadata/checks missing'):
        al_assessments.validate(report(plain), CANDIDATE)


def test_schema_accepts_unverified_and_still_requires_evidence_otherwise():
    jsonschema = pytest.importorskip('jsonschema')
    root = Path(al_assessments.__file__).resolve().parents[1] / 'reference' / 'schemas'
    ui_schema = json.loads((root / 'architect-report.json').read_text())['properties']['assessments']['properties']['ui']
    ui_schema = {k: v for k, v in ui_schema.items()}
    # Artifact references are resolved elsewhere; this checks the UI branch logic only.
    ui_schema['properties'] = dict(ui_schema['properties'], artifacts={'type': 'array'})
    for branch in ui_schema['allOf']:
        if 'artifacts' in branch['then'].get('properties', {}):
            branch['then']['properties']['artifacts'] = {'type': 'array', 'minItems': 1}
    jsonschema.validate(UNVERIFIED, ui_schema)
    missing = dict(UNVERIFIED)
    del missing['host_limitation']
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(missing, ui_schema)
    plain = {k: v for k, v in UNVERIFIED.items() if k not in {'status', 'host_limitation', 'attempted'}}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(plain, ui_schema)
