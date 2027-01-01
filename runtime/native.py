"""Thin instance-level instrumentation of fixed Mem0 v1.0.11. No replacement ADD/UPDATE/DELETE loop.
Requires a verified isolated Python3.11 process and installed public dependencies. No remote model path exists.
"""
from __future__ import annotations
import contextvars,importlib,importlib.metadata,importlib.util,sys,os,json,hashlib,datetime,uuid,re,copy,threading,site
from pathlib import Path
from dataclasses import dataclass
from .gateway import stage_caps,limits
from .gateway import canonical,digest,bytes_sha,atomic,CAPS,Gateway,GatewayBlocked
from .events import EventJournal,EventWindow,public_windows,RecoveryRequired
HERE=Path(__file__).resolve().parent
COMMIT='144627c4ce5bc4db6acac17cbd158065f2b27a8d'
P0_SHA='d68a6ef706f5477c156e69b40f55c81d9fdc17704952d679e9658da7e15749dd'
class NativeUnavailable(RuntimeError):pass
MANAGER_NATIVE='native-text-v1'
MANAGER_STRUCTURED='structured-memory-facts-v1'
# A public storage serialization convention ONLY. No data/ontology/validation imports, examples, case names, or answers.
# The illustrative mug attribute is arbitrary, not a catalogue of permissible attributes.
STRUCTURED_WRAPPER=r'''Storage serialization convention (fixed, independent of the operation rules above).
Keep your chosen operation, ID mapping, and the outer {"memory":[...]} response unchanged. Only for each ADD/UPDATE, the outer "text" must be a STRING containing one JSON object with exactly one key: "memory_facts". Each of its 1-32 facts has exactly "subject", "attribute", "status", "value". Use "self" for the user and another stable lower_snake_case subject only when explicit. Choose a short descriptive lower_snake_case attribute from the visible meaning; do not invent entities, use hidden labels, or change the substantive decision. Use the status appropriate to the meaning you already intend: current, historical, provisional, readable_forgotten, or tombstone. Keep an atomic literal value; a tombstone has JSON null and no readable previous value. Do not add extra prose or an extra answer. If a row holds several facts, preserve their roles and qualifiers; do not invent unsupported precision. Example of the encoding only, never copy the example unless it is actually supplied: {"memory":[{"event":"ADD","id":"0","text":"{\"memory_facts\":[{\"subject\":\"self\",\"attribute\":\"mug_material\",\"status\":\"current\",\"value\":\"ceramic\"}]}"}]}. The serialization wrapper is fixed and is not part of the editable policy.'''
def manager_wrapper(protocol):
 if protocol==MANAGER_NATIVE:return ''
 if protocol==MANAGER_STRUCTURED:return '\n\n'+STRUCTURED_WRAPPER
 raise ValueError('unknown preregistered management serialization protocol')
def manager_protocol_sha(protocol):return bytes_sha(manager_wrapper(protocol).encode('utf-8'))
def existing_id_instruction(ids):
 return ('\n\nAllowed existing row IDs for this request: '+json.dumps(list(ids),separators=(',',':'))+
         '\nUPDATE, DELETE and NONE must use an exact string ID from this list. '
         'Never invent or renumber an existing ID. If the list is empty none of these operations is possible. '
         'Only ADD may introduce a new ID.')
def illegal_existing_actions(actions,ids):
 return ['A'+str(n) for n,a in enumerate(actions,1) if isinstance(a,dict) and
         a.get('event') in ('UPDATE','DELETE','NONE') and
         (not isinstance(a.get('id'),str) or a['id'] not in ids)]
def management_messages(messages,protocol,*,existing_ids=None):
 if len(messages)!=1 or messages[0]['role']!='user':raise NativeUnavailable('unexpected native management request')
 notice='' if existing_ids is None else existing_id_instruction(existing_ids)
 return [dict(messages[0],content=messages[0]['content']+notice+manager_wrapper(protocol))]
def _valid_structured_text(raw):
 if not isinstance(raw,str):return False
 def pairs(xs):
  d={}
  for k,v in xs:
   if k in d:raise ValueError('duplicate key')
   d[k]=v
  return d
 try:
  x=json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _x:(_ for _ in ()).throw(ValueError('nonfinite')))
  if type(x)!=dict or set(x)!={'memory_facts'} or type(x['memory_facts'])!=list or not 1<=len(x['memory_facts'])<=32:return False
  for item in x['memory_facts']:
   if type(item)!=dict or set(item)!={'subject','attribute','status','value'}:return False
   if any(not isinstance(item[k],str) or not re.fullmatch(r'[a-z][a-z0-9]*(?:_[a-z0-9]+)*',item[k]) for k in ('subject','attribute')):return False
   s=item['status'];v=item['value']
   if s not in ('current','historical','provisional','readable_forgotten','tombstone'):return False
   if (s=='tombstone' and v is not None) or (s!='tombstone' and (not isinstance(v,str) or not v.strip() or (not limits.expanded() and len(v)>160) or any(ord(c)<32 or 0xD800<=ord(c)<=0xDFFF for c in v))):return False
  return True
 except (ValueError,TypeError):return False

