"""Display-only sleep supervisor. Never suspends/reboots the server or touches networks."""
import os,json,time,pathlib,subprocess,socket,struct,signal,sys,stat
P=pathlib.Path
UNIT='dlt-system-console.service'
RUN=P('/run/dlt-display-power')
CONFIG=P('/srv/dlt-state/display-power/config.json')
STATUS=P('/run/dlt-system-console/status.json')
SOCKET=RUN/'control.sock'
SLEEP_REQUEST=RUN/'sleep-request.json'
OWNED=('dlt_dsx','dlt_iris_live','dlt_stock_dsi_clock_adapter','dlt_dsi_parent_guard')

def config(value):
    if not isinstance(value,dict) or set(value)!={'auto_sleep','idle_seconds'}:raise ValueError('invalid configuration keys')
    if type(value['auto_sleep']) is not bool:raise ValueError('auto_sleep must be boolean')
    if type(value['idle_seconds']) is not int or not 15<=value['idle_seconds']<=3600:raise ValueError('idle_seconds must be 15..3600')
    return dict(value)

class Controller:
    def __init__(self,now,cfg):
        self.cfg=config(cfg);self.phase='boot';self.desired='awake';self.last_activity=now
        self.deadline=0;self.message='';self.last_input=None;self.transition=0
        self.short_press_count=0;self.last_gesture=None
    def state(self,phase,message=''):
        if phase!=self.phase or message!=self.message:self.transition+=1
        self.phase=phase;self.message=message
    def request(self,action,now,ready,busy):
        if action=='wake':self.desired='awake';self.last_activity=now;return True
        if action!='sleep':raise ValueError('unknown action')
        if not ready or busy or self.phase not in ('awake','asleep'):
            raise RuntimeError('display sleep is not ready or local action is busy')
        self.desired='asleep';return True
    def tick(self,now,unit,fresh,clean,keys,inputs,busy,gestures=()):
        if inputs is not None and inputs!=self.last_input:
            self.last_input=inputs;self.last_activity=now
        for key in gestures:
            self.last_activity=now;self.last_gesture=key
            if key=='short':self.short_press_count+=1
            if self.phase in ('asleep','fault','sleeping'):self.desired='awake'
            elif key=='short' and self.phase in ('awake','waking'):
                # Latch even during a read job or wake initialization. A mutation
                # may delay the transition below, but never consumes the press.
                self.desired='awake' if self.desired=='asleep' else 'asleep'
        if self.phase=='boot':
            if unit=='active' and fresh:self.state('awake');self.last_activity=now
            elif unit=='inactive' and clean:self.state('asleep')
            elif unit=='activating':self.state('waking');self.deadline=now+100
            elif unit=='failed':self.state('fault','display unit failed; no automatic restart loop')
        if self.phase=='sleeping':
            if unit=='inactive' and clean:self.state('asleep','display owner stopped and display modules released')
            elif unit=='failed' or now>self.deadline:self.state('fault','display-only stop did not complete cleanly')
        elif self.phase=='waking':
            if unit=='active' and fresh:self.state('awake');self.last_activity=now
            elif unit=='failed' or now>self.deadline:self.state('fault','display-only wake failed')
        elif self.phase=='awake':
            if unit=='failed':self.state('fault','display owner failed')
            elif unit=='inactive':
                if clean:self.state('asleep','unexpected clean display exit; restore only display')
                else:self.state('fault','display stopped with outstanding hardware ownership')
            elif unit=='activating':self.state('waking');self.deadline=now+100
        elif self.phase=='fault' and unit=='active' and fresh:
            self.state('awake','display owner recovered');self.last_activity=now
        if self.phase=='awake' and self.cfg['auto_sleep'] and now-self.last_activity>=self.cfg['idle_seconds'] and fresh and keys and not busy:
            self.desired='asleep'
        if self.phase=='asleep' and not keys:self.desired='awake'
        if self.phase=='awake' and self.desired=='asleep' and fresh and keys and not busy:
            self.state('sleeping');self.deadline=now+60;return 'stop'
        if self.phase=='asleep' and self.desired=='awake':
            self.state('waking');self.deadline=now+100;return 'start'
        return None
    def retry_wake(self,now):
        if self.phase=='fault':self.state('waking');self.deadline=now+100;self.desired='awake';return 'start'
        return None

