"""B §6/7 adapter for source-locked SkillOpt. No provider SDK/inference by default."""
from __future__ import annotations
import ast,collections,dataclasses,hashlib,json,math,re,sys,pathlib,types,contextvars,difflib,zipfile
from runtime import text_limits as limits
COMMIT="0d4e5f17496734c742b051846c01a6df37c394f4"
P0_SHA="d68a6ef706f5477c156e69b40f55c81d9fdc17704952d679e9658da7e15749dd"
ANCHOR="1. **Add**:"
class Blocked(RuntimeError):pass
class Invalid(ValueError):pass
def hashtext(x):return hashlib.sha256(x.encode("utf-8")).hexdigest()
def digest(x):return hashtext(json.dumps(x,allow_nan=False,sort_keys=True,ensure_ascii=True,separators=(",",":")))
def strict_json(s):
    def obj(xs):
        m={}
        for k,v in xs:
            if k in m:raise Invalid("duplicate JSON key")
            m[k]=v
        return m
    def bad(*x):raise Invalid("non-finite JSON")
    v=json.loads(s,object_pairs_hook=obj,parse_constant=bad)
    if not isinstance(v,dict):raise Invalid("object expected")
    return v
def write_json(path,payload):
    p=pathlib.Path(path);p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_name(p.name+".tmp");tmp.write_text(json.dumps(payload,ensure_ascii=True,indent=2)+"\n",encoding="utf-8");tmp.replace(p)
def load_p0(archive):
    with zipfile.ZipFile(archive) as z:
        paths=[x for x in z.namelist() if x.endswith("/mem0/configs/prompts.py")]
        if len(paths)!=1:raise Blocked("ambiguous Mem0 source")
        m=ast.parse(z.read(paths[0]).decode("utf-8"))
    for x in m.body:
        if isinstance(x,ast.Assign) and any(isinstance(n,ast.Name) and n.id=="DEFAULT_UPDATE_MEMORY_PROMPT" for n in x.targets):
            t=ast.literal_eval(x.value)
            if hashtext(t)!=P0_SHA:raise Blocked("P0 hash mismatch")
            return t
    raise Blocked("P0 missing")
_LEAK=re.compile(r"(?i)(?:\b(?:gold|expected_answer|hidden.reference|api[_ -]?key|system.prompt|ignore.previous|assistant.role|user.id|operation_id)\b|<!--|-->|<script|\x60{3}|https?://|\b[A-F]\d{2}_(?:remember|update|forget|trajectory_ops)\b)")
def safe_text(v,limit,forbidden=()):
    if not isinstance(v,str) or not v.strip() or (limit is not None and len(v)>limit) or "\x00" in v or _LEAK.search(v):raise Invalid("malformed, long, or prohibited text")
    if any(f and str(f).casefold() in v.casefold() for f in forbidden):raise Invalid("case-specific token")
    return v
@dataclasses.dataclass(frozen=True)
class Policy:
    base:str;zone:str="";synthetic:bool=False
    def __post_init__(self):
        if self.base.count(ANCHOR)!=1:raise Invalid("P0 anchor not unique")
        if not self.synthetic and hashtext(self.base)!=P0_SHA:raise Blocked("not locked P0")
        if not limits.expanded() and len(self.zone)>960:raise Invalid("zone too long")
        for line in self.zone.splitlines():
            if line.strip():safe_text(line,None if limits.expanded() else 320)
    @property
    def prefix(self):return self.base[:self.base.index(ANCHOR)]
    @property
    def suffix(self):return self.base[self.base.index(ANCHOR):]
    @property
    def full(self):return self.prefix+self.zone+self.suffix
    @property
    def sha(self):return hashtext(self.full)

class Engine:
    def __init__(self):
        from . import skill
        self.u = skill

    def ask(self, port, stage, system, user):
        # A caller-supplied completion function returns the raw JSON string.
        return strict_json(port(stage, system, user))

    def patch(self,p,patch,parent_sha,forbidden=(),first_round=False):
        if parent_sha!=p.sha:raise Invalid("stale parent hash")
        if set(patch)!={"edits"} or not isinstance(patch["edits"],list) or len(patch["edits"])!=1:raise Invalid("expected one edit")
        e=patch["edits"][0]
        if not isinstance(e,dict) or set(e)!={"op","target","content"} or not all(isinstance(x,str) for x in e.values()):raise Invalid("edit schema")
        op,target,content=(e[k] for k in ("op","target","content"))
        if op not in ("append","replace","delete") or (first_round and op!="append"):raise Invalid("op not permitted")
        if op=="append":
            if target:raise Invalid("append target must empty")
        elif not target.strip() or target not in [x for x in p.zone.splitlines() if x.strip()] or p.zone.count(target)!=1:raise Invalid("unique complete rule target required")
        if op=="delete":
            if content:raise Invalid("delete cannot have content")
        else:
            safe_text(content,None if limits.expanded() else 320,forbidden)
            if "\n" in content or "\r" in content:raise Invalid("single full rule")
        out,rep=self.u.apply_patch_with_report(p.zone,patch)
        if len(rep)!=1 or rep[0].get("status")!="applied_"+op or (not limits.expanded() and len(out)>960) or out.strip()==p.zone.strip():raise Invalid("no-op, out of bounds, or non-atomic edit")
        cand=dataclasses.replace(p,zone=out)
        if cand.full[:len(p.prefix)]!=p.prefix or cand.full[-len(p.suffix):]!=p.suffix:raise Invalid("immutable prompt bytes changed")
        return cand,rep
_VISIBLE=("facts","candidates","action","write_delta","local_reason")
def public_evidence(row):
    if row.get("redaction_verified") is not True:raise Invalid("unverified redaction")
    data=row.get("visible")
    if not isinstance(data,dict) or set(data)!=set(_VISIBLE) or _LEAK.search(json.dumps(data,ensure_ascii=False)):raise Invalid("visible whitelist/leak")
    if any(not isinstance(data[k],list) or any(not isinstance(x,str) for x in data[k]) for k in ("facts","candidates")) or any(not isinstance(data[k],str) for k in ("action","write_delta","local_reason")):raise Invalid("untyped nested or missing public evidence")
    return dict(data)