_NETWORK_GUARD=False
_LIVE_GUARD=False
_GATEWAY_IO=contextvars.ContextVar("B_approved_gateway_io",default=False)
def guarded_gateway_call(gateway, method, *a, **kw):
 if getattr(gateway,'live',False):raise NativeUnavailable('offline replay only')
 return getattr(gateway,method)(*a,**kw)
def install_no_network_guard():
 """Install only inside a dedicated test/runtime process; it lasts for that process."""
 global _NETWORK_GUARD
 if _NETWORK_GUARD:return
 def deny(event,args):
  if event in {'socket.connect','socket.connect_ex','socket.getaddrinfo','socket.gethostbyname','socket.gethostbyaddr','socket.sendto','socket.bind','socket.sendmsg'}:
   raise NativeUnavailable('all socket/DNS/network operations prohibited in offline B')
 sys.addaudithook(deny);_NETWORK_GUARD=True
def check_vendor():
 # Mem0 v1.0.11 (Apache-2.0) is an external dependency, never bundled.
 dist=importlib.metadata.distribution('mem0ai')
 if dist.version!='1.0.11':raise NativeUnavailable('requires mem0ai 1.0.11')
 root=Path(dist.locate_file('')).resolve()
 prompts=root/'mem0/configs/prompts.py'
 if bytes_sha(prompts.read_bytes().replace(b'\r\n',b'\n'))!='05be41d3d0ea7e877fbde2875d146a15624435e32ca04949bc4f6304a9bd7cad':
  raise NativeUnavailable('unexpected Mem0 prompt source')
 return root,{}
def native_preflight(extra_site=None):
 root,_=check_vendor()
 if extra_site:
  extra=Path(extra_site).resolve()
  if not extra.is_dir():raise NativeUnavailable('isolated dependency root absent: '+str(extra))
  if str(extra) not in sys.path:sys.path.insert(0,str(extra))
 if str(root) not in sys.path:sys.path.insert(0,str(root))
 missing=[x for x in ('qdrant_client','openai','pydantic','posthog','pytz','sqlalchemy','google.protobuf') if not _has(x)]
 if sys.version_info[:2]!=(3,11):raise NativeUnavailable('spec requires Python3.11; actual '+sys.version.split()[0]+'; missing imports '+str(missing))
 try:ver=importlib.metadata.version('mem0ai')
 except importlib.metadata.PackageNotFoundError:ver=None
 if missing or ver!='1.0.11':raise NativeUnavailable(f'missing dependencies {missing}; mem0ai metadata version={ver!r}')
 return {'python':sys.version,'executable':sys.executable,'source_commit':COMMIT,'source_dir':str(root),'mem0ai_metadata':ver,'isolated_site':str(extra_site) if extra_site else None}
def _has(name):
 try:return importlib.util.find_spec(name) is not None
 except (ImportError,AttributeError,ModuleNotFoundError):return False
def load_native(mdir:Path,extra_site=None,*,live_gateway=False):
 if live_gateway:raise NativeUnavailable('offline replay only')
 install_no_network_guard()
 if extra_site is not None and os.name=='nt':
  # Reviewed pywin32.pth in this isolated target is required by native Qdrant portalocker.
  site.addsitedir(str(Path(extra_site).resolve()))
 pre=native_preflight(extra_site)
 if 'mem0' in sys.modules:
  m=sys.modules['mem0']
  if not Path(m.__file__).resolve().is_relative_to((check_vendor()[0]/'mem0').resolve()):raise NativeUnavailable('another mem0 already imported')
  if os.environ.get('MEM0_TELEMETRY')!='false':raise NativeUnavailable('mem0 imported before telemetry lock')
 else:
  mdir=Path(mdir).resolve();mdir.mkdir(parents=True,exist_ok=True)
  if mdir==Path.home().resolve()/'.mem0':raise NativeUnavailable('refuse owner default memory directory')
  # Current isolated process only; no global or system settings changed.
  os.environ['MEM0_TELEMETRY']='false';os.environ['MEM0_DIR']=str(mdir)
  m=importlib.import_module('mem0')
  if not Path(m.__file__).resolve().is_relative_to((check_vendor()[0]/'mem0').resolve()) or m.__version__!='1.0.11':raise NativeUnavailable('import path/version mismatch')
 telemetry=importlib.import_module('mem0.memory.telemetry')
 if telemetry.MEM0_TELEMETRY is not False:raise NativeUnavailable('telemetry still enabled')
 pm=importlib.import_module('mem0.configs.prompts');utils=importlib.import_module('mem0.memory.utils')
 if bytes_sha(pm.DEFAULT_UPDATE_MEMORY_PROMPT.encode('utf-8'))!=P0_SHA:raise NativeUnavailable('imported P0 differs')
 return m,pm,utils,pre