def atomic(path,value):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    data=(json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode();tmp=path.with_suffix('.tmp')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):raise ValueError('non-regular state temporary file')
        if os.write(fd,data)!=len(data):raise OSError('short state write')
        if path==CONFIG:os.fsync(fd)
    finally:os.close(fd)
    os.replace(tmp,path)

def command(action):
    if action not in ('start','stop'):raise ValueError('invalid lifecycle action')
    if action=='stop':
        atomic(SLEEP_REQUEST,{'boot':P('/proc/sys/kernel/random/boot_id').read_text().strip(),'deadline_monotonic':time.monotonic()+55})
        return
    if action=='start':
        SLEEP_REQUEST.unlink(missing_ok=True)
        subprocess.run(['systemctl','reset-failed',UNIT],check=True,timeout=3,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    p=subprocess.run(['systemctl',action,'--no-block',UNIT],capture_output=True,text=True,timeout=3)
    if p.returncode:raise RuntimeError(p.stderr[-500:])

def read_object(path,limit=100000):
    fd=None
    try:
        fd=os.open(path,os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK)
        st=os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_mode&0o077 or st.st_size>limit:raise ValueError('unsafe state file')
        with os.fdopen(fd,'rb') as f:
            fd=None;raw=f.read(limit+1)
        if len(raw)>limit:raise ValueError('oversized state file')
        value=json.loads(raw)
        if not isinstance(value,dict):raise ValueError('state must be an object')
        return value,st.st_mtime_ns
    finally:
        if fd is not None:os.close(fd)

def read_status(boot):
    try:
        ui,stamp=read_object(STATUS)
        if ui.get('boot_id')!=boot or not isinstance(ui.get('settings',{}),dict):return {},None
        return ui,stamp
    except (OSError,ValueError):return {},None

def ui_fresh(ui,now,stamp_time):
    if ui.get('phase')!='display-active':return False
    value=ui.get('updated_monotonic')
    if value is None:return 0<=now-stamp_time<5  # Transitional compatibility with the previous renderer.
    return type(value) in (int,float) and now-5<value<=now+1

def observe(boot):
    p=subprocess.run(['systemctl','show',UNIT,'-p','ActiveState','--value'],capture_output=True,text=True,timeout=3)
    if p.returncode:raise RuntimeError('display unit observation failed')
    unit=p.stdout.strip();ui,stamp=read_status(boot)
    clean=not any(P('/sys/module',x).exists() for x in OWNED) and not P('/sys/kernel/dlt_iris_trial').exists()
    s=ui.get('settings',{})
    busy=not bool(ui) or bool(s.get('display_sleep_inhibited',s.get('busy') or s.get('power_pending') or s.get('power_action') or s.get('recovery_confirmation')))
    # Faulty touch traffic outside the usable rectangle must not keep OLED awake.
    inputs=(ui.get('started_monotonic',ui.get('started')),ui.get('inside_events')) if ui else None
    return unit,ui,stamp,clean,busy,inputs

def notify(text):
    address=os.environ.get('NOTIFY_SOCKET')
    if not address:return
    if address.startswith('@'):address='\0'+address[1:]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as s:s.sendto(text.encode(),address)

def main():
    import fcntl
    if os.geteuid()!=0:raise PermissionError('root required')
    RUN.mkdir(mode=0o700,exist_ok=True)
    if RUN.is_symlink() or RUN.stat().st_uid!=0 or RUN.stat().st_mode&0o077:raise RuntimeError('unsafe runtime directory')
    lock=os.open(RUN/'owner.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600);fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    sys.path.insert(0,'/opt/dlt-system-console')
    from console_power_key import Reader
    reader=Reader();boot=P('/proc/sys/kernel/random/boot_id').read_text().strip()
    cfg_error=''
    try:
        cfg=config(read_object(CONFIG,512)[0])
    except Exception as e:cfg={'auto_sleep':False,'idle_seconds':60};cfg_error=str(e)
    ctl=Controller(time.monotonic(),cfg);stop=[False];last_poll=0;stamp=None;stamp_time=0;last_state=None;last_state_write=-1;last_notify=0;pending_wake=False
    signal.signal(signal.SIGTERM,lambda *_:stop.__setitem__(0,True));signal.signal(signal.SIGINT,lambda *_:stop.__setitem__(0,True))
    if SOCKET.exists():
        if not SOCKET.is_socket() or SOCKET.stat().st_uid!=0:raise RuntimeError('unsafe existing socket')
        SOCKET.unlink()
    server=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);server.bind(str(SOCKET));os.chmod(SOCKET,0o600);server.listen(4);server.setblocking(False)
    unit='unknown';fresh=False;clean=False;busy=True;inputs=None;gestures=[]
    notify('READY=1\nSTATUS=Display-only supervisor ready; server suspend is never used')
    try:
        while not stop[0]:
            now=time.monotonic();gestures.extend(reader.events())
            for _ in range(4):
                try:client,_=server.accept()
                except BlockingIOError:break
                with client:
                    client.settimeout(.08)
                    try:
                        _,uid,_=struct.unpack('3i',client.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
                        if uid!=0:raise PermissionError('root peer required')
                        data=b''
                        while not data.endswith(b'\n') and len(data)<=512:
                            b=client.recv(513-len(data))
                            if not b:break
                            data+=b
                        if len(data)>512:raise ValueError('request too long')
                        v=json.loads(data);action=v.get('action')
                        if set(v)!={'action'} and action!='configure':raise ValueError('invalid request')
                        if action in ('sleep','wake'):
                            ctl.request(action,now,bool(reader.fd is not None and fresh),busy)
                            if action=='wake' and ctl.phase=='fault':pending_wake=True
                        elif action=='configure':
                            if set(v)!={'action','config'}:raise ValueError('invalid configure request')
                            new=config(v['config']);atomic(CONFIG,new);ctl.cfg=new;cfg_error='';ctl.last_activity=now
                            if not new['auto_sleep']:
                                ctl.desired='awake'
                                if ctl.phase=='fault':pending_wake=True
                        elif action!='status':raise ValueError('unknown action')
                        result={'ok':True,'phase':ctl.phase,'desired':ctl.desired,'config':ctl.cfg,'message':ctl.message,'power_key':reader.path,'ready':bool(reader.fd is not None and fresh),'local_busy':busy}
                    except Exception as e:result={'ok':False,'error':str(e)}
                    try:client.sendall((json.dumps(result)+'\n').encode())
                    except OSError:pass
            if now-last_poll>=1:
                last_poll=now
                try:
                    unit,ui,newstamp,clean,busy,inputs=observe(boot)
                    if newstamp!=stamp:stamp=newstamp;stamp_time=now
                    fresh=ui_fresh(ui,now,stamp_time)
                    if any(x in ('short','long') for x in gestures) and ctl.phase=='fault':pending_wake=True
                    action=ctl.tick(now,unit,fresh,clean,reader.fd is not None,inputs,busy,gestures);gestures=[]
                    if pending_wake:
                        if ctl.phase=='fault':action=ctl.retry_wake(now)
                        pending_wake=False
                    if action:command(action)
                    if ctl.phase=='fault' or ctl.desired=='awake':SLEEP_REQUEST.unlink(missing_ok=True)
                except Exception as e:ctl.state('fault',str(e));gestures=[]
            state={'boot':boot,'phase':ctl.phase,'desired':ctl.desired,'config':ctl.cfg,'config_error':cfg_error,'message':ctl.message,'power_key':reader.path,'unit':unit,'UI_fresh':fresh,'display_modules_released':clean,'idle_seconds':round(now-ctl.last_activity,1),'system_suspend_used':False,'local_busy':busy,'short_press_count':ctl.short_press_count,'last_gesture':ctl.last_gesture,'sleep_request_pending':ctl.desired=='asleep' and ctl.phase in ('awake','waking')}
            state['updated_monotonic']=now
            signature=(ctl.transition,ctl.phase,ctl.desired,reader.path,cfg_error,tuple(ctl.cfg.items()))
            if signature!=last_state or now-last_state_write>=2:
                atomic(RUN/'state.json',state);last_state_write=now
                if signature!=last_state:print(json.dumps(state,ensure_ascii=False),flush=True)
                last_state=signature
            if now-last_notify>=5:notify('WATCHDOG=1');last_notify=now
            time.sleep(.1)
    finally:
        reader.close();server.close();SOCKET.unlink(missing_ok=True);os.close(lock)

if __name__=='__main__':main()
