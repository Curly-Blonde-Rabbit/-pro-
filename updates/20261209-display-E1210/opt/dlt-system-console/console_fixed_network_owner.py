"""Verify owner-specific control-plane filter before opening overlay inbound.
Never touches host firewall, DNS, routing, keys or the phone SSH switch.
"""
import pathlib,json,subprocess,os,stat,time,hashlib,ipaddress
STATE=pathlib.Path('/srv/dlt-state/fixed-network')
POLICY=STATE/'owner-ssh-access.json'
REPORT=pathlib.Path('/run/dlt-fixed-network-owner.json')
BIN='/usr/local/lib/dlt-fixed-network/tailscale'
SOCKET='/run/dlt-fixed-network/tailscaled.sock'
DROPIN=pathlib.Path('/etc/ssh/sshd_config.d/15-dlt-overlay-owner.conf')
def command(args,check=True,timeout=8):
 p=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
 if check and p.returncode:raise RuntimeError('overlay control command failed')
 return p

def cli(*args):return command([BIN,'--socket='+SOCKET,*args])
def load_private(p):
 st=p.lstat()
 if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o077 or st.st_size>8192:raise ValueError('unsafe owner policy')
 return json.loads(p.read_text())
def validate_profile(p):
 if p.get('schema')!=1 or p.get('enabled') is not True:raise ValueError('owner access disabled')
 for key in ['computer_stable_id','phone_stable_id']:
  if not isinstance(p.get(key),str) or not p[key] or len(p[key])>100:raise ValueError('invalid stable ID')
 for key in ['computer_addresses','phone_addresses']:
  values=p.get(key)
  if not isinstance(values,list) or len(values)!=2:raise ValueError('two owner addresses required')
  nets=[ipaddress.ip_network(v,strict=True) for v in values]
  if {n.version for n in nets}!={4,6} or any(n.prefixlen!=n.max_prefixlen for n in nets):raise ValueError('only exact node addresses permitted')
  if any(not(n.subnet_of(ipaddress.ip_network('100.64.0.0/10')) if n.version==4 else n.subnet_of(ipaddress.ip_network('fd7a:115c:a1e0::/48'))) for n in nets):raise ValueError('not overlay addresses')
 if not isinstance(p.get('SSH_dropin_sha256'),str) or len(p['SSH_dropin_sha256'])!=64:raise ValueError('missing SSH binding')
 return p

def exact_host(value):
 n=ipaddress.ip_network(value,strict=True)
 if n.prefixlen!=n.max_prefixlen:raise ValueError('only exact node IPs permitted')
 return str(n.network_address)

def filter_intervals(rules,compiled=False):
 if not isinstance(rules,list) or not 1<=len(rules)<=32:raise ValueError('unexpected filter rules')
 result={}
 for r in rules:
  if not isinstance(r,dict):raise ValueError('invalid rule')
  if compiled:
   if set(r)-{'IPProto','Srcs','Dsts','Caps','SrcCaps'} or r.get('Caps') or r.get('SrcCaps'):raise ValueError('unexpected capabilities')
   sources=r.get('Srcs');destinations=r.get('Dsts');address_key='Net'
  else:
   if set(r)-{'SrcIPs','IPProto','DstPorts'} or not {'SrcIPs','DstPorts'}.issubset(r):raise ValueError('unexpected raw fields')
   sources=r.get('SrcIPs');destinations=r.get('DstPorts');address_key='IP'
  protocols=r.get('IPProto')
  if protocols is None or protocols==[]:protocols=[6,17,1,58]
  if not isinstance(protocols,list) or not protocols or any(type(v) is not int or not 0<=v<=255 for v in protocols):raise ValueError('invalid protocol')
  if not isinstance(sources,list) or not sources or not isinstance(destinations,list) or not destinations:raise ValueError('empty rule')
  srcs={exact_host(v) for v in sources}
  for d in destinations:
   if set(d)!={address_key,'Ports'}:raise ValueError('unexpected destination')
   ports=d['Ports']
   if not isinstance(ports,dict) or set(ports)!={'First','Last'}:raise ValueError('invalid ports')
   first,last=ports['First'],ports['Last']
   if type(first) is not int or type(last) is not int or not 0<=first<=last<=65535:raise ValueError('invalid port interval')
   dst=exact_host(d[address_key])
   for src in srcs:
    for proto in protocols:result.setdefault((src,dst,proto),[]).append((first,last))
 for key,items in result.items():
  merged=[]
  for first,last in sorted(items):
   if merged and first<=merged[-1][1]+1:merged[-1]=(merged[-1][0],max(last,merged[-1][1]))
   else:merged.append((first,last))
  result[key]=merged
 return result