def lock_extraction_prompt(groot,pm,utils):
 path=Path(groot)/'extraction-template.lock.json';text=pm.USER_MEMORY_EXTRACTION_PROMPT
 def erase_date(v):return re.sub(r"Today's date is [0-9]{4}-[0-9]{2}-[0-9]{2}\.", "Today's date is <DATE>.",v)
 if path.exists():
  lock=json.loads(path.read_bytes())
  if lock['text_sha256']!=bytes_sha(lock['text'].encode()) or erase_date(text)!=erase_date(lock['text']):raise NativeUnavailable('extraction prompt version drift; no secret template switching')
  text=lock['text']
 else:
  date=re.search(r"Today's date is ([0-9-]+)\.",text)
  if not date:raise NativeUnavailable('cannot locate source date')
  lock={'text':text,'text_sha256':bytes_sha(text.encode()),'date':date.group(1),'source_commit':COMMIT}
  atomic(path,canonical(lock))
 # Re-bind only the locked rendered source constant (not rewriting the extraction logic).
 pm.USER_MEMORY_EXTRACTION_PROMPT=text;utils.USER_MEMORY_EXTRACTION_PROMPT=text
 return lock
def _jsonlike(value):
 if value is None or isinstance(value,(str,int,float,bool)):return value
 if isinstance(value,(list,tuple)):return [_jsonlike(v) for v in value]
 if isinstance(value,dict):return {str(k):_jsonlike(v) for k,v in value.items()}
 if hasattr(value,'model_dump'):return _jsonlike(value.model_dump())
 if hasattr(value,'tolist'):return _jsonlike(value.tolist())
 return str(value)
def inspect_response(stage,text,utils):
 """Observe same raw extraction parse as upstream; never substitute a value into native logic."""
 issues=[];normalized=None;parsed=None
 if not isinstance(text,str):return {'parse_status':'nonstring','issues':['nonstring'],'facts':None,'actions':None}
 clean=utils.remove_code_blocks(text)
 if not clean.strip():return {'parse_status':'empty_string_not_valid_empty','issues':['empty_string'],'facts':None,'actions':None}
 mode='direct_json'
 try:parsed=json.loads(clean,strict=False)
 except json.JSONDecodeError:
  try:parsed=json.loads(utils.extract_json(text),strict=False);mode='fallback_json'
  except Exception:return {'parse_status':'invalid_json','issues':['invalid_json'],'facts':None,'actions':None}
 field='facts' if stage=='extract' else 'memory'
 if not isinstance(parsed,dict) or field not in parsed:return {'parse_status':'missing_field','issues':['missing_'+field],'facts':None,'actions':None}
 value=parsed[field]
 if not isinstance(value,list):issues.append(field+'_not_list')
 if stage=='extract':
  try:normalized=utils.normalize_facts(value)
  except Exception:issues.append('native_normalization_error')
  if isinstance(value,list) and any(not isinstance(v,str) for v in value):issues.append('non_string_fact_shape')
  if isinstance(value,list) and any(isinstance(v,str) and not v.strip() for v in value):issues.append('blank_fact')
  if value and not normalized:issues.append('dropped_all_facts')
  status='valid_empty' if value==[] else ('valid_nonempty' if isinstance(value,list) and not issues else 'schema_anomaly')
  return {'parse_status':status,'parse_method':mode,'issues':issues,'facts':normalized,'actions':None,'raw_facts':value}
 if isinstance(value,list):
  for a in value:
   if not isinstance(a,dict):issues.append('action_not_object');continue
   if not a.get('text'):issues.append('missing_text')
   elif not isinstance(a['text'],str) or not a['text'].strip():issues.append('invalid_action_text_type_or_blank')
   if 'old_memory' in a and not isinstance(a['old_memory'],str):issues.append('invalid_old_memory_type')
   if a.get('event') in ('UPDATE','DELETE','NONE') and not isinstance(a.get('id'),str):issues.append('nonstring_short_id')
   if a.get('event') not in ('ADD','UPDATE','DELETE','NONE'):issues.append('unknown_action')
 else:value=None
 return {'parse_status':'valid_empty' if value==[] and not issues else ('valid_nonempty' if value is not None and not issues else 'schema_anomaly'),'parse_method':mode,'issues':issues,'facts':None,'actions':value}
