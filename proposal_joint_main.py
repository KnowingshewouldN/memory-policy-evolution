"""Joint analysis and policy editing with an injected response port."""
import re
from optimization import optimizer as opt
from runtime.gateway import digest, canonical
from feedback import compact as encode

def lock(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as stream:
        stream.write(canonical(record))

def build_request(engine,parent,examples,history,meta,*,draft=None):
    """Render without dispatch, also used by the one-call O-only preview."""
    import proposal_prompts as prompts
    managed=isinstance(parent,prompts.ManagedPolicy)
    if not managed or meta:raise opt.Invalid('managed policies only, without meta')
    system=prompts.SYSTEM
    head=prompts.manager_template(parent)
    head+='Recent rejected changes '+encode(history)+'\n'
    legend='Evidence: old=[row ID,facts], proposal=[op,row ID,facts], structured facts=[subject,attribute,status,value]. Label covers assessed actions.\n'
    from runtime import text_limits as limits
    max_input = limits.envelope('reflect', (16384,1536))[0]
    tail='\n'+prompts.TASK
    if draft is not None:
        head+='Already proposed edits (quoted data): '+encode(draft)+'\n'
        tail='\n'+prompts.SUPPLEMENT
    if managed:
        tail+='\nRequired ERROR keys: '+encode([x['case'] for x in examples if x['label']=='ERROR'])
    if parent.zone.strip():
        tail+='\nIf needed instead of append use replace on one exact complete editable line as target. Never edit the fixed policy.'
    user=head+legend+encode(examples)+tail
    size=lambda s:len((system+s).encode())+32
    if size(user)>max_input:
        # Lossless sharing of repeated strings; never slice a fact or proposal.
        from collections import Counter
        counts=Counter()
        def walk(obj,fn):
            if isinstance(obj,dict):return {k:walk(v,fn) for k,v in obj.items()}
            if isinstance(obj,list):return [walk(v,fn) for v in obj]
            return fn(obj) if isinstance(obj,str) else obj
        walk(examples,lambda s:counts.update([s]))
        refs={s:'$'+str(k) for k,(s,m) in enumerate(counts.items()) if m>1 and (m-1)*len(s.encode())>6*m+12}
        if refs and not any(re.fullmatch(r'\$\d+',s) for s in counts):
            table={v:k for k,v in refs.items()}
            compact=head+legend+'Shared literal values '+encode(table)+'\n'+encode(walk(examples,lambda s:refs.get(s,s)))+tail
            if size(compact)<size(user):user=compact
    if size(user)>max_input:raise opt.Invalid('evidence_overflow')
    return system,user,size(user)

def generate(engine,port,n,parent,examples,history,meta,guard,forbidden,root,*,allow_supplement=True):
    import proposal_prompts as prompts
    managed=isinstance(parent,prompts.ManagedPolicy)
    system,user,size=build_request(engine,parent,examples,history,meta)
    lock(root/f'joint-input-{n}.json',dict(examples=examples,history=history,meta_hash=opt.hashtext(meta),
                parent=parent.sha,request=digest([system,user]),size=size))
    guard()
    obj=engine.ask(port,'reflection',system,user)
    if managed and isinstance(obj,dict) and 'mechanism' not in obj:
        obj=dict(obj,mechanism={})
    if not isinstance(obj,dict) or set(obj)!={'mechanism','preserve','edits'}:
        raise opt.Invalid('joint schema')
    if not managed and not all(
            isinstance(obj[k],str) and obj[k].strip() for k in ('mechanism','preserve')):
        raise opt.Invalid('joint schema')
    patch=dict(edits=obj['edits'])
    markers=set(re.findall(r'Alias[A-Za-z0-9_]+|d_[a-f0-9]{20}|\$\d+',user))|{x['case'] for x in examples}
    blocked=tuple(forbidden)+tuple(markers)
    details={}
    if managed:
        gaps=prompts.coverage(obj,examples)
        missing=[x for x in examples if x['label']=='ERROR' and x['case'] in gaps]
        details['initial_missing_errors']=[x['case'] for x in missing]
        details['supplement_used']=False
        if not isinstance(obj['edits'],list):
            raise opt.Invalid('edit list required')
        cand=prompts.apply_edits(engine,parent,obj['edits'],blocked) if obj['edits'] else None
        if missing and allow_supplement:
            follow_system,follow_user,follow_size=build_request(
                engine,parent,missing,history,meta,draft=obj['edits'])
            binding=dict(mode='joint-supplement',batch=n,first_response=digest(obj))
            lock(root/f'joint-supplement-input-{n}.json',dict(
                parent=parent.sha,missing=details['initial_missing_errors'],binding=binding,
                request=digest([follow_system,follow_user]),size=follow_size))
            guard()
            extra=engine.ask(port,'reflection',follow_system,follow_user)
            details['supplement_used']=True
            lock(root/f'joint-supplement-output-{n}.json',dict(response=digest(extra)))
            if not isinstance(extra,dict) or not isinstance(extra.get('mechanism'),dict) or not isinstance(extra.get('edits',[]),list):
                raise opt.Invalid('supplement schema')
            merged=dict(obj['mechanism']) if isinstance(obj['mechanism'],dict) else {}
            for token in details['initial_missing_errors']:
                merged[token]=extra['mechanism'].get(token)
            edits=list(obj['edits'])
            for edit in extra.get('edits',[]):
                if edit not in edits:edits.append(edit)
            obj=dict(obj,mechanism=merged,edits=edits)
            patch=dict(edits=edits)
        details['unlinked_cases']=prompts.coverage(obj,examples)
        if any(k in details['unlinked_cases'] for k in details['initial_missing_errors']):
            lock(root/f'joint-output-{n}.json',dict(analysis=obj,policy=None,**details))
            raise opt.Invalid('missing negative analysis')
        if not obj['edits']:
            lock(root/f'joint-output-{n}.json',dict(analysis=obj,policy=None,**details))
            raise opt.Invalid('no justified edit')
        if details['supplement_used']:
            cand=prompts.apply_edits(engine,parent,obj['edits'],blocked)
    else:
        cand,_=engine.patch(parent,patch,parent.sha,forbidden=blocked,first_round=not parent.zone.strip())
    lock(root/f'joint-output-{n}.json',dict(analysis=obj,policy=cand.sha,**details))
    return cand,patch
