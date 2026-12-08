"""Nonblocking, read-only private AI telemetry. Never grants peer SSH access."""
import hashlib,hmac,json,math,pathlib,secrets,socket,threading,time,unicodedata

KEY=pathlib.Path('/etc/bs-ai-telemetry/telemetry.key')
DEVICE=''  # Set the owner's peer identifier locally; empty disables polling.
def canonical(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def mac(v,key):return hmac.new(key,canonical(v),hashlib.sha256).hexdigest()
def no_constant(_):raise ValueError('nonfinite JSON')
def clean(v,n=80):return ''.join(c for c in str(v) if unicodedata.category(c) not in ('Cc','Cf','Cs'))[:n]
def safe_number(v,limit=10**15):return v is None or (type(v) in (int,float) and math.isfinite(v) and 0<=v<=limit)

def decode(packet,nonce,key):
    if len(packet)>8192:raise ValueError('oversized packet')
    v=json.loads(packet,parse_constant=no_constant);body=v['body']
    if not isinstance(v.get('mac'),str) or not hmac.compare_digest(v['mac'],mac(body,key)):raise ValueError('authentication')
    if body.get('v')!=1 or body.get('op')!='metrics' or body.get('nonce')!=nonce or body.get('device')!=DEVICE:raise ValueError('identity')
    m=body['metrics']
    if not isinstance(m,dict) or m.get('device')!=DEVICE:raise ValueError('metrics schema')
    for k in ('cpu_percent','memory_percent'):
        if not safe_number(m.get(k),100):raise ValueError('percentage')
    for k in ('total_mib','used_mib','available_mib','swap_total_mib','swap_used_mib','uptime_seconds','cpu_cores'):
        if not safe_number(m.get(k)):raise ValueError('resource number')
    d=m.get('disk',{})
    if not isinstance(d,dict) or not safe_number(d.get('percent'),100):raise ValueError('disk')
    for k in ('total_gib','used_gib','free_gib','total_bytes','used_bytes','free_bytes'):
        if not safe_number(d.get(k)):raise ValueError('disk number')
    interfaces=m.get('interfaces',[]);policies=m.get('cpu_policies',[]);p=m.get('phone',{})
    if not isinstance(interfaces,list) or len(interfaces)>8 or not isinstance(policies,list) or len(policies)>8 or not isinstance(p,dict):raise ValueError('collection schema')
    if not isinstance(m.get('load',[]),list) or len(m.get('load',[]))>3:raise ValueError('load')
    for it in interfaces:
        if not isinstance(it,dict) or not isinstance(it.get('ipv4',[]),list) or len(it.get('ipv4',[]))>8:raise ValueError('interface')
        for k in ('rx_mib','tx_mib','rx_mib_s','tx_mib_s'):
            if not safe_number(it.get(k)):raise ValueError('network number')
        it.update(name=clean(it.get('name',''),24),state=clean(it.get('state',''),24),ipv4=[clean(x,45) for x in it.get('ipv4',[])])
    for it in policies:
        if not isinstance(it,dict) or not safe_number(it.get('current_mhz'),10000):raise ValueError('frequency')
        it.update(cpus=clean(it.get('cpus',''),24),governor=clean(it.get('governor',''),30))
    if not safe_number(p.get('battery'),100):raise ValueError('battery')
    for k in ('temperature_c','cpu_temperature_c'):
        if p.get(k) is not None and (type(p[k]) not in (int,float) or not math.isfinite(p[k]) or not -50<=p[k]<=150):raise ValueError('temperature')
    for k in ('voltage_v','current_ma'):
        if p.get(k) is not None and (type(p[k]) not in (int,float) or not math.isfinite(p[k]) or abs(p[k])>100000):raise ValueError('power')
    for k in ('charge','health','kernel','machine'):p[k]=clean(p.get(k,'—'),80)
    m['hostname']=clean(m.get('hostname','AI服务器'));m['load']=[clean(x,12) for x in m.get('load',[])]
    return m

def fetch(key):
    if not DEVICE:raise ValueError('peer not configured')
    nonce=secrets.token_hex(16);body={'v':1,'op':'metrics','nonce':nonce};request=canonical({'body':body,'mac':mac(body,key)})
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
        s.settimeout(1)
        # No fallback through an outside router if the private interface is gone.
        s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,b'bspeer0\0')
        s.bind(('127.0.0.1',0));s.connect(('127.0.0.1',43871));s.send(request)
        return decode(s.recv(8193),nonce,key)