def full_snapshot(mem,user_id,logical,page_size=100):
 """Complete local Qdrant scroll plus independently checked count. No top-k shortcut."""
 rows=[];offset=None;seen_offsets=set();seen_ids=set()
 vs=mem.vector_store;client=vs.client;fil=vs._create_filter({'user_id':user_id});coll=vs.collection_name
 try:
  while True:
   hits,nxt=client.scroll(collection_name=coll,scroll_filter=fil,limit=page_size,offset=offset,with_payload=True,with_vectors=True)
   for point in hits:
    rid=str(point.id);payload=_jsonlike(point.payload or {})
    if rid in seen_ids or payload.get('user_id')!=user_id:raise ValueError('duplicate record or foreign user in snapshot')
    if rid not in logical:raise ValueError('record lacks one-to-one version mapping')
    seen_ids.add(rid);label,version=logical[rid]
    rows.append({'raw_id':rid,'logical_id':label,'version':version,'text':payload.get('data'),'payload':payload,'vector':_jsonlike(point.vector)})
   if nxt is None:break
   mark=str(nxt)
   if mark in seen_offsets:raise ValueError('scroll offset loop')
   seen_offsets.add(mark);offset=nxt
  count=client.count(collection_name=coll,count_filter=fil,exact=True).count
  if count!=len(rows):raise ValueError('independent Qdrant count mismatch')
  complete=True;reason=None
 except Exception as e:
  count=None;complete=False;reason=type(e).__name__+': '+str(e)
 normalized=[]
 for r in rows:
  payload={k:v for k,v in r['payload'].items() if k not in ('created_at','updated_at')}
  normalized.append({'logical_id':r['logical_id'],'version':r['version'],'text':r['text'],'payload':payload,'vector':r['vector']})
 normalized.sort(key=lambda v:v['logical_id'])
 # History checked independently and retained as evidence, not active records.
 history=[]
 try:
  for rid,(label,version) in sorted(logical.items(),key=lambda kv:kv[1]):
   hist=mem.db.get_history(rid);events=[h.get('event') for h in hist]
   if events.count('ADD')!=1 or events.count('UPDATE')!=version-1 or events.count('DELETE')!=(0 if rid in seen_ids else 1):raise ValueError('history/active/version conflict for '+label)
   for h in hist:
    history.append({'logical_id':label,'raw':_jsonlike(h),'semantic':{k:_jsonlike(h.get(k)) for k in ('old_memory','new_memory','event','is_deleted','actor_id','role')}})
 except Exception as e:
  complete=False;reason=(reason+'; ' if reason else '')+'history: '+type(e).__name__+': '+str(e)
 return {'complete':complete,'reason':reason,'record_count':len(rows),'independent_count':count,'pages':len(seen_offsets)+1,'rows':rows,'normalized_rows':normalized,'history':history,'normalized_hash':digest(normalized),'history_semantic_hash':digest([{'logical_id':h['logical_id'],**h['semantic']} for h in history])}
@dataclass
class RuntimeConfig:
 root:Path
 run_id:str
 arm:str
 replicate:int=0
 policy_text:str|None=None
 phase:str='smoke'
 frozen:bool=False
 extra_site:Path|None=None
 dimension:int=8
 page_size:int=100
 generation:str='g0'
 manager_protocol:str=MANAGER_NATIVE
 list_existing_ids:bool=False