def verify_netmap(d,p):
 validate_profile(p)
 if d.get('Cached') is True:raise ValueError('network map not fresh')
 self_node=d.get('SelfNode') or {}
 if self_node.get('StableID')!=p['phone_stable_id'] or set(self_node.get('Addresses',[]))!=set(p['phone_addresses']):raise ValueError('server identity mismatch')
 peers=[x for x in d.get('Peers',[]) if x.get('StableID')==p['computer_stable_id']]
 if len(peers)!=1 or set(peers[0].get('Addresses',[]))!=set(p['computer_addresses']):raise ValueError('computer identity mismatch')
 owner={exact_host(v) for v in p['computer_addresses']};server={exact_host(v) for v in p['phone_addresses']}
 client=p.get('portal_client')
 if not isinstance(client,dict) or set(client)!={'stable_id','addresses','access_scope'} or client['access_scope']!='all_ports_and_protocols':raise ValueError('unexpected client scope')
 if not isinstance(client['stable_id'],str) or not client['stable_id'] or client['stable_id'] in [p['computer_stable_id'],p['phone_stable_id']]:raise ValueError('invalid client identity')
 addresses=client['addresses']
 if not isinstance(addresses,list) or len(addresses)!=2:raise ValueError('invalid client addresses')
 nets=[ipaddress.ip_network(v,strict=True) for v in addresses]
 if {n.version for n in nets}!={4,6} or any(n.prefixlen!=n.max_prefixlen for n in nets):raise ValueError('only exact client addresses permitted')
 if any(not n.subnet_of(ipaddress.ip_network('100.64.0.0/10') if n.version==4 else ipaddress.ip_network('fd7a:115c:a1e0::/48')) for n in nets):raise ValueError('client outside overlay')
 clients={exact_host(v) for v in addresses}
 raw=filter_intervals(d.get('PacketFilterRules'));compiled=filter_intervals(d.get('PacketFilter'),True)
 if raw!=compiled:raise ValueError('compiled filter mismatch')
 required={(src,dst,6) for src in owner for dst in server}
 for key in required:
  if raw.get(key)!=[(22,22)]:raise ValueError('original computer SSH rule changed')
 client_present=False
 for (src,dst,protocol),intervals in raw.items():
  if (src,dst,protocol) in required:continue
  if src not in clients or dst not in server:raise ValueError('access outside pinned phone/server pair')
  client_present=True
 if client_present:
  matches=[x for x in d.get('Peers',[]) if x.get('StableID')==client['stable_id']]
  if len(matches)!=1 or set(matches[0].get('Addresses',[]))!=set(addresses):raise ValueError('client identity mismatch')
 return True

def write_report(value):
 tmp=REPORT.with_name('.dlt-fixed-network-owner.tmp')
 fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 try:
  with os.fdopen(fd,'w') as f:json.dump(value,f,sort_keys=True);f.write('\n');f.flush();os.fsync(f.fileno())
  tmp.replace(REPORT)
 finally:
  if tmp.exists():tmp.unlink()
def guard():
 if os.geteuid()!=0:raise PermissionError('owner maintenance required')
 allowed=False;reason='owner policy not verified';prefs={}
 try:
  profile=validate_profile(load_private(POLICY))
  st=DROPIN.lstat()
  if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o022 or hashlib.sha256(DROPIN.read_bytes()).hexdigest()!=profile['SSH_dropin_sha256']:raise ValueError('SSH owner binding changed')
  netmap=json.loads(cli('debug','netmap').stdout);verify_netmap(netmap,profile)
  prefs=json.loads(cli('debug','prefs').stdout)
  if any(prefs.get(k) is not False for k in ['RunSSH','CorpDNS','RouteAll']) or prefs.get('NetfilterMode')!=0 or prefs.get('ExitNodeID') or prefs.get('AdvertiseRoutes'):raise ValueError('unexpected overlay preferences')
  allowed=True;reason='owner TCP22 and pinned OnePlus-to-server all-port scope verified'
 except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired,KeyError,TypeError,AttributeError):reason='owner policy, identity, filter or configuration not verified'
 try:
  if not prefs:prefs=json.loads(cli('debug','prefs').stdout)
  desired=not allowed
  if prefs.get('ShieldsUp') is not desired:cli('set','--shields-up='+str(desired).lower())
  actual=json.loads(cli('debug','prefs').stdout).get('ShieldsUp')
  if actual is not desired:raise RuntimeError('shield preference not confirmed')
  result={'schema':1,'policy_match':allowed,'inbound_open':actual is False,'reason':reason,'updated_monotonic':time.monotonic(),'boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'host_firewall_touched':False}
 except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired,TypeError,AttributeError):
  result={'schema':1,'policy_match':False,'inbound_open':False,'reason':'overlay daemon unavailable or control not confirmed','updated_monotonic':time.monotonic(),'boot_id':pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'host_firewall_touched':False}
 write_report(result);return result

def _log_guard_changes():
 # Log presentation only: guard() still performs the identical access checks.
 def read_log_state(p):
  try:
   st=p.lstat()
   if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o022:return {}
   return json.loads(p.read_text())
  except (OSError,ValueError,TypeError):return {}
 previous=read_log_state(REPORT)
 result=guard()
 log_path=pathlib.Path('/run/dlt-fixed-network-owner-log-state.json')
 prior_log=read_log_state(log_path);now=time.monotonic()
 keys=('schema','policy_match','inbound_open','reason','boot_id')
 changed=any(previous.get(k)!=result.get(k) for k in keys)
 healthy=result.get('policy_match') is True and result.get('inbound_open') is True
 due=prior_log.get('boot_id')!=result.get('boot_id') or now-float(prior_log.get('last_log_monotonic',-900))>=900
 if not healthy or changed or due:
  print(('<6>' if healthy else '<3>')+json.dumps(result),flush=True)
  temp=log_path.with_name('.dlt-owner-log-'+str(os.getpid())+'.tmp')
  try:
   fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
   with os.fdopen(fd,'w') as h:
    json.dump({'boot_id':result.get('boot_id'),'last_log_monotonic':now},h);h.flush();os.fsync(h.fileno())
   temp.replace(log_path)
  except OSError:
   print('<4>'+json.dumps({'event':'owner-log-state-unavailable','policy_match':result.get('policy_match')}),flush=True)
  finally:
   if temp.exists():temp.unlink()
 return result

if __name__=='__main__':
 import sys
 if sys.argv[1:]==['--log-changes']:_log_guard_changes()
 elif not sys.argv[1:]:print(json.dumps(guard()))
 else:raise SystemExit('Expected no arguments or --log-changes')