class Sampler:
    def __init__(self):self.lock=threading.Lock();self.started=False;self.wake=threading.Event();self.data={};self.received=0;self.state='连接中'
    def loop(self):
        last_attempt=0
        while True:
            delay=1-(time.monotonic()-last_attempt)
            if delay>0:time.sleep(delay)
            self.wake.clear();last_attempt=time.monotonic()
            try:
                key=KEY.read_bytes()
                if len(key)!=32:raise ValueError('credential')
                value=fetch(key)
                with self.lock:self.data=value;self.received=time.monotonic();self.state='在线'
            except (OSError,ValueError,TypeError,KeyError,OverflowError):
                with self.lock:self.data={};self.received=0;self.state='离线'
            self.wake.wait(4);self.wake.clear()
    def snapshot(self):
        with self.lock:
            if not self.started:
                self.started=True;threading.Thread(target=self.loop,name='ai-metrics',daemon=True).start()
            fresh=self.received>0 and time.monotonic()-self.received<=12
            return {'online':fresh,'state':self.state if fresh or not self.received else '离线','metrics':self.data if fresh else {}}
    def refresh(self):self.snapshot();self.wake.set()

SAMPLER=Sampler()
def snapshot():return SAMPLER.snapshot()
def refresh():SAMPLER.refresh()
def pct(v):return '—' if v is None else '%g%%'%v
def tile():
    s=snapshot();m=s['metrics']
    lines=['CPU '+pct(m.get('cpu_percent'))+' · 内存 '+pct(m.get('memory_percent')),'硬盘 '+pct(m.get('disk',{}).get('percent'))] if s['online'] else [s['state'],'']
    return {'label':lines[0],'lines':lines}
def rows(page,status):
    if not status.get('online'):return [('连接状态',status.get('state','离线'))]
    m=status.get('metrics',{});p=m.get('phone',{});d=m.get('disk',{})
    def v(x,suffix=''):return '—' if x is None else str(x)+suffix
    if page=='ai-resources':
        up=int(m.get('uptime_seconds',0));result=[('CPU 使用率',pct(m.get('cpu_percent'))),('内存使用',v(m.get('used_mib'))+' / '+v(m.get('total_mib'))+' MiB'),('可用内存',v(m.get('available_mib'),' MiB')),('交换区使用',v(m.get('swap_used_mib'))+' / '+v(m.get('swap_total_mib'))+' MiB'),('运行时间',str(up//86400)+' 天 '+str(up%86400//3600)+' 小时'),('系统负载',' / '.join(m.get('load',[])))]
        result += [('CPU '+it['cpus'],v(it.get('current_mhz'),' MHz')+' · '+it['governor']) for it in m.get('cpu_policies',[])]
        return result
    if page=='ai-storage':return [('硬盘使用率',pct(d.get('percent'))),('总容量',v(d.get('total_gib'),' GiB')),('已使用',v(d.get('used_gib'),' GiB')),('剩余',v(d.get('free_gib'),' GiB'))] if d.get('available') else [('硬盘','未就绪')]
    if page=='ai-device':return [('电量',pct(p.get('battery'))),('电池温度',v(p.get('temperature_c'),'℃')),('CPU 温度',v(p.get('cpu_temperature_c'),'℃')),('充电状态',{'Charging':'充电中','Discharging':'放电中','Not charging':'未充电','Full':'已充满'}.get(p.get('charge'),'未报告')),('电压',v(p.get('voltage_v'),' V')),('电流',v(p.get('current_ma'),' mA')),('内核',p.get('kernel','—')),('架构',p.get('machine','—'))]
    if page=='ai-network':return [(it['name']+' · '+label,value) for it in m.get('interfaces',[]) for label,value in [('状态','已连接' if it.get('state')=='up' else it.get('state','—')),('IPv4',' / '.join(it.get('ipv4',[])) or '未分配'),('收 / 发',v(it.get('rx_mib'))+' / '+v(it.get('tx_mib'))+' MiB'),('实时收 / 发',v(it.get('rx_mib_s'))+' / '+v(it.get('tx_mib_s'))+' MiB/s')]]
    return []
