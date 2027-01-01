"""Public-prefix windows and durable event journal; no memory mutation implementation."""
from __future__ import annotations
from pathlib import Path
from dataclasses import dataclass
import copy,json,os,re,sqlite3,uuid
from contextlib import contextmanager
from .gateway import canonical,digest,atomic,utc,GatewayBlocked
PUBLIC_FIELDS={'dialogue_id','segment','turn','role','content'}
def ensure_public(event):
 if not isinstance(event,dict) or set(event)!=PUBLIC_FIELDS:raise ValueError('public event keys must be exact allowlist')
 if not isinstance(event['dialogue_id'],str) or not event['dialogue_id'] or len(event['dialogue_id'])>160:raise ValueError('bad anonymous dialogue id')
 if type(event['segment'])!=int or type(event['turn'])!=int or event['segment']<1 or event['turn']<1:raise ValueError('bad source coordinates')
 if event['role'] not in ('user','assistant') or not isinstance(event['content'],str):raise ValueError('bad role/content')
 return dict(event)
@dataclass(frozen=True)
class EventWindow:
 dialogue_id:str
 segment:int
 turn:int
 messages:tuple
 source_prefix_hash:str
 @property
 def location(self):return f'{self.segment}:{self.turn}'
 def validate(self):
  if not isinstance(self.source_prefix_hash,str) or not re.fullmatch(r'[0-9a-f]{64}',self.source_prefix_hash):raise ValueError('unbound source prefix')
  if not isinstance(self.messages,(tuple,list)) or not self.messages or any(not isinstance(m,dict) or set(m)!={'role','content'} or not isinstance(m['content'],str) for m in self.messages):raise ValueError('nonpublic window')
  if [m['role'] for m in self.messages] not in (['user'],['assistant','user']):raise ValueError('noncausal role window')
  ensure_public(dict(dialogue_id=self.dialogue_id,segment=self.segment,turn=self.turn,**self.messages[-1]));return self
 def as_messages(self):self.validate();return [dict(m) for m in self.messages]
def public_windows(events):
 """Yield once for each actual user turn. Adjacent assistant only, including across segments."""
 previous=None;seen_pos=None;dialogue_id=None;prefix=[]
 for e0 in events:
  e=ensure_public(e0);pos=(e['segment'],e['turn'])
  if dialogue_id is None:dialogue_id=e['dialogue_id']
  if dialogue_id!=e['dialogue_id']:raise ValueError('mixed dialogue: run separately')
  if seen_pos is not None and pos<=seen_pos:raise ValueError('duplicate/out-of-order raw position')
  seen_pos=pos;prefix.append(e)
  if e['role']=='user':
   msgs=([{'role':'assistant','content':previous['content']}] if previous and previous['role']=='assistant' else [])+[{'role':'user','content':e['content']}]
   yield EventWindow(dialogue_id,e['segment'],e['turn'],tuple(msgs),digest(prefix))
  previous=e
class RecoveryRequired(RuntimeError):pass
@dataclass(frozen=True)
class RecoveryPlan:
 action:str
 committed:tuple
 dirty:tuple
 reason:str
