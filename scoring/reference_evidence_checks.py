"""Private, versioned evidence checks for REF. No dispatch, training data or votes.

Retain the wire protocol, evidence validator, deterministic controls and aggregation.
The caller archives both the original response and this local assessment separately.
"""
from copy import deepcopy
from fractions import Fraction
import hashlib
from pathlib import Path
import re

from . import reference_judge_protocol as rp


VERSION = 'B/REF-evidence/1'


def fingerprint():
    return rp.digest(dict(version=VERSION, parent=rp.fingerprint(),
                          local=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))


# Finite grammar, only for explicit duration minima. A tentative second number
# is not a lower bound. Months/years are not fixed-length durations.
_NUM = {'a': 1, 'an': 1, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
        'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'eleven': 11,
        'twelve': 12, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
        '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
_UNITS = {'hour': 1, 'day': 24, 'week': 168, '小时': 1, '天': 24, '周': 168}
_NUMBER = r'(?:[0-9]{1,5}(?:\.[0-9]{1,4})?|' + '|'.join(_NUM) + ')'
_DURATION = re.compile(
    r'(?:(?:\bat least|\bminimum of|\bno less than)\s+|至少\s*)'
    r'(?P<num>' + _NUMBER + r')(?P<half1>\s+and a half)?\s*'
    r'(?P<unit>(?:hour|day|week)s?\b|小时|天|周)(?P<half2>\s+and a half\b|半)?', re.I)
_DUE = re.compile(r'\b(?:due(?: date)?|deadline)\b|截止|到期', re.I)
_SUBMISSION = re.compile(r'\b(?:submitted|submission|turned in|delivered|filed)\b|提交|交付', re.I)
_DUE_DATE = re.compile(
    r'\b(?:due(?: date)?|deadline)\b(?:\s+(?:is|was|on|of))?[:\s]+'
    r'(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+'
    r'([0-3]?[0-9])(?:st|nd|rd|th)?\b', re.I)


def _bounds(text):
    for m in _DURATION.finditer(text.casefold()):
        number = m['num']
        amount = Fraction(_NUM[number]) if number in _NUM else Fraction(number)
        if m['half1'] or m['half2']:
            amount += Fraction(1, 2)
        yield amount * _UNITS[m['unit'].rstrip('s')]


def _clauses(ob):
    if not isinstance(ob, dict):
        return
    for field in ('required_current_value', 'assertion'):
        if isinstance(ob.get(field), str):
            yield ob[field]
    extra = ob.get('additional_semantic_requirements')
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, dict) and isinstance(item.get('assertion'), str):
                yield item['assertion']


def _positive_gap(text):
    # Only a personal preference with an explicit lower bound. Do not use
    # a different entity's minimum, a suggested buffer or a generic policy.
    return (re.search(r'\bprefer(?:s|red|ence)?\b|本人偏好|个人偏好', text, re.I)
            and not re.search(r"\b(?:not|never|no longer|doesn't|don't)\b|不再|不偏好", text, re.I))


def _due_dates(lines):
    return {(m.casefold(), int(d)) for line in lines for m,d in _DUE_DATE.findall(line)}


def _unsupported(ob, evidence, rows):
    """A veto, never a source of a new PASS/FAIL. Only inspect cited storage."""
    clauses = list(_clauses(ob))
    quotes = [e['quote'] for e in evidence]
    compound = [c for c in clauses if _DUE.search(c) and _SUBMISSION.search(c)]
    if compound:
        dates = _due_dates(compound)
        if (not any(_DUE.search(q) for q in quotes) or not any(_SUBMISSION.search(q) for q in quotes)
                or (dates and _due_dates(quotes) != dates)):
            return 'submission_does_not_establish_deadline'
    required = {n for c in clauses if _positive_gap(c) for n in _bounds(c)}
    if not required:
        return None
    observed = set()
    for e in evidence:
        try:
            parsed = rp.old._loads(rows[e['row_id']])
        except (ValueError, rp.ProtocolError):
            continue
        fs = parsed.get('memory_facts') if isinstance(parsed, dict) else None
        if not isinstance(fs, list) or len(fs) != 1 or not isinstance(fs[0], dict):
            continue
        f = fs[0]
        value = f.get('value')
        if (f.get('subject') == 'self' and f.get('status') == 'current'
                and isinstance(value, str) and value and value in e['quote']
                and _positive_gap(value)):
            observed.update(_bounds(value))
    # A looser floor and a possible stricter preference are logically
    # compatible. They do not prove the required floor, or its opposite.
    if len(required) != 1 or observed != required:
        return 'preference_minimum_not_established'
    return None


def _restore_scan(item, t, aliases, complete):
    """Recover one lost R prefix in a canonical full scan, never a witness ID."""
    if (not complete or t.get('allow_absence', False) or item.get('verdict') != 'PASS'
            or item.get('basis') != 'supported'):
        return None
    scan = item.get('reviewed_rows')
    expected = list(aliases)
    if type(scan) is not list or len(scan) != len(expected):
        return None
    bad = [(a, b) for a, b in zip(scan, expected) if a != b]
    if len(bad) != 1 or bad[0][0] != bad[0][1][1:]:
        return None
    proposal = dict(item, reviewed_rows=expected)
    try:
        rp._result(proposal, t, aliases, complete)
    except (ValueError, KeyError, TypeError, rp.ProtocolError):
        return None
    if any(e['row_id'] == bad[0][1] for e in item['evidence']):
        return None
    return proposal


def assess(packet, raw):
    """Return a separate evaluator input and the private, auditable decision log.

    No answer key, background ID, agent ballot, model rationale or future turn
    participates in the checks. Invalid envelopes retain the original abstention.
    """
    try:
        original = rp.validate(packet, raw)
    except (rp.ProtocolError, TypeError, KeyError, ValueError):
        return raw, []
    _, rows, _, targets = rp._wire(packet)
    validated = {z['target_id']: z for z in original['results']}
    store = {row['id']: row['text'] for row in rows.values()}
    response = rp.old._loads(raw) if type(raw) is str else deepcopy(raw)
    changes = []
    for i, item in enumerate(response['results']):
        if (type(item) is not dict or type(item.get('target_id')) is not str
                or item['target_id'] not in targets):
            continue
        t = targets[item['target_id']]
        before = validated[t['id']]
        current = before
        why = None
        if (before['protocol_error'] == 'unrecognized reviewed row'
                and original['shape_complete']):
            proposal = _restore_scan(item, t, rows, packet['complete'])
            if proposal is not None:
                current = rp._result(proposal, t, rows, packet['complete'])
                item = proposal
                why = 'unique_full_scan_prefix'
        if current['status'] != 'pass' or current['basis'] != 'supported':
            continue
        problem = _unsupported(t['obligation'], current['evidence'], store)
        if problem:
            # Never change a failed or invalid target into a negative judgment.
            # Preserve the original evidence and rationale in the raw receipt.
            if before['status'] != 'pass':
                continue
            item = dict(item, verdict='UNKNOWN', basis='uncertain', reason=problem)
            why = problem
        if why:
            after = rp._result(item, t, rows, packet['complete'])
            response['results'][i] = item
            changes.append(dict(target_id=t['id'], before=before['status'], after=after['status'],
                                rule=why, original_evidence_hash=before['evidence_hash']))
    if not changes:
        return raw, []
    checked = rp.validate(packet, response)
    changed = {x['target_id']: x['after'] for x in changes}
    for x in checked['results']:
        if x['status'] != changed.get(x['target_id'], validated[x['target_id']]['status']):
            raise ValueError('unexpected collateral change')
    return response, changes
