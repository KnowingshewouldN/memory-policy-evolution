"""Adapters for the next O feedback run. No network entry point or change to signed runs."""
from optimization.optimizer import Engine

from runtime import native, fact_values
from runtime import structured_validation as sv


def _only_long_value(text):
    """Historical length-only diagnostic, not an admission check."""
    atoms=fact_values.atoms(text)
    return bool(atoms and all(a['value'] is None or type(a['value']) is str for a in atoms)
                and any(isinstance(a['value'],str) and len(a['value'])>160 for a in atoms))


def feedback_view(t):
    """Let a bound O proposal reach the judge. This never awards a positive label."""
    if t.get('protocol_issues') != [sv.LEGACY_ISSUE]:
        return t
    try:
        scope = t['scope']
        if (scope['arm'] != 'O-' + scope['policy_hash'] or t['errors'] != []
                or t['execution_complete'] is not False or t['write_contract'] != sv.CONTRACT
                or t['manager_protocol'] != native.MANAGER_STRUCTURED
                or t['manager_protocol_sha256'] != native.manager_protocol_sha(native.MANAGER_STRUCTURED)):
            return t
        extract, manager = t['llm']
        if (extract['stage'] != 'extract' or extract['issues'] or manager['stage'] != 'manager'
                or manager['issues'] != [sv.LEGACY_ISSUE] or manager['parse_status'] != 'schema_anomaly'
                or manager['manager_protocol'] != t['manager_protocol']
                or manager['manager_protocol_sha256'] != t['manager_protocol_sha256']):
            return t
        actions = manager['actions']
        if (sv._decode(manager['raw']) != {'memory': actions} or
                native.illegal_existing_actions(actions,t['id_map']) or
                any(a['event'] not in ('ADD','UPDATE','NONE','DELETE') for a in actions)):
            return t
        texts = [a['text'] for a in actions if a['event'] in ('ADD', 'UPDATE')]
        bad = [s for s in texts if not native._valid_structured_text(s)]
        checked=[fact_values.atoms(s) for s in bad]
        if (not bad or manager['add_update_count'] != len(texts)
                or manager['structured_rows'] != len(texts) - len(bad)
                or any(atoms is None for atoms in checked)
                or not sv._verified_writes(t, actions)):
            return t
        scalar_types=sorted({type(a['value']).__name__ for atoms in checked for a in atoms
                             if type(a['value']) in (bool,int,float)})
        return dict(t, execution_complete=True, protocol_issues=[],
                    feedback_compat={'reason': 'verified_scalar_value' if scalar_types else 'verified_long_value',
                                     'scalar_types':scalar_types,'rows': len(bad),
                                     'original_issues': list(t['protocol_issues'])})
    except (KeyError, TypeError, IndexError, ValueError, RecursionError):
        return t


def canonical_append(reply, policy):
    """Normalize only the unambiguous append-to-policy spelling. Preserve legacy scope."""
    if not isinstance(reply, dict):
        return reply
    edits = reply.get('edits')
    if not isinstance(edits, list) or not edits:
        return reply
    from proposal_prompts import ManagedPolicy
    if not isinstance(policy, ManagedPolicy) and (policy.zone.strip() or len(edits) != 1):
        return reply
    def normalize(item):
        if isinstance(item, dict) and item.get('op') == 'append' and item.get('target') == 'policy':
            return dict(item, target='')
        return item
    normalized = [normalize(item) for item in edits]
    return dict(reply, edits=normalized) if normalized != edits else reply


class JointEngine(Engine):
    """Pass to proposal_joint_main.generate. Raw gateway responses stay immutable."""
    def __init__(self, parent):
        super().__init__()
        self.parent = parent

    def ask(self, port, stage, system, user):
        response = super().ask(port, stage, system, user)
        return canonical_append(response, self.parent) if stage == 'reflection' else response