class NativeRuntime:
 def __init__(self,config:RuntimeConfig,gateway:Gateway):
  if config.phase not in ('smoke','O','C','V','T','X'):raise ValueError('illegal phase')
  if config.phase in ('T','X') and not config.frozen:raise NativeUnavailable('official held-out access requires external freeze authorization')
  if config.replicate!=gateway.cfg.replicate:raise NativeUnavailable('runtime/gateway replicate mismatch')
  if not isinstance(config.generation,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}',config.generation):raise NativeUnavailable('invalid generation token')
  self.protocol_sha=manager_protocol_sha(config.manager_protocol)
  self.config=config;self.gateway=gateway;self.root=Path(config.root);self.root.mkdir(parents=True,exist_ok=True)
  self.live_gateway=False
  if gateway.cfg.mode in ('api','local-real'):
   raise NativeUnavailable('offline replay only')
  if config.phase in ('T','X') and (gateway.cfg.mode=='api' or (gateway.cfg.mode=='replay' and gateway.cfg.replay_namespace!='fixture')):raise NativeUnavailable('formal final release needs isolated final service')
  self.m,self.pm,self.utils,self.pre=load_native(self.root/'mem0_process_home',config.extra_site,live_gateway=self.live_gateway)
  self.template=lock_extraction_prompt(gateway.root,self.pm,self.utils)
  self.policy_hash=P0_SHA if config.policy_text is None else bytes_sha(config.policy_text.encode('utf-8'))
  self._closed=True
 def open_dialogue(self,dialogue_id):
  if not self._closed:raise NativeUnavailable('one native dialogue at a time per instance')
  self.scope={'run_id':self.config.run_id,'arm':self.config.arm,'policy_hash':self.policy_hash,'replicate':self.config.replicate,'dialogue':dialogue_id}
  gen=self.root/'generations'/(self.config.generation if self.config.manager_protocol==MANAGER_NATIVE else self.config.generation+'-'+self.protocol_sha[:12])
  self.journal=EventJournal(gen/'journals',self.scope)
  if self.journal.rows():raise RecoveryRequired('existing event journal: use recovery_plan and a new isolated generation, do not rerun ADD')
  self.work=gen/'db'/digest(self.scope)
  if self.work.exists():raise RecoveryRequired('existing database with no clean start; choose isolated generation')
  self.work.mkdir(parents=True)
  self.user_id='u-'+digest(dialogue_id)[:30];self.logical={};self.next_label=0;self.last_window=None;self.trace=None;self.active_eid=None
  # Ephemeral placeholders for offline SDK constructors. Sockets are disabled.
  cfg={'vector_store':{'provider':'qdrant','config':{'path':str(self.work/'qdrant'),'collection_name':'b_mem','embedding_model_dims':self.config.dimension,'on_disk':False}},'llm':{'provider':'openai','config':{'model':'offline-fixture-only','api_key':str(uuid.uuid4()),'openai_base_url':'https://offline.invalid/v1','temperature':0,'top_p':1,'max_tokens':stage_caps('manager')[1],'enable_vision':False}},'embedder':{'provider':'openai','config':{'model':'offline-fixture-vector','api_key':str(uuid.uuid4()),'openai_base_url':'https://offline.invalid/v1','embedding_dims':self.config.dimension}},'history_db_path':str(self.work/'history.sqlite3'),'reranker':None,'custom_fact_extraction_prompt':None,'custom_update_memory_prompt':self.config.policy_text}
  self.mem=self.m.Memory.from_config(cfg)
  if self.mem.enable_graph or self.mem.reranker is not None:raise NativeUnavailable('unexpected graph/reranker')
  if not hasattr(self.mem.vector_store.client,'query_points') or not hasattr(self.mem.vector_store.client,'scroll') or not hasattr(self.mem.vector_store.client,'count'):raise NativeUnavailable('Qdrant client lacks required methods')
  self._closed=False
  self.original={'generate':self.mem.llm.generate_response,'embed':self.mem.embedding_model.embed,'search':self.mem.vector_store.search,'create':self.mem._create_memory,'update':self.mem._update_memory,'delete':self.mem._delete_memory}
  # All proxies bound to this instance, not thread-local. Mem0's internal worker sees same event.
  # Mem0 dispatches the entire write into its own ThreadPoolExecutor. ContextVars
  # do not follow that hop. Bind this instance only, including recovery requests.
  if limits.expanded():
   self.mem._add_to_vector_store=limits.development()(self.mem._add_to_vector_store)
  self.mem.llm.generate_response=self._llm
  self.mem.embedding_model.embed=self._embed
  self.mem.vector_store.search=self._search
  self.mem._create_memory=lambda *a,**k:self._action('create',*a,**k)
  self.mem._update_memory=lambda *a,**k:self._action('update',*a,**k)
  self.mem._delete_memory=lambda *a,**k:self._action('delete',*a,**k)
  lock={'source_commit':COMMIT,'native_preflight':self.pre,'scope':self.scope,'policy_hash':self.policy_hash,'template_hash':self.template['text_sha256'],'date':self.template['date'],'dimension':self.config.dimension,'phase':self.config.phase,'frozen':self.config.frozen,'mode':self.gateway.cfg.mode,'network_disabled':not self.live_gateway,'provider_calls_only_through_gateway':True,'qdrant_path':str(self.work/'qdrant'),'history_path':str(self.work/'history.sqlite3'),'calls':str(self.gateway.root/'calls.jsonl'),'source_origin':str(self.m.__file__),'manager_protocol':self.config.manager_protocol,'manager_protocol_sha256':self.protocol_sha}
  atomic(self.work/'run.lock.json',canonical(lock));return self
 def _snapshot(self):return full_snapshot(self.mem,self.user_id,self.logical,self.config.page_size)
 def _audit(self):
  q={**self.scope,'event_or_pair':self.window.location};q['dialogue']=self.scope['dialogue'];return q
 def _ctx(self,stage):
  if stage=='extract':
   return {'dialogue':self.window.dialogue_id,'event':self.window.location,'window_rule':'previous-adjacent-assistant-plus-current-user-v1','date':self.template['date'],'source_prefix_hash':self.window.source_prefix_hash,'template_hash':self.template['text_sha256'],'response_format':{'type':'json_object'}}
  seen={};flat=[]
  for search in self.trace['searches']:
   for r in search['results']:
    key=r['logical_id']
    if key not in seen:seen[key]=len(flat);flat.append({'id':str(len(flat)),'logical_id':key,'version':r['version'],'text':r['text']})
  idmap={q['id']:q['logical_id']+'@'+str(q['version']) for q in flat}
  self.trace['candidate_rows']=flat;self.trace['short_to_raw']={q['id']:next(rid for rid,(lid,_) in self.logical.items() if lid==q['logical_id']) for q in flat}
  self.trace['id_map']=idmap
  return {'dialogue':self.window.dialogue_id,'event':self.window.location,'policy_hash':self.policy_hash,'facts_hash':digest(self.trace['extracted_facts']),'state_hash':self.before['normalized_hash'],'index_hash':self.before['normalized_hash'],'search_config':{'limit':5,'distance':'cosine','user_id':self.user_id},'candidates':flat,'id_map':idmap}
 def _llm(self,messages,response_format=None,tools=None,tool_choice='auto',**kwargs):
  if self.active_eid is None or self.trace is None:raise NativeUnavailable('model called without active event')
  if tools or kwargs:raise NativeUnavailable('unexpected native model request options')
  roles=[r['role'] for r in messages]
  if roles==['system','user']:stage='extract'
  elif roles==['user']:stage='manager'
  else:raise NativeUnavailable('unexpected rendered native role sequence')
  if response_format!={'type':'json_object'}:raise NativeUnavailable('unexpected native response format')
  sdk_messages_sha=digest(messages)
  ctx={'key':self._ctx(stage),'audit':self._audit()}
  if stage=='manager':
   messages=management_messages(messages,self.config.manager_protocol,
       existing_ids=ctx['key']['id_map'] if self.config.list_existing_ids else None)
  req={'messages':messages,'max_output_tokens':stage_caps(stage)[1],'response_format':response_format}
  if stage=='extract' and bytes_sha(messages[0]['content'].encode())!=self.template['text_sha256']:raise NativeUnavailable('actual extraction template/date diverged from lock')
  try:r=guarded_gateway_call(self.gateway,'call',stage,req,ctx)
  except BaseException as exc:
   self.trace['errors'].append({'stage':stage,'kind':'gateway','error':type(exc).__name__+': '+str(exc)})
   raise
  self.journal.response_saved(self.active_eid,r.response_ref or '',r.response_hash or '',stage)
  audit=inspect_response(stage,r.text,self.utils);audit.update({'stage':stage,'raw':r.text,'request_hash':digest(req),'cache_key':self.gateway.compute_key(stage,req,ctx),'response_ref':r.response_ref})
  audit['sdk_messages_sha256']=sdk_messages_sha
  if stage=='manager':
   audit['manager_protocol']=self.config.manager_protocol;audit['manager_protocol_sha256']=self.protocol_sha
   active=[z for z in (audit['actions'] or []) if isinstance(z,dict) and z.get('event') in ('ADD','UPDATE')]
   valid=sum(_valid_structured_text(z.get('text')) for z in active)
   audit['add_update_count']=len(active);audit['structured_rows']=valid
   if self.config.manager_protocol==MANAGER_STRUCTURED and valid!=len(active):audit['issues'].append('structured_row_not_followed_no_rewrite')
  self.trace['llm'].append(audit)
  if stage=='extract':
   self.trace['extracted_facts']=audit['facts']
  if getattr(self,'interrupt_after_model_stage',None)==stage:
   raise KeyboardInterrupt('explicit fixture fault after saved raw response, before native application')
  if stage=='manager':
   for a in audit['actions'] or []:
    if isinstance(a,dict) and a.get('event') in ('UPDATE','DELETE','NONE') and str(a.get('id')) not in self.trace['id_map']:audit['issues'].append('unknown_or_bad_short_id')
    if isinstance(a,dict) and a.get('event') in ('UPDATE','DELETE') and type(a.get('id')) is not str:audit['issues'].append('nonstring_short_id')
   if audit['issues'] and audit['parse_status'] in ('valid_empty','valid_nonempty'):audit['parse_status']='schema_anomaly'
   self.journal.applying(self.active_eid)
  return r.text
 def _embed(self,text,memory_action=None):
  # Upstream OpenAIEmbedding.embed preprocesses \n to spaces. Preserve actual outgoing bytes.
  if self.active_eid is None:raise NativeUnavailable('embedding outside active write event')
  req={'text':text.replace('\n',' ')}
  ctx={'key':{'purpose':memory_action,'dimension':self.config.dimension,'normalization':('no adapter normalization; Qdrant cosine' if self.gateway.cfg.mode=='api' else 'none (fixture vector logged; Qdrant cosine native)'),'preprocessing':'mem0 OpenAIEmbedding.embed newline to space'},'audit':self._audit()}
  try:r=guarded_gateway_call(self.gateway,'call','embed',req,ctx)
  except BaseException as exc:
   self.trace['errors'].append({'stage':'embed','error':type(exc).__name__+': '+str(exc)});raise
  self.journal.response_saved(self.active_eid,r.response_ref or '',r.response_hash or '','embed')
  self.trace['embeddings'].append({'text':text,'sent_text':req['text'],'purpose':memory_action,'vector':r.raw,'cache_key':self.gateway.compute_key('embed',req,ctx),'response_ref':r.response_ref})
  return r.raw
 def _search(self,*args,**kwargs):
  if self.active_eid is None:raise NativeUnavailable('vector search outside active event')
  if kwargs.get('limit',5)!=5 or kwargs.get('filters')!={'user_id':self.user_id}:raise NativeUnavailable('wrong write-side search scope')
  vals=self.original['search'](*args,**kwargs)
  out=[]
  for row in vals:
   rid=str(row.id);label,v=self.logical[rid]
   out.append({'raw_id':rid,'logical_id':label,'version':v,'text':row.payload.get('data',''),'score':row.score})
  self.trace['searches'].append({'query':kwargs.get('query'),'filters':kwargs.get('filters'),'vectors':_jsonlike(kwargs.get('vectors')),'results':out})
  return vals
 def _action(self,kind,*args,**kwargs):
  if self.active_eid is None:raise NativeUnavailable('mutation outside active event')
  serial={'args':_jsonlike(args),'kwargs':_jsonlike(kwargs)}
  self.journal.action_observed(self.active_eid,kind,serial,{'phase':'enter_native'})
  token={'kind':kind,'input':serial}
  try:
   result=self.original[kind](*args,**kwargs)
   if kind=='create':
    rid=str(result)
    if rid in self.logical:raise RecoveryRequired('native ADD reused UUID')
    self.logical[rid]=('m'+str(self.next_label),1);self.next_label+=1
   elif kind=='update':
    rid=str(kwargs.get('memory_id',args[0] if args else None));label,version=self.logical[rid];self.logical[rid]=(label,version+1)
   elif kind=='delete':
    rid=str(kwargs.get('memory_id',args[0] if args else None));assert rid in self.logical
   token['outcome']='returned';token['result']=_jsonlike(result)
   self.journal.action_observed(self.active_eid,kind,serial,token)
  except BaseException as exc:
   token['outcome']='fault';token['error']=type(exc).__name__+': '+str(exc);self.journal.action_observed(self.active_eid,kind,serial,token);self.trace['errors'].append(token);raise
  self.trace['writes'].append(token)
  if getattr(self,'interrupt_after_writes',None)==len(self.trace['writes']):raise KeyboardInterrupt('explicit fixture fault injection after native action')
  return result
 def step(self,window:EventWindow):
  if self._closed:raise NativeUnavailable('dialogue not open')
  window.validate()
  self.window=window;self.before=self._snapshot()
  if self.last_window is not None and self.trace:
   last=self.trace.get('after')
   if last and (self.before['normalized_hash']!=last['normalized_hash'] or self.before['history_semantic_hash']!=last['history_semantic_hash']):raise RecoveryRequired('database changed outside committed event')
  if not self.before['complete']:raise RecoveryRequired('incomplete before snapshot: '+str(self.before['reason']))
  eid,state=self.journal.prepare(window,self.before['normalized_hash']);self.active_eid=eid
  if state!='prepared':raise RecoveryRequired('do not execute committed event')
  self.trace={'event_id':eid,'position':[window.segment,window.turn],'messages':window.as_messages(),'before':self.before,'llm':[],'embeddings':[],'searches':[],'writes':[],'errors':[],'extracted_facts':None,'scope':self.scope,'manager_protocol':self.config.manager_protocol,'manager_protocol_sha256':self.protocol_sha,'write_contract':('structured_separate_baseline_v1' if self.config.manager_protocol==MANAGER_STRUCTURED else 'native_mem0_unmodified')}
  try:
   self.trace['results']=_jsonlike(self.mem.add(window.as_messages(),user_id=self.user_id,infer=True))
  except BaseException as exc:
   self.trace['errors'].append({'stage':'native_add','error':type(exc).__name__+': '+str(exc)})
   self.trace['after_fault']=self._snapshot()
   atomic(self.work/('fault-'+eid+'.json'),canonical(self.trace));self.active_eid=None
   raise
  finally:pass
  after=self._snapshot();self.trace['after']=after
  issues=[i for l in self.trace['llm'] for i in l['issues']]
  proposed=next((q.get('actions') or [] for q in self.trace['llm'] if q['stage']=='manager'),[])
  actual=[w['kind'] for w in self.trace['writes']];kinds={'ADD':'create','UPDATE':'update','DELETE':'delete'}
  expected=[kinds[a['event']] for a in proposed if isinstance(a,dict) and isinstance(a.get('event'),str) and a.get('event') in kinds and isinstance(a.get('text'),str) and a['text'].strip() and (a['event']=='ADD' or isinstance(a.get('id'),str) and a['id'] in self.trace.get('id_map',{}))]
  if expected!=actual:issues.append('proposed_write_not_observed_or_unexpected_write')
  self.trace['action_reconciliation']={'expected_write_kinds':expected,'observed_write_kinds':actual}
  self.trace['protocol_issues']=issues
  self.trace['execution_complete']=bool(after['complete'] and not self.trace['errors'] and not issues)
  # Missing LLM response or swallowed gateway failure requires an unresolved, quarantined event.
  if self.trace['errors'] or not after['complete']:
   atomic(self.work/('fault-'+eid+'.json'),canonical(self.trace));self.active_eid=None
   raise RecoveryRequired('native call/snapshot fault; do not continue this database')
  # durable raw trace first, then publish committed event cursor.
  atomic(self.work/('trace-'+eid+'.json'),canonical(self.trace))
  self.journal.commit(eid,after);self.active_eid=None;self.last_window=window
  return copy.deepcopy(self.trace)
 def run_dialogue(self,public_events):
  result=[]
  for w in public_windows(public_events):
   if self._closed:self.open_dialogue(w.dialogue_id)
   result.append(self.step(w))
  return result
 def close(self):
  if getattr(self,'_closed',True):return
  for o in (getattr(self.mem.llm,'client',None),getattr(self.mem.embedding_model,'client',None)):
   if o and hasattr(o,'close'):o.close()
  self.mem.close();self.mem.vector_store.client.close();self._closed=True
 def __enter__(self):return self
 def __exit__(self,*args):self.close()

