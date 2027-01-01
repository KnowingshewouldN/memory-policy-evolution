"""Bind assessed actions to visible inputs before emitting reflection examples."""
import re
import json
from optimization import optimizer as opt
from selection import check, replace_names
from proposal_judge import judge

def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def judgment(q, raw, policy):
    check(getattr(policy, 'visible_judge', False), 'visible evidence policy required')
    return judge(q, raw)

def classify(q,raw,*,policy=None):
    verdict,changes=judgment(q,raw,policy)
    if verdict=={'verdict':'abstain'}:
        return None
    sign='negative' if verdict['verdict']=='manager_error' else 'positive'
    # No free-form Judge text, reference or user. Include only bound proposal evidence.
    proof=verdict['proof']
    fresh=[q['visible'][f] for f in proof if f.startswith('F')]
    if sign=='negative' and verdict['trigger'] in ('change','erase','add') and not fresh:
        raise ValueError('missing fresh evidence')
    if not getattr(policy,'visible_judge',False) and verdict['trigger']=='erase' and any(re.search(
            r"\b(?:not|never|don['’]t|no need to)\s+(?:delete|forget|erase|stop tracking|remove)\b",s,re.I)
            for s in fresh):
        raise ValueError('contrary erase context')
    acts=[]
    for key,op in verdict['actions'].items():
        a=q['proposed'][key]
        acts.append([op,a['id']]+([a['text']] if op in ('UPDATE','ADD') else []))
    facts=fresh
    rows=[compact([q['visible'][c]['id'],q['visible'][c]['text']]) for c in proof if c.startswith('C')]
    summary=('SUCCESS preserve ' if sign=='positive' else 'ERROR repair ')+verdict['trigger']
    payload=opt.public_evidence(dict(redaction_verified=True,visible=dict(
        facts=facts,candidates=rows,action=compact(acts),write_delta='proposal only',local_reason=summary)))
    # Only validated literal excerpts. No free-form rationale or proposed alternative.
    payload['quotes']=[[k if k.startswith('F') else 'row '+str(q['visible'][k]['id']),quote]
                       for k,s in proof.items() for quote in verdict.get('verified_quotes',{}).get(k,[s])]
    return sign,payload,changes

def facts(x):
    if isinstance(x,dict) and set(x)=={'memory_facts'}:
        keys=['subject','attribute','status','value']
        if all(set(r)==set(keys) for r in x['memory_facts']):
            return [[r[k] for k in keys] for r in x['memory_facts']]
    return x

def example(q,raw,sign,token,*,aliases,full=True,policy=None):
    obj,_=judgment(q,raw,policy)
    check({'manager_error':'negative','correct':'positive'}.get(obj['verdict']) == sign, 'inconsistent label')
    visible=q['visible']
    fs={k:v for k,v in visible.items() if k.startswith('F')}
    cs={k:[v['id'],facts(v['text'])] for k,v in visible.items() if k.startswith('C')}
    actions={k:[v['op'],v['id'],facts(v['text'])] for k,v in q['proposed'].items()}
    relevant=set(obj['proof'])|set(re.findall(r'\bC\d+\b',obj['why']))
    targets={a[1] for k,a in actions.items() if a[0] in ('UPDATE','DELETE') or (a[0]=='NONE' and k in obj['actions'])}
    if not full:cs={k:v for k,v in cs.items() if k in relevant or v[0] in targets}
    if not full:actions={k:a for k,a in actions.items() if a[0]!='NONE' or k in obj['actions'] or a[1] in {v[0] for v in cs.values()}}
    check(set(obj['actions'])<=set(actions) and set(obj['proof'])<=set(fs)|set(cs),'missing evidence')
    view=dict(case=token,label='ERROR' if sign=='negative' else 'SUCCESS',facts=fs,old=cs,proposal=actions,
              assessed=list(obj['actions']),trigger=obj['trigger'])
    if sign=='negative' and full and getattr(policy,'focused_feedback',False):
        from proposal_reasons import grounded_reason
        view['judge_feedback']=grounded_reason(visible,q['proposed'],obj)
    result=replace_names(aliases)(view)
    if getattr(policy,'visible_judge',False):
        # A third-party subject may also occur in free text and other attributes.
        # Use one local pseudonym consistently across facts, rows, actions and reasons.
        subjects={fact['subject'] for row in visible.values() if isinstance(row,dict)
                  and isinstance(row.get('text'),dict) for fact in row['text'].get('memory_facts',[])
                  if isinstance(fact.get('subject'),str)}
        for i,subject in enumerate(sorted(subjects)):
            if not subject or subject.lower() in ('self','user','none','add','update','delete','current') or subject.lower().startswith('alias'):
                continue
            pattern=r'(?<![a-z0-9])'+re.escape(subject).replace('_',r'[ _]')+r'(?![a-z0-9])'
            if re.search(pattern,' '.join(fs.values()),re.I):
                def anonymize(value):
                    if isinstance(value,dict):return {k:anonymize(v) for k,v in value.items()}
                    if isinstance(value,list):return [anonymize(v) for v in value]
                    if isinstance(value,str):return re.sub(pattern,'AliasSubject'+str(i),value,flags=re.I)
                    return value
                for key in ('facts','old','proposal','judge_feedback'):
                    if key in result:result[key]=anonymize(result[key])
    return result


def select_examples(records, policy, aliases):
    """Consume pre-redacted records, at most one example per sign per dialogue."""
    from runtime.gateway import digest
    seen = set()
    examples = []
    audit = []
    for dialogue, packet, raw in records:
        row = dict(selected=False)
        audit.append(row)
        try:
            result = classify(packet, raw, policy=policy)
            if result is None:
                row['reason'] = 'abstain'
                continue
            sign, payload, _ = result
            if (sign, dialogue) in seen:
                row['reason'] = 'duplicate'
                continue
            case = digest([dialogue, payload])[:12]
            view = example(packet, raw, sign, case, aliases=aliases, policy=policy)
        except (KeyError, ValueError, TypeError, IndexError):
            row['reason'] = 'unsupported'
            continue
        examples.append(view)
        row.update(selected=True, sign=sign, case=case)
        seen.add((sign, dialogue))
    return examples, audit
