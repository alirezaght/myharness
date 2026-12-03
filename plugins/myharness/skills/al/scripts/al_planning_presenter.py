"""A smaller authoring template; canonical proof and report validation stay unchanged."""

import copy

import al_planning_template as T
import al_proof_json as J


def compact(response, canonical):
    """Omit only fields the existing report validator restores from the canonical packet."""
    view = copy.deepcopy(response)
    template = view['report_template']
    _omit(template, T.restored(None))
    view['canonical_response'] = canonical
    content = response['content']
    view['task_views'] = [
        {'canonical_artifact': reference, 'content': deduplicate_text(J.read(reference))}
        for reference in [content['task_package'], *content['accepted_amendments']]
    ]
    view['authoring_instructions'] = (
        'Read this entire view and inspect repository/discovery. task_views contain the full task: '
        'same_text_as repeats exact text at an earlier JSON pointer; text_parts concatenate references '
        'and literal text without added whitespace. Fill report_template; planning report restores '
        'omitted fixed fields. canonical_artifact and canonical_response retain originals for inspection.'
    )
    return view


def _omit(value, fields):
    for key, nested in fields.items():
        if key not in value:
            continue
        if nested is None:
            del value[key]
        else:
            _omit(value[key], nested)


def deduplicate_text(value):
    """Represent repeated long text and exact prefix reuse without changing any source byte."""
    seen = []
    def visit(item, pointer):
        if isinstance(item, str) and len(item) >= 160:
            for previous, location in seen:
                if item == previous:
                    return {'same_text_as': location}
            prefixes = [(text, location) for text, location in seen if item.startswith(text)]
            if prefixes:
                text, location = max(prefixes, key=lambda pair: len(pair[0]))
                seen.append((item, pointer))
                return {'text_parts': [{'same_text_as': location}, {'text': item[len(text):]}]}
            seen.append((item, pointer))
            return item
        if isinstance(item, dict):
            keys = [key for key in ('original_request', 'accepted_spec', 'acceptance') if key in item]
            keys += [key for key in item if key not in keys]
            return {key: visit(item[key], pointer + '/' + key.replace('~', '~0').replace('/', '~1')) for key in keys}
        if isinstance(item, list):
            return [visit(child, pointer + '/' + str(index)) for index, child in enumerate(item)]
        return item
    return visit(value, '')