QA_SYSTEM="Answer using only the retrieved active memory records. If the records do not support the answer, say you do not know. Do not use extra information. Return only JSON with an answer field."
def rebuild_prefix(runtime:NativeRuntime, old_journal:EventJournal, public_events):
 """Quarantine old database and rebuild in a distinct generation using sealed response replay ONLY.
 Inputs must end at the last committed/dirty event being recovered, not silently include future turns.
 """
 if runtime.gateway.cfg.mode!='replay':raise RecoveryRequired('prefix reconstruction demands exact sealed replay, never fresh model dispatch')
 plan=old_journal.recovery_plan()
 if plan.action!='quarantine_and_rebuild':raise RecoveryRequired('clean event should be verified/scored without rerunning')
 windows=list(public_windows(public_events));rows=list(plan.committed)+list(plan.dirty)
 if not rows or len(windows)!=len(rows):raise RecoveryRequired('require exactly the existing prefix, no future data')
 expected=[(r['segment'],r['turn']) for r in rows]
 if expected!=[(w.segment,w.turn) for w in windows]:raise RecoveryRequired('source timepoints mismatch')
 runtime.open_dialogue(windows[0].dialogue_id)
 if runtime.scope!=old_journal.scope or runtime.journal.root==old_journal.root:raise RecoveryRequired('rebuild scope mismatch or same generation')
 out=[]
 for w,row in zip(windows,rows):
  if w.source_prefix_hash!=row['prefix_hash'] or digest(w.as_messages())!=row['messages_hash']:raise RecoveryRequired('archived source prefix mutated')
  t=runtime.step(w);out.append(t)
  if row['status'] in ('committed','scored'):
   prev=old_journal.read_snapshot(row['id'])
   if t['after']['normalized_hash']!=prev['normalized_hash'] or t['after']['history_semantic_hash']!=prev['history_semantic_hash']:raise RecoveryRequired('reconstructed committed prefix differs')
   # Exact gateway request keys and candidate logical mappings are enforced by replay lookup;
   # prior physical IDs are audit metadata and new IDs are one-to-one logical versions.
 atomic(runtime.work/'recovery.json',canonical({'old_journal':str(old_journal.root),'rebuild_generation':runtime.config.generation,'replayed_events':len(out),'fresh_database':True,'committed_prefix_checks':len(plan.committed),'old_database_preserved':True,'mode':'exact recorded response replay','external_requests':0}))
 return out
