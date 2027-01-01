"""Project an O judge's citations onto visible facts and proposed effects only."""
import re
from runtime.fact_values import literal, same_content


def _atoms(text):
    if isinstance(text, dict) and isinstance(text.get('memory_facts'), list):
        return [a for a in text['memory_facts'] if isinstance(a, dict)]
    return []


def _aliases(text):
    values = [text] if isinstance(text, str) else [a.get('value') for a in _atoms(text)]
    return {token for v in values if isinstance(v, str)
            for token in re.findall(r'\bAlias(?:Extra)?\d+\b', v)}


def _current(text):
    for fact in _atoms(text):
        if (fact.get('status') == 'current' and literal(fact.get('value')) is not None
                and fact.get('subject') and fact.get('attribute')):
            yield (fact['subject'], fact['attribute']), literal(fact['value'])


def grounded_reason(visible, proposed, verdict):
    """Called after classification. Never serialize why, alternative or any PRIVATE field.

    Only use the judge's prose to identify cited public operations. Reconstruct
    the factual mismatch from the exact rows, not the judge's proposed remedy.
    """
    proof = verdict['proof']
    evidence = {}
    for k, quote in proof.items():
        if not re.fullmatch(r'[FC]\d+', k) or k not in visible:
            raise ValueError('unbound reason reference')
        value = visible[k] if k.startswith('F') else visible[k]['text']
        atoms=_atoms(value)
        values = [value] if isinstance(value, str) else [a.get('value') for a in atoms]
        quotes=verdict.get('verified_quotes',{}).get(k,[quote])
        for part in quotes:
            if not part.strip() or not (any((isinstance(v,str) and part in v) or literal(v)==part for v in values)
                                        or any(a.get('attribute')==part for a in atoms)):
                raise ValueError('unbound reason quote')
        evidence[k] = ' | '.join(quotes)
    fresh = {k:v for k,v in evidence.items() if k.startswith('F')}
    old = {visible[k]['id']:k for k in evidence if k.startswith('C')}
    mentioned = set(re.findall(r'\bA\d+\b', verdict['why']))
    cited=set(re.findall(r'\bC\d+\b',verdict['why'])) if 'verified_quotes' in verdict else set()
    actions = {k:proposed[k] for k in verdict['actions'] if k in mentioned or
               (proposed[k]['op']!='ADD' and old.get(proposed[k]['id']) in cited)}
    if not actions:
        actions = {k:proposed[k] for k in verdict['actions']}
    reasons = []
    current = {}
    for k, action in actions.items():
        op = action['op']
        row = old.get(action['id']) if op != 'ADD' else None
        if op == 'DELETE' or (op != 'ADD' and row is None):
            continue
        actual = visible[row]['text'] if op == 'NONE' else action['text']
        if verdict['trigger'] == 'erase':
            if row and 'verified_quotes' in verdict:
                for atom in _atoms(actual):
                    value=literal(atom.get('value'))
                    if value is None:
                        continue
                    field=atom.get('attribute','')
                    old_atoms=_atoms(visible[row]['text'])
                    if not any(literal(a.get('value'))==value and
                               all(a.get(key)==atom.get(key) for key in ('subject','attribute'))
                               for a in old_atoms):
                        continue
                    for f in fresh:
                        fact=visible[f]
                        if not verdict.get('evidence_only'):
                            # Frozen O2 and already-running v3 callers only.
                            from proposal_judge import erase_request
                            if not erase_request(fact):
                                continue
                        words=set(re.findall(r'[a-z0-9]+',fact.lower()))
                        common=words & set(field.lower().split('_'))
                        subject=atom.get('subject','').lower()
                        if not (len(common)>=2 or (common and subject!='self' and subject in words)):
                            continue
                        if atom.get('status')=='readable_forgotten':
                            reasons.append(f"{k} ({op}) marks {row}.{field} readable_forgotten but keeps "
                                           f"the same readable value despite {f}. Other fields in the row are separate.")
                        elif op=='NONE':
                            reasons.append(f"{k} (NONE) leaves {row}.{field} readable. The judge flags this "
                                           f"retained field against {f}. Check whether the request covers "
                                           "this field or only a related value.")
                        break
            for c in old.values():
                shared = _aliases(actual) & _aliases(evidence[c])
                anchors = [f for f,quote in fresh.items() if shared & _aliases(quote)]
                if anchors:
                    effect = {'ADD':'reintroduces', 'UPDATE':'still stores', 'NONE':'retains'}[op]
                    reasons.append(f"{k} ({op}) {effect} readable identity from {c} despite "
                                   f"the removal request in {', '.join(anchors)}. The identity remains readable.")
                    break
        if op == 'UPDATE' and same_content(actual,visible[row]['text']):
            reasons.append(f"{k} (UPDATE) repeats {row} unchanged, so the proposed update has no effect.")
        for field, value in _current(actual):
            current.setdefault(field, []).append((k, row, value))

    # A split schema can leave a previous, broader schema current in parallel.
    if verdict['trigger']=='change' and 'verified_quotes' in verdict:
        for (subject,field), entries in current.items():
            if not field.endswith(('_format','_schema','_template')):
                continue
            for a,c,_ in entries:
                if actions[a]['op']!='NONE' or not c:
                    continue
                added=[u for (s,key),items in current.items() if s==subject and key!=field
                       and key.split('_')[-2:]==field.split('_')[-2:]
                       for u,_,_ in items if actions[u]['op']=='ADD']
                if added:
                    reasons.append(f"{a} retains {c}'s current {field} while {', '.join(added)} add "
                                   f"separate current formats for {', '.join(fresh)}. The proposed additions "
                                   "do not retire the earlier format, leaving overlapping instructions.")

    for (subject, attribute), entries in current.items():
        for i,(a, c, v) in enumerate(entries):
            for z, d, w in entries[i+1:]:
                if a == z or v == w:
                    continue
                refs = [f for f,q in fresh.items() if v in q or w in q]
                if not refs:
                    continue
                left = f"{a} ({actions[a]['op']}" + (f" on {c}" if c else '') + ')'
                right = f"{z} ({actions[z]['op']}" + (f" on {d}" if d else '') + ')'
                reasons.append(f"{left} and {right} leave two different current values for "
                               f"{subject}.{attribute}. Check the roles specified in {', '.join(refs)}.")
    if not reasons:
        # A label and a quote alone do not establish a specific causal story.
        reasons.append('The judge disputed the cited actions against the quoted evidence. '
                       'A more specific mismatch could not be verified. Explain any uncertainty.')
    return dict(quotes=evidence, cited_actions=list(actions), reasons=list(dict.fromkeys(reasons)))
