import collections
from collections import Counter
import re

def check(condition, reason):
    if not condition:
        raise ValueError(reason)

def replace_names(mapping):
    check(all(k.strip() and re.fullmatch(r'Alias[A-Za-z0-9]+',v) for k,v in mapping.items()),'bad aliases')
    pat=re.compile(r'(?<![a-z])(?:'+'|'.join(map(re.escape,sorted(mapping,key=len,reverse=True)))+r')(?![a-z])',re.I) if mapping else None
    table={k.casefold():v for k,v in mapping.items()}
    def redact(x):
        if isinstance(x,str) and pat:return pat.sub(lambda m:table[m[0].casefold()],x)
        if isinstance(x,dict):return {k:redact(v) for k,v in x.items()}
        if isinstance(x,list):return list(map(redact,x))
        return x
    return redact

def local_decision(rows, parent_labels):
    """Compare the same snapshots under one O judge protocol, including offline rescoring."""
    labels=('positive','negative','unknown')
    check(len(rows)==len(parent_labels) and {(r['i'],r['j']) for r in rows}==parent_labels.keys(),
          'local pair mismatch')
    counts=Counter()
    invalid=False
    for row in rows:
        before=parent_labels[row['i'],row['j']]
        after=row['after']
        check(row['before']==before and before in labels and after in labels,'local label mismatch')
        counts[before,after]+=1
        if row.get('execution_failure') or row.get('diagnostic')=='invalid_manager_response':
            invalid=True
    repaired=counts['negative','positive']
    regressed=counts['positive','negative']
    new_unknown=counts['positive','unknown']+counts['negative','unknown']
    return dict(repaired=repaired,regressed=regressed,new_unknown=new_unknown,
                eligible=repaired>regressed and not invalid)

def transitions(x,y,n):
    check(len(x)==n and x.keys()==y.keys() and set(x.values())|set(y.values()) <= {'pass','fail','unknown'},'paired rows')
    return dict(collections.Counter(x[k]+'->'+y[k] for k in x))

def select(parent,cand,current,after,base,new,old_rows,new_rows):
    for pol,pack,rows in ((parent,current,old_rows),(cand,after,new_rows)):
        check(pack['split']=='V' and pack['policy_sha']==pol.sha and pack['n']==pack['completed']==10 and
              pack['manifest_sha']==current['manifest_sha'] and pack['passed']==list(rows.values()).count('pass')
              and pack['judgeable']==10-list(rows.values()).count('unknown'),'validation integrity')
    dialogue=transitions(old_rows,new_rows,10)
    points=transitions(base,new,120)
    count=lambda rows:dict(collections.Counter(rows.values()))
    delta=list(new.values()).count('pass')-list(base.values()).count('pass')
    active=cand if delta>0 else parent
    return dict(accepted=delta>0,active_after=active.sha,reason='point_gain' if delta>0 else
                ('point_tie' if delta==0 else 'point_decline'),point_delta=delta,points=points,
                before=count(base),after=count(new),dialogue=dialogue,old_dialogue=count(old_rows),
                new_dialogue=count(new_rows)),active

def safe_execution(rows):
    return not any(r.get('execution_failure') or r.get('diagnostic')=='invalid_manager_response' for r in rows)
