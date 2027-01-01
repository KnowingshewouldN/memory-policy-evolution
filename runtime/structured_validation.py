"""Post-write compatibility check. No data labels, model calls, or edits to native evidence."""
from __future__ import annotations

import json
from collections import Counter

from runtime.native import MANAGER_STRUCTURED, _valid_structured_text, manager_protocol_sha

VERSION = 'B/structured-value-check/2'
LEGACY_ISSUE = 'structured_row_not_followed_no_rewrite'
CONTRACT = 'structured_separate_baseline_v1'


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key')
    return obj


def _reject(_):
    raise ValueError('nonfinite number')


def _decode(raw):
    if type(raw) is not str:
        raise ValueError('expected JSON text')
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject)


def compatible_atoms(text):
    """Return a display-only view. All structural checks remain the original validator's.

    JSON true and false alone may be spelled as the corresponding lowercase string
    in this temporary view. The stored row, prompts, vectors, and scorer never see it.
    """
    try:
        obj = _decode(text)
        atoms = obj['memory_facts']
        if type(atoms) is not list or not 1 <= len(atoms) <= 32:
            return None
        for atom in atoms:
            val = atom['value']
            if type(val) is bool and atom['status'] != 'tombstone':
                atom['value'] = 'true' if val else 'false'
            elif type(val) is str and any(0xD800 <= ord(c) <= 0xDFFF for c in val):
                return None
        if _valid_structured_text(json.dumps(obj, allow_nan=False)):
            return atoms
    except (KeyError, ValueError, TypeError, RecursionError):
        pass
    return None


def _verified_writes(t, actions):
    """Bind the entire command list to native calls, active rows and SQLite history."""
    before, after = t['before'], t['after']
    for snap in (before, after):
        if (snap['complete'] is not True or
                snap['independent_count'] != snap['record_count'] or
                len(snap['rows']) != snap['record_count']):
            return False
    old = {r['raw_id']:r for r in before['rows']}
    new = {r['raw_id']:r for r in after['rows']}
    h0 = {x['raw']['id']:x['raw'] for x in before['history']}
    h1 = {x['raw']['id']:x['raw'] for x in after['history']}
    if (len(old) != len(before['rows']) or len(new) != len(after['rows'])
            or len(h0) != len(before['history']) or len(h1) != len(after['history'])
            or any(h1.get(k) != v for k,v in h0.items())):
        return False
    changes = [h1[k] for k in h1.keys()-h0.keys()]
    by_id = {h['memory_id']:h for h in changes}
    edits = [a for a in actions if a['event']!='NONE']
    if not len(edits)==len(t['writes'])==len(changes)==len(by_id):
        return False
    touched = set()
    for a, w in zip(edits, t['writes']):
        event = a['event']
        if (w['kind'] != {'ADD':'create','UPDATE':'update','DELETE':'delete'}[event]
                or w['outcome'] != 'returned'):
            return False
        kw = w['input']['kwargs']
        if event == 'ADD':
            rid = w['result']
            if rid in old:
                return False
        else:
            rid = kw['memory_id']
            if not rid or rid != t['short_to_raw'][a['id']] or rid not in old:
                return False
        h = by_id[rid]
        if rid in touched or h['event'] != event or h['old_memory'] != old.get(rid, {}).get('text'):
            return False
        touched.add(rid)
        if event == 'DELETE':
            if rid in new or not h['is_deleted']:
                return False
        elif (h['is_deleted'] or kw['data'] != a['text'] or new[rid]['text'] != a['text']
              or h['new_memory'] != a['text'] or new[rid]['version'] != old.get(rid,{}).get('version',0)+1):
            return False
    delta = {rid for rid in old.keys()|new.keys() if
             (old.get(rid,{}).get('text'),old.get(rid,{}).get('version')) !=
             (new.get(rid,{}).get('text'),new.get(rid,{}).get('version'))}
    return delta == touched


def review_event(trace):
    """Produce a derived execution view only for a verified, boolean-only format difference.

    Keep the original event, including its manager anomaly, on disk. No semantic
    status is decided here. Any additional fault retains the original result.
    """
    if trace.get('protocol_issues') != [LEGACY_ISSUE]:
        return trace
    try:
        if (trace['execution_complete'] is not False or trace['errors'] != []
                or trace['write_contract'] != CONTRACT or trace['manager_protocol'] != MANAGER_STRUCTURED
                or trace['manager_protocol_sha256'] != manager_protocol_sha(MANAGER_STRUCTURED)):
            return trace
        extract, manager = trace['llm']
        if (extract['stage']!='extract' or extract['issues'] or manager['stage']!='manager'
                or manager['issues'] != [LEGACY_ISSUE] or manager['parse_status']!='schema_anomaly'
                or manager['manager_protocol']!=trace['manager_protocol']
                or manager['manager_protocol_sha256']!=trace['manager_protocol_sha256']):
            return trace
        actions = manager['actions']
        if _decode(manager['raw']) != {'memory':actions}:
            return trace
        texts = [a['text'] for a in actions if a['event'] in ('ADD','UPDATE')]
        problems = [s for s in texts if not _valid_structured_text(s)]
        if (not problems or manager['add_update_count'] != len(texts)
                or manager['structured_rows'] != len(texts)-len(problems)
                or any(compatible_atoms(s) is None for s in problems)
                or not _verified_writes(trace, actions)):
            return trace
        # A separate, re-computable view. Never alter a native trace or score a slot here.
        return dict(trace, execution_complete=True, protocol_issues=[],
                    value_check=dict(version=VERSION, strict_issues=list(trace['protocol_issues']),
                                     strict_execution_complete=False, boolean_rows=len(problems)))
    except (KeyError, IndexError, ValueError, TypeError, RecursionError):
        return trace


def summary(events):
    """Summarize the raw and derived conditions separately, without exposing row text."""
    strict = Counter()
    interrupted = set()
    backgrounds = set()
    corrections = []
    for t in events:
        dialogue = t['scope']['dialogue']
        backgrounds.add(dialogue)
        change = t.get('value_check')
        strict.update(change['strict_issues'] if change else t['protocol_issues'])
        if change or not t['execution_complete']:
            interrupted.add(dialogue)
        if change:
            corrections.append(dict(event_id=t['event_id'], boolean_rows=change['boolean_rows']))
    return dict(version=VERSION, strict_protocol_issues=dict(strict),
                strict_execution=dict(Counter('interrupted' if d in interrupted else 'complete' for d in backgrounds)),
                compatible_rows=sum(x['boolean_rows'] for x in corrections),
                events=sorted(corrections, key=lambda x:x['event_id']))
