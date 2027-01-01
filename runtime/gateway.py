"""Offline-only model boundary, cache, and durable reservations (stdlib).
No network transport. API/local-real are explicitly blocked, including for zero-price API aliases.
"""
from __future__ import annotations
from dataclasses import dataclass,field
from pathlib import Path
from contextlib import contextmanager
import hashlib,json,sqlite3,time,uuid,os,datetime,math,ast
from typing import Any
from pydantic import BaseModel
CAPS={'extract':(8192,768),'manager':(16384,2048),'qa':(8192,512),'reflect':(16384,1536),'edit':(8192,1024),'meta':(24576,1536),'embed':(2048,0)}
from . import text_limits as limits
def stage_caps(stage):
 return limits.envelope(stage,CAPS[stage])

REQUIRED_KEY={
'extract':{'dialogue','event','window_rule','date','source_prefix_hash','template_hash','response_format'},
'manager':{'dialogue','event','policy_hash','facts_hash','state_hash','index_hash','search_config','candidates','id_map'},
'qa':{'policy_hash','question_version','as_of','snapshot_hash','retrieval','template_hash'},
'reflect':{'round','parent_policy','meta_hash','template_hash','ordered_evidence_hash','sample_rule','reject_summary'},
'edit':{'round','parent_policy','meta_hash','template_hash','ordered_evidence_hash','sample_rule','reject_summary'},
'meta':{'round','old_meta_hash','prev_policy','curr_policy','template_hash','pair_manifest_hash','paired_trajectories_hash'},
'embed':{'purpose','dimension','normalization','preprocessing'}}
REQUIRED_MODEL={'provider','endpoint_id','model_revision','tokenizer_revision','decoding','implementation','template_version'}
DEFAULT_MODELS={r:{'provider':'fixture','endpoint_id':'offline','model_revision':'HAND-FIXTURE-'+r,'tokenizer_revision':'none','decoding':{'temperature':0,'top_p':1,'n':1,'tools':False,'thinking':False},'implementation':'runtime-v1','template_version':'fixture-only'} for r in ('E','F','V')}
REPLAY_NAMES={'fixture','local-real','api'}
class GatewayBlocked(RuntimeError): pass
class FixtureMiss(GatewayBlocked): pass
class BudgetBlocked(GatewayBlocked): pass
# Canonical serialization and fingerprint from ReMe (Apache-2.0).
# Extracted from models.py. See licenses/ReMe-LICENSE.
def canonical_json_bytes(value: Any) -> bytes:
    """Encode normalized values deterministically."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()

def fingerprint(value: Any) -> str:
    """Hash canonical content."""
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()

canonical = canonical_json_bytes
digest = fingerprint
def bytes_sha(x):return hashlib.sha256(x).hexdigest()
def atomic(path,data):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
 t=path.with_name(path.name+'.tmp-'+uuid.uuid4().hex)
 with t.open('xb') as f:
  f.write(data);f.flush();os.fsync(f.fileno())
 os.replace(t,path)
def utc():return datetime.datetime.now(datetime.timezone.utc).isoformat()
@dataclass(frozen=True)
class Reply:
 raw:object
 usage:dict|None=None
 request_id:str|None=None
 response_hash:str|None=None
 response_ref:str|None=None
 hit_type:str='fixture'
 billing_status:str='offline_fixture'
 latency_ms:float|None=None
 @property
 def text(self):
  if not isinstance(self.raw,str):raise GatewayBlocked('text response must be a string')
  return self.raw
@dataclass
class GatewayConfig:
 root:Path
 mode:str='fixture'
 model_config:dict=field(default_factory=lambda:json.loads(canonical(DEFAULT_MODELS)))
 replay_namespace:str|None=None
 replicate:int=0
 seed:int=20261228
 max_cost_microcny:int=0
 max_attempts:int=200000
 max_reserved_tokens:int=10**9
 max_wall_seconds:int=4*60*60
 fixture_dir:Path|None=None
 replay_dir:Path|None=None
class BudgetLedger:
 """Transactions serialize reservations across threads/processes; unknown keeps full reservation."""
 def __init__(self,path:Path,max_cost:int,max_tokens:int,max_attempts:int):
  self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
  self.lock={'cost':int(max_cost),'tokens':int(max_tokens),'attempts':int(max_attempts)}
  if min(self.lock.values())<0:raise ValueError('negative budget')
  with self.tx() as c:
   c.execute('create table if not exists limits(id integer primary key check(id=1), payload text not null)')
   c.execute('create table if not exists reservations(id text primary key, cost integer not null, tokens integer not null, status text not null, actual_cost integer, actual_tokens integer)')
   row=c.execute('select payload from limits where id=1').fetchone();v=canonical(self.lock).decode()
   if row is None:c.execute('insert into limits values(1,?)',(v,))
   elif row[0]!=v:raise BudgetBlocked('budget lock changed; create a new run')
 @contextmanager
 def tx(self):
  c=sqlite3.connect(self.path,timeout=10,isolation_level=None)
  try:
   c.execute('begin immediate');yield c;c.execute('commit')
  except BaseException:
   c.rollback();raise
  finally:c.close()
 def begin(self,id,cost,tokens,*,exclusive=False):
  if type(cost)!=int or type(tokens)!=int or min(cost,tokens)<0:raise ValueError('unknown or invalid reservation')
  with self.tx() as c:
   if exclusive and c.execute("select count(*) from reservations where status in ('reserved','unknown')").fetchone()[0]:raise BudgetBlocked("unsettled dispatch; reconcile before retry")
   if exclusive and c.execute("select count(*) from reservations where status='settled' and (actual_cost>cost or actual_tokens>tokens)").fetchone()[0]:raise BudgetBlocked("prior usage exceeded bound; stop run")
   if c.execute("select 1 from reservations where id=?",(id,)).fetchone():raise BudgetBlocked("duplicate reservation; inspect previous response and ledger")
   count,total_cost,total_tok=c.execute("select count(*), coalesce(sum(case when status='settled' then actual_cost else cost end),0),coalesce(sum(case when status='settled' then actual_tokens else tokens end),0) from reservations").fetchone()
   # an unknown usage/bill is never reset to zero and always stays reserved.
   if count+1>self.lock['attempts'] or total_cost+cost>self.lock['cost'] or total_tok+tokens>self.lock['tokens']:raise BudgetBlocked('hard budget preemption')
   c.execute("insert into reservations values(?,?,?,'reserved',null,null)",(id,cost,tokens))
 def settle(self,id,cost,tokens):
  if cost is None or tokens is None:self.unknown(id);return
  if type(cost)!=int or type(tokens)!=int or min(cost,tokens)<0:raise ValueError('bad settlement')
  with self.tx() as c:
   r=c.execute('select cost,tokens,status from reservations where id=?',(id,)).fetchone()
   if not r or r[2] not in ('reserved','unknown'):raise BudgetBlocked('not unsettled')
   if cost>r[0] or tokens>r[1]:
    # Unexpected actual > reservation; persist actual so subsequent sends cannot proceed.
    c.execute("update reservations set status='settled',actual_cost=?,actual_tokens=? where id=?",(cost,tokens,id))
    exceeded=True
   else:
    exceeded=False;c.execute("update reservations set status='settled',actual_cost=?,actual_tokens=? where id=?",(cost,tokens,id))
  if exceeded:raise BudgetBlocked('actual exceeds reserved bound; stop')
 def unknown(self,id):
  with self.tx() as c:
   cur=c.execute("update reservations set status='unknown' where id=? and status='reserved'",(id,))
   if cur.rowcount!=1:raise BudgetBlocked('unexpected unknown billing transition')
 def report(self):
  with self.tx() as c:
   rows=c.execute('select id,cost,tokens,status,actual_cost,actual_tokens from reservations order by rowid').fetchall()
  return [dict(zip(['id','reserved_microcny','reserved_tokens','billing_status','actual_microcny','actual_tokens'],r)) for r in rows]
class Gateway:
 def __init__(self,config:GatewayConfig,*,_allow_api=False):
  self.cfg=config;self.root=Path(config.root);self.root.mkdir(parents=True,exist_ok=True)
  if config.mode not in ('fixture','replay','local-real','api'):raise GatewayBlocked('invalid mode')
  if config.mode=='replay' and config.replay_namespace not in REPLAY_NAMES:raise GatewayBlocked('replay needs original explicit namespace')
  if config.mode=='replay' and config.replay_dir is None:raise GatewayBlocked('missing sealed recording directory')
  if config.mode=='local-real' or (config.mode=='api' and not _allow_api):raise GatewayBlocked('all real transports intentionally disabled pending separate authorization and native/model verification')
  self.budget=BudgetLedger(self.root/'ledger.sqlite3',config.max_cost_microcny,config.max_reserved_tokens,config.max_attempts)
  self.fixtures=Path(config.fixture_dir or self.root/'fixtures')
  self.replay_manifest=None;self.replay_manifest_sha=None
  if config.mode=='replay':
   manifest=Path(config.replay_dir)/'manifest.json'
   if not manifest.is_file():raise GatewayBlocked('sealed replay manifest missing')
   blob=manifest.read_bytes();self.replay_manifest_sha=bytes_sha(blob);self.replay_manifest=json.loads(blob)
   if not isinstance(self.replay_manifest,dict):raise GatewayBlocked('invalid replay manifest')
  self.start=time.monotonic();self.record_lock=self.root/'ledger.sqlite3'
  spec={'mode':config.mode,'replay_namespace':config.replay_namespace,'model_config':config.model_config,'seed':config.seed,'replicate':config.replicate,'limits':self.budget.lock,'wall_seconds':config.max_wall_seconds,'replay_manifest_sha256':self.replay_manifest_sha}
  lp=self.root/'gateway.lock.json';v=canonical(spec)
  if lp.exists() and lp.read_bytes()!=v:raise GatewayBlocked('gateway lock mismatch')
  if not lp.exists():atomic(lp,v)
 def _namespace(self):
  return self.cfg.replay_namespace if self.cfg.mode=='replay' else self.cfg.mode
 def _role(self,stage):return 'V' if stage=='embed' else ('F' if stage in ('reflect','edit','meta') else 'E')
 def key_material(self,stage,request,context):
  if stage not in CAPS:raise GatewayBlocked('unrecognized stage')
  if set(context)-{'key','audit','replicate','seed'}:raise GatewayBlocked('unsupported context fields')
  key=context.get('key')
  if not isinstance(key,dict) or set(key)!=REQUIRED_KEY[stage]:raise GatewayBlocked(f'{stage} context key contract mismatch; expect {sorted(REQUIRED_KEY[stage])}')
  model=self.cfg.model_config.get(self._role(stage))
  if not isinstance(model,dict) or not REQUIRED_MODEL<=set(model):raise GatewayBlocked('model lock incomplete')
  if set(model)-REQUIRED_MODEL:raise GatewayBlocked('unrecognized model key; avoid credentials in cache')
  if not isinstance(request,dict):raise GatewayBlocked('request must be dict')
  allowed={'text'} if stage=='embed' else {'messages','max_output_tokens','response_format'}
  if set(request)!=allowed and not (stage!='embed' and set(request)=={'messages','max_output_tokens'}):raise GatewayBlocked('unexpected model request fields')
  if stage=='embed':
   if not isinstance(request['text'],str) or not request['text']:raise GatewayBlocked('empty embedding request')
  else:
   msgs=request['messages'];assert isinstance(msgs,list)
   if not msgs or any(not isinstance(m,dict) or set(m)!={'role','content'} or m['role'] not in ('system','user','assistant') or not isinstance(m['content'],str) for m in msgs):raise GatewayBlocked('invalid role/content message list')
   cap=request['max_output_tokens']
   if type(cap)!=int or not 0<cap<=stage_caps(stage)[1]:raise BudgetBlocked('output cap exceeds locked stage limit')
  # Fixture size check only; real dispatch needs exact tokenizer and verified rates.
  approx=limits.input_bytes(request)
  if approx>stage_caps(stage)[0]:raise BudgetBlocked('conservative offline input-envelope limit exceeded')
  return {'schema':'B.gateway.v1','stage':stage,'backend_namespace':self._namespace(),'model':model,'seed':context.get('seed',self.cfg.seed),'replicate':context.get('replicate',self.cfg.replicate),'context':key,'request':request}
 def compute_key(self,stage,request,context):return digest(self.key_material(stage,request,context))
 def install_fixture(self,stage,request,context,raw,usage=None,*,fixture_error=None):
  """Explicit test authoring tool. No dynamic response based on gold or on runtime state."""
  if self.cfg.mode!='fixture':raise GatewayBlocked('cannot alter replay records')
  mat=self.key_material(stage,request,context);k=digest(mat)
  r={'namespace':'fixture','key_material':mat,'key':k,'raw':raw,'usage':usage,'response_sha256':digest(raw),'fixture_error':fixture_error}
  p=self.fixtures/(k+'.json')
  if p.exists():
   if p.read_bytes()!=canonical(r):raise GatewayBlocked('fixture conflict')
  else:atomic(p,canonical(r))
  return k
 def _log(self,row):
  # SQLite serializes the append across real Python threads and separate processes.
  with self.budget.tx():
   with (self.root/'calls.jsonl').open('ab') as f:f.write(canonical(row)+b'\n');f.flush();os.fsync(f.fileno())
 def _stage_usage(self,raw_usage):
  if raw_usage is None:return {'input_tokens':None,'provider_cached_tokens':None,'output_tokens':None,'reasoning_tokens':None}
  if not isinstance(raw_usage,dict):raise GatewayBlocked('invalid usage schema')
  out={}
  for k in ('input_tokens','provider_cached_tokens','output_tokens','reasoning_tokens'):
   v=raw_usage.get(k)
   if v is not None and (type(v)!=int or v<0):raise GatewayBlocked('invalid usage')
   out[k]=v
  return out
 def call(self,stage,request,context):
  if time.monotonic()-self.start>self.cfg.max_wall_seconds:raise BudgetBlocked('wall deadline')
  mat=self.key_material(stage,request,context);k=digest(mat);audit=context.get('audit',{})
  if not isinstance(audit,dict):raise GatewayBlocked('invalid audit context')
  allowed_audit={'run_id','arm','round','dialogue','event_or_pair','policy_hash','meta_hash','replicate'}
  if set(audit)-allowed_audit:raise GatewayBlocked('unexpected/secret audit fields')
  cid=uuid.uuid4().hex;logical={'call_id':cid,'stage':stage,'cache_key':k,'request_hash':digest(request),'kind':'logical','backend':self.cfg.mode,'started_at':utc(),'replicate':context.get('replicate',self.cfg.replicate),**audit}
  reqpath=self.root/'requests'/(cid+'.json');atomic(reqpath,canonical(mat));logical['request_ref']=str(reqpath.relative_to(self.root));self._log(logical)
  fixt=self.fixtures if self.cfg.mode=='fixture' else Path(self.cfg.replay_dir)
  record=fixt/(k+'.json')
  start=time.monotonic();aid=cid+':0'
  base={'kind':'attempt','call_id':cid,'attempt':0,'parent_id':cid,'stage':stage,'backend':self.cfg.mode,'model_revision':mat['model']['model_revision'],'cache_key':k,'started_at':utc(),'provider_request_id':None,'http_status':None,'finish_reason':None,'parse_status':None,'error':None,'retry_after':None,'reserved_microcny':0,'actual_microcny':0,'currency':'CNY','billing_status':'offline_no_external_request','vector_items':1 if stage=='embed' else None,**audit}
  # Cache/fixture reads do not incur request or token billing. Each local attempt still consumes the attempt cap.
  try:self.budget.begin(aid,0,0)
  except BudgetBlocked as exc:
   self._log({**base,**self._stage_usage(None),'finished_at':utc(),'hit_type':'budget_blocked','error':str(exc),'parse_status':'not_dispatched'})
   raise
  try:
   if not record.is_file():raise FixtureMiss(f'{self.cfg.mode}: exact pre-recorded key missing ({k})')
   blob=record.read_bytes()
   if self.cfg.mode=='replay':
    m=self.replay_manifest.get(k)
    if not isinstance(m,dict) or m.get('record_sha256')!=bytes_sha(blob) or m.get('namespace')!=self._namespace():raise GatewayBlocked('sealed replay record hash/namespace mismatch')
   r=json.loads(blob)
   if r.get('namespace')!=self._namespace() or r.get('key')!=k or canonical(r.get('key_material'))!=canonical(mat) or digest(r.get('raw'))!=r.get('response_sha256'):raise GatewayBlocked('record integrity or namespace mismatch')
   if r.get('fixture_error'):
    problem=r['fixture_error']
    if isinstance(problem,dict):
     base['http_status']=problem.get('status');base['retry_after']=problem.get('retry_after')
     base['retry_eligible_future_transport_only']=retry_decision(http_status=base['http_status'],attempt=0,known_not_sent=problem.get('known_not_sent',False),billing_unknown=problem.get('billing_unknown',False),remaining_seconds=max(0,self.cfg.max_wall_seconds-(time.monotonic()-self.start)),retry_after=base['retry_after'])
    raise GatewayBlocked('scripted transport error; offline gateway never retries: '+str(problem))
   raw=r['raw'];usage=self._stage_usage(r.get('usage'))
   if stage=='embed':
    n=context['key']['dimension']
    if type(n)!=int or not isinstance(raw,list) or len(raw)!=n or any(type(v) not in (int,float) or not math.isfinite(v) for v in raw):raise GatewayBlocked('embedding dimension or numeric format error')
   elif not isinstance(raw,str):raise GatewayBlocked('recorded text must be string')
   # Persist exact raw bytes + record BEFORE return to execution code.
   rp=self.root/'responses'/(cid+'.json');atomic(rp,canonical(r))
   self.budget.settle(aid,0,0);self._log({**base,**usage,'finished_at':utc(),'latency_ms':round((time.monotonic()-start)*1000,3),'hit_type':self.cfg.mode,'response_ref':str(rp.relative_to(self.root)),'response_sha256':r['response_sha256'],'parse_status':'transport_received_not_semantically_parsed'})
   return Reply(raw=raw,usage=usage,response_hash=r['response_sha256'],response_ref=str(rp.relative_to(self.root)),request_id=None,hit_type=self.cfg.mode,billing_status='offline_no_external_request',latency_ms=(time.monotonic()-start)*1000)
  except BaseException as exc:
   # Never retry on cache misses or corrupt fixtures; zero network path.
   try:self.budget.settle(aid,0,0)
   except BudgetBlocked:pass
   self._log({**base,**self._stage_usage(None),'finished_at':utc(),'latency_ms':round((time.monotonic()-start)*1000,3),'hit_type':'blocked','error':type(exc).__name__+': '+str(exc),'response_ref':None,'response_sha256':None,'parse_status':'not_received'})
   raise
 def chat_optimizer(self,system,user,*,stage,context,max_tokens=None,**kwargs):
  """SkillOpt binding adapter. Explicit stage/context from orchestrator, no hidden calls or retries."""
  if stage not in ('reflect','edit','meta'):raise GatewayBlocked('not optimizer stage')
  cap=min(stage_caps(stage)[1],max_tokens if max_tokens is not None else stage_caps(stage)[1])
  req={'messages':[{'role':'system','content':system},{'role':'user','content':user}], 'max_output_tokens':cap}
  # Upstream retry knobs are intentionally not forwarded; no transport exists here.
  r=self.call(stage,req,context);return (r.text,r.usage)

def export_recorded_responses(gateway_root:Path, destination:Path):
 """Only existing, integrity-checked raw responses are sealed; never preloaded but unconsumed fixtures."""
 root=Path(gateway_root);dest=Path(destination)
 if dest.exists():raise GatewayBlocked('recording destination already exists')
 dest.mkdir(parents=True)
 manifest={}
 for p in sorted((root/'responses').glob('*.json')):
  r=json.loads(p.read_bytes());k=r.get('key')
  if not isinstance(k,str) or len(k)!=64 or digest(r.get('key_material'))!=k or digest(r.get('raw'))!=r.get('response_sha256'):raise GatewayBlocked('response integrity failure')
  q=dest/(k+'.json');v=canonical(r)
  if q.exists():
   if q.read_bytes()!=v:raise GatewayBlocked('one key has conflicting recorded responses')
  else:atomic(q,v)
  manifest[k]={'response_sha256':r['response_sha256'],'record_sha256':bytes_sha(v),'namespace':r.get('namespace')}
 atomic(dest/'manifest.json',canonical(manifest))
 return manifest

def retry_decision(*,http_status=None,attempt=0,known_not_sent=False,billing_unknown=False,remaining_seconds=1,retry_after=None):
 """Transport-neutral preflight classification only; offline gateway never retries or sends."""
 if attempt>=1 or billing_unknown or remaining_seconds<=0:return False
 if retry_after is not None and retry_after>remaining_seconds:return False
 return bool(known_not_sent or http_status==429 or (isinstance(http_status,int) and 500<=http_status<=599))