class EventJournal:
 """Transaction log, independently durable snapshots. A dirty native DB is NEVER continued.
 The actual database replay must use NativeRuntime with original source/requests, not these metadata.
 """
 def __init__(self,root:Path,scope:dict):
  required={'run_id','arm','policy_hash','replicate','dialogue'}
  if set(scope)!=required or any(v is None for v in scope.values()):raise ValueError('invalid execution scope')
  self.scope=copy.deepcopy(scope);self.root=Path(root)/digest(scope);self.root.mkdir(parents=True,exist_ok=True)
  self.path=self.root/'events.sqlite3';p=self.root/'scope.lock.json'
  if p.exists() and p.read_bytes()!=canonical(scope):raise RecoveryRequired('scope mismatch')
  if not p.exists():atomic(p,canonical(scope))
  with self.tx() as c:
   c.execute('create table if not exists event(id text primary key, seq integer not null unique, segment integer not null, turn integer not null, prefix_hash text not null, messages_hash text not null, status text not null, before_hash text, snapshot_ref text, snapshot_hash text, score_ref text)')
   c.execute('create table if not exists history(seq integer primary key autoincrement,event_id text not null,stage text not null,payload text not null)')
 @contextmanager
 def tx(self):
  c=sqlite3.connect(self.path,timeout=10,isolation_level=None);c.row_factory=sqlite3.Row
  try:c.execute('begin immediate');yield c;c.execute('commit')
  except BaseException:c.rollback();raise
  finally:c.close()
 def _record(self,c,eid,stage,payload):
  row={'timestamp':utc(),'event_id':eid,'stage':stage,'scope':self.scope,'payload':payload}
  c.execute('insert into history(event_id,stage,payload) values(?,?,?)',(eid,stage,canonical(row).decode()))
  # sqlite is source of truth; JSONL is an auditable mirror.
  with (self.root/'events.jsonl').open('ab') as f:f.write(canonical(row)+b'\n');f.flush();os.fsync(f.fileno())
 def _id(self,w:EventWindow):
  if w.dialogue_id!=self.scope['dialogue']:raise ValueError('dialogue identity differs')
  return digest({'scope':self.scope,'segment':w.segment,'turn':w.turn})
 def prepare(self,w:EventWindow,before_hash:str):
  eid=self._id(w)
  with self.tx() as c:
   old=c.execute('select * from event where id=?',(eid,)).fetchone()
   if old:
    if old['prefix_hash']!=w.source_prefix_hash or old['messages_hash']!=digest(w.as_messages()):raise RecoveryRequired('source prefix changed')
    if old['status'] in ('committed','scored'):return eid,old['status']
    raise RecoveryRequired('dirty event; isolate and rebuild, never rerun against partial memory')
   row=c.execute('select seq,segment,turn,status from event order by seq desc limit 1').fetchone()
   if row and row['status'] not in ('committed','scored'):raise RecoveryRequired('previous event not committed')
   if row and (w.segment,w.turn)<=(row['segment'],row['turn']):raise ValueError('nonmonotonic event')
   seq=row['seq']+1 if row else 0
   c.execute("insert into event values(?,?,?,?,?,?,'prepared',?,null,null,null)",(eid,seq,w.segment,w.turn,w.source_prefix_hash,digest(w.as_messages()),before_hash))
   self._record(c,eid,'prepared',{'before_hash':before_hash,'segment':w.segment,'turn':w.turn,'messages_hash':digest(w.as_messages())})
  return eid,'prepared'
 def response_saved(self,eid,response_ref:str,response_hash:str,stage:str):
  if not isinstance(response_hash,str) or not response_hash:raise ValueError('missing evidence')
  with self.tx() as c:
   row=c.execute('select status from event where id=?',(eid,)).fetchone()
   if not row or row['status'] not in ('prepared','response_saved','applying'):raise RecoveryRequired('response outside mutable event')
   if row['status']=='prepared':c.execute("update event set status='response_saved' where id=?",(eid,))
   self._record(c,eid,'response_saved',{'model_stage':stage,'response_ref':response_ref,'response_sha256':response_hash})
 def applying(self,eid):
  with self.tx() as c:
   cur=c.execute("update event set status='applying' where id=? and status='response_saved'",(eid,))
   if cur.rowcount!=1:raise RecoveryRequired('response not durably recorded before application')
   self._record(c,eid,'applying',{})
 def action_observed(self,eid,name,args,outcome):
  with self.tx() as c:
   row=c.execute('select status from event where id=?',(eid,)).fetchone()
   if not row or row['status']!='applying':raise RecoveryRequired('write boundary without applying journal state')
   self._record(c,eid,'action_observed',{'name':name,'args':args,'outcome':outcome})
 def commit(self,eid,snapshot):
  if not isinstance(snapshot,dict) or not isinstance(snapshot.get('complete'),bool):raise ValueError('snapshot requires explicit completeness')
  v=canonical(snapshot);h=digest(snapshot);path=self.root/'snapshots'/(eid+'.json')
  with self.tx() as c:
   row=c.execute('select * from event where id=?',(eid,)).fetchone()
   if not row or row['status'] not in ('response_saved','applying'):raise RecoveryRequired('must commit exactly once after durable response; dirty state cannot be overwritten')
   atomic(path,v)
   c.execute("update event set status='committed',snapshot_ref=?,snapshot_hash=? where id=?",(str(path.relative_to(self.root)),h,eid))
   self._record(c,eid,'committed',{'snapshot_hash':h,'snapshot_ref':str(path.relative_to(self.root)),'complete':snapshot['complete']})
 def score(self,eid,score):
  p=self.root/'scores'/(eid+'.json')
  with self.tx() as c:
   row=c.execute('select status,snapshot_hash from event where id=?',(eid,)).fetchone()
   if not row or row['status']!='committed':raise RecoveryRequired('only committed unscored event can be scored')
   atomic(p,canonical(score));c.execute("update event set status='scored',score_ref=? where id=?",(str(p.relative_to(self.root)),eid))
   self._record(c,eid,'scored',{'score_ref':str(p.relative_to(self.root)),'score_hash':digest(score)})
 def rows(self):
  with self.tx() as c:return [dict(r) for r in c.execute('select * from event order by seq')]
 def recovery_plan(self):
  rows=self.rows();done=[];dirty=[]
  for r in rows:
   if r['status'] in ('committed','scored'):
    p=self.root/r['snapshot_ref']
    if not p.is_file() or digest(json.loads(p.read_bytes()))!=r['snapshot_hash']:raise RecoveryRequired('missing/corrupt committed snapshot')
    if r['status']=='scored':
     score_path=self.root/r['score_ref']
     if not score_path.is_file():raise RecoveryRequired('missing committed score')
     with self.tx() as c:
      h=c.execute("select payload from history where event_id=? and stage='scored' order by seq desc limit 1",(r['id'],)).fetchone()
     if h is None or digest(json.loads(score_path.read_bytes()))!=json.loads(h['payload'])['payload']['score_hash']:raise RecoveryRequired('score integrity mismatch')
    done.append(r)
   else:dirty.append(r)
  if dirty:return RecoveryPlan('quarantine_and_rebuild',tuple(done),tuple(dirty),'replay exact archived responses into a fresh isolated database; no blind rerun on dirty copy')
  if any(r['status']=='committed' for r in done):return RecoveryPlan('score_only',tuple(done),(),'verify existing complete DB/archived snapshot then score without model or write rerun')
  return RecoveryPlan('verify_clean_or_resume',tuple(done),(),'verify database digest and source before continuing')
 def read_snapshot(self,eid):
  with self.tx() as c:
   r=c.execute('select snapshot_ref,snapshot_hash from event where id=?',(eid,)).fetchone()
   if not r or not r['snapshot_ref']:raise RecoveryRequired('not committed')
   x=json.loads((self.root/r['snapshot_ref']).read_bytes())
   if digest(x)!=r['snapshot_hash']:raise RecoveryRequired('snapshot hash mismatch')
   return x
