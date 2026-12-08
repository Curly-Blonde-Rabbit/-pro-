"""Persistent local-only scanout service. Does not reboot or configure networks."""
import pathlib,os,sys,json,time,subprocess,signal,fcntl,socket,hashlib,traceback,errno
ROOT=pathlib.Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'vendor'))
import dlt_console_scanout as scanout
from system_console_renderer import SystemConsole
import console_settings_backend as settings_backend
from console_settings_model import Settings
from console_settings_view import View
from console_ui_control import Channel
from console_power_key import Reader as PowerKeyReader

RUN=pathlib.Path('/run/dlt-system-console')
STATUS=pathlib.Path('/sys/kernel/dlt_iris_trial/status')
CONTROL=pathlib.Path('/sys/kernel/dlt_iris_trial/control')
OWNED=[]
from console_display_lifecycle import DisplayLifecycle
ESD_LEASE=None
PAGE='home'
SNAPSHOT={}
last_tick=0
last_poll=0
poll_failures=0
last_frame_state=None
ready=False
APP=Settings(settings_backend)
UI_CHANNEL=None
SETTINGS_VIEW=None
BOOT_CONTEXT={}
POWER_KEY=None
ADOPT_ORPHAN=False
SERVICE_STARTED=time.monotonic()

def emit(**v):print(json.dumps(v,ensure_ascii=False),flush=True)
def command(argv,timeout=12):
    p=subprocess.run(argv,capture_output=True,text=True,timeout=timeout)
    if p.returncode:raise RuntimeError({'argv':argv,'exit':p.returncode,'stderr':p.stderr[-1000:]})
    return p.stdout.strip()
def notify(text):
    address=os.environ.get('NOTIFY_SOCKET')
    if not address:return
    if address.startswith('@'):address='\0'+address[1:]
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as s:s.sendto(text.encode(),address)
def control(action):
    data=(action+'\n').encode('ascii')
    fd=os.open(CONTROL,os.O_WRONLY|os.O_CLOEXEC)
    try:
        if os.write(fd,data)!=len(data):raise RuntimeError('short control write')
    except OSError as exc:
        # Preserve actual bridge response BEFORE module cleanup removes sysfs.
        # This is a passive shadow-state read, not another MIPI/I2C command.
        try:details=bridge_status()
        except Exception as read_error:details={'read_error':type(read_error).__name__}
        emit(event='bridge-control-error',action=action,errno=exc.errno,bridge=details,monotonic=time.monotonic())
        raise
    finally:os.close(fd)
def bridge_status():
    return dict(item.split('=',1) for item in STATUS.read_text().strip().split())
def touch_suspend(value):
    paths=list(pathlib.Path('/sys/bus/i2c/devices/3-0020/input').glob('input*/suspend'))
    if len(paths)!=1:raise RuntimeError('missing or ambiguous touch control')
    p=paths[0]
    if (p.parent/'name').read_text().strip()!='dlt_synaptics_dsx':raise RuntimeError('wrong touch target')
    p.write_text('1\n' if value else '0\n')


def orphan_eligible(loaded,boot,lease,status,states,holders):
    expected={'dlt_dsi_parent_guard','dlt_stock_dsi_clock_adapter','dlt_iris_live','dlt_dsx'}
    return (set(loaded)==expected and lease.get('schema')==1 and
            lease.get('boot_id')==boot and lease.get('original_mode') in ('reg_read','te_signal_check') and
            all(states.get(n)=='live' and not holders.get(n) for n in expected) and
            all(status.get(k)==v for k,v in {'armed':'1','initialized':'1','rc':'0','init_rc':'0','state':'2','panel_status_rc':'0','panel_power':'156'}.items()))

def preflight():
    global BOOT_CONTEXT,ADOPT_ORPHAN
    manifest=json.loads((ROOT/'manifest.json').read_text())
    if os.uname().release!=manifest['kernel_release'] or os.uname().version!=manifest['kernel_version']:
        raise RuntimeError('kernel changed: display modules must be revalidated')
    for name,digest in manifest['files'].items():
        p=ROOT/name
        if p.is_symlink() or p.stat().st_uid!=0 or p.stat().st_mode&0o022:
            raise RuntimeError('untrusted owner/mode '+name)
        if hashlib.sha256(p.read_bytes()).hexdigest()!=digest:raise RuntimeError('file hash mismatch '+name)
    boot=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    from console_boot_context import inspect_context
    BOOT_CONTEXT=inspect_context()
    APP.runtime_mode=BOOT_CONTEXT['mode']
    # This is a LOCAL console: broken/offline networking must not suppress it.
    # Service ordering puts SSH first, but GUI never starts/stops/reconfigures it.
    p=subprocess.run(['systemctl','is-active','ssh'],capture_output=True,text=True,timeout=3)
    if p.returncode:emit(event='SSH-not-active-local-console-still-available')
    names=['dlt_dsi_parent_guard','dlt_stock_dsi_clock_adapter','dlt_iris_live','dlt_dsx']
    loaded=[name for name in names if pathlib.Path('/sys/module',name).exists()]
    if loaded:
        # A crashed userspace renderer may leave the validated modules live.
        # Adopt only a complete same-boot stack with a trusted lease and real
        # panel response. DRM scanout separately refuses an existing framebuffer.
        lease=DisplayLifecycle().read_lease()
        status=bridge_status()
        states={name:(pathlib.Path('/sys/module',name)/'initstate').read_text().strip() for name in loaded}
        holders={name:[p.name for p in (pathlib.Path('/sys/module',name)/'holders').iterdir()] for name in loaded}
        if not orphan_eligible(loaded,boot,lease,status,states,holders):
            raise RuntimeError('loaded display stack cannot be safely adopted')
        ADOPT_ORPHAN=True
    return boot

def load_module(name,filename,*parameters):
    command(['insmod',str(ROOT/'modules'/filename),*parameters])
    OWNED.append(name)
    emit(event='display-module-loaded',module=name,monotonic=time.monotonic())
def load_stack():
    symbols={}
    upload_names=('dsi_display_clk_ctrl','dsi_display_cmd_engine_enable','dsi_display_cmd_engine_disable')
    for line in pathlib.Path('/proc/kallsyms').read_text().splitlines():
        p=line.split()
        if len(p)>2 and p[2] in ('clk_prepare_lock','clk_prepare_unlock','__clk_lookup')+upload_names:symbols[p[2]]='0x'+p[0]
    if not all(int(symbols.get(n,'0'),16) for n in ('clk_prepare_lock','clk_prepare_unlock','__clk_lookup')):raise RuntimeError('missing clock symbols')
    load_module('dlt_dsi_parent_guard','dlt_dsi_parent_guard.ko',
                'lock_fn_addr='+symbols['clk_prepare_lock'],
                'unlock_fn_addr='+symbols['clk_prepare_unlock'],
                'lookup_fn_addr='+symbols['__clk_lookup'])
    load_module('dlt_dsi_parent_fix','dlt_dsi_parent_fix.ko',
                'lookup_fn_addr='+symbols['__clk_lookup'],'apply=1')
    command(['rmmod','dlt_dsi_parent_fix']);OWNED.remove('dlt_dsi_parent_fix')
    load_module('dlt_stock_dsi_clock_adapter','dlt_stock_dsi_clock_adapter.ko','apply=1')
    upload=[]
    if all(int(symbols.get(n,'0'),16) for n in upload_names):
        upload=['upload_clock_addr='+symbols[upload_names[0]],'upload_enable_addr='+symbols[upload_names[1]],'upload_disable_addr='+symbols[upload_names[2]]]
    else:emit(event='display-upload-session-unavailable',fallback='legacy verified transport')
    load_module('dlt_iris_live','dlt_iris_live.ko','allow_test=1','preserve_existing_power=1',*upload)

def start_display(fd,crtc,fb):
    global ready,last_poll
    if not ADOPT_ORPHAN:
        for attempt in range(2):
            try:
                control('initialize');break
            except OSError as exc:
                failed=bridge_status()
                # The verified bridge fail path releases its GPIO ownership and
                # locks; a fresh initialize resets bridge/panel and engine state.
                # Retry ONCE, only a completed ETIMEDOUT with failed/uninitialized
                # engine. Never retry a partial initialized or arbitrary error.
                if attempt or exc.errno!=errno.ETIMEDOUT or failed.get('initialized')!='0' or failed.get('state')!='3':raise
                emit(event='display-init-bounded-retry',attempt=2,reason='IRIS-initialize-timeout',bridge=failed,monotonic=time.monotonic())
                notify('WATCHDOG=1\nSTATUS=Retrying only display initialization once')
                time.sleep(.2)
    s=bridge_status()
    if s.get('init_rc')!='0' or s.get('panel_status_rc')!='0' or s.get('panel_power')!='156':
        raise RuntimeError('panel failed initial status '+str(s))
    # Keep the previous/default dark level until a valid frame is committed.
    # Shared panel rails are off before SETCRTC. Only probe DSX now, after
    # rails and OLED/IRIS resets are complete; early module load times out.
    if not ADOPT_ORPHAN:
        load_module('dlt_dsx','dlt_dsx.ko','allow_bind=1')
        touch_suspend(False)
    # On adoption do not reset/rebind the existing touch IRQ or panel rails.
    # Touch health is reported independently; display recovery is not a claim
    # that a previously timing-out I2C touch controller has been repaired.
    scanout.submit_frame(fd,crtc,fb)
    # Initialization resets the IRIS/panel path AFTER SETCRTC. Recommit the
    # prepared image and allow two native frame periods before enabling light.
    # No new MIPI commands, module changes or panel timing changes are used.
    time.sleep(2/60)
    actual=scanout.ioc(fd,0xa1,'<Q7I68s',0,0,crtc,0,0,0,0,0,b'\0'*68)
    if actual[3]!=fb or actual[7]!=1:
        raise RuntimeError('first frame readback invalid; refusing brightness')
    scanout.submit_frame(fd,crtc,fb)
    time.sleep(2/60)
    emit(event='first-frame-before-brightness',framebuffer=fb,crtc_fb_readback=actual[3],crtc_mode_valid=actual[7],monotonic=time.monotonic())
    control('brightness64')
    ready=True;last_poll=time.monotonic()
    notify('READY=1\nWATCHDOG=1\nSTATUS=Local display active; panel status 0x9c')
    emit(event='display-ready',bridge=s,visual_inspection_confirmed=False,monotonic=time.monotonic(),startup_seconds=round(time.monotonic()-SERVICE_STARTED,3))

def stop_display():
    global ready
    ready=False
    notify('STOPPING=1\nSTATUS=Stopping only local display')
    try:
        if pathlib.Path('/sys/module/dlt_dsx').exists():touch_suspend(True)
    finally:
        if CONTROL.exists():control('stop')

def snapshot():
    from console_home_metrics import snapshot as home_snapshot
    return home_snapshot()

def touch_event(kind,x,y):
    APP.pointer(kind,x,y,origin='physical-phone')


def delegated_short_power_key():
    # The independent physical reader owns hardware sleep; never inject a key.
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
            s.settimeout(.3);s.connect('/run/dlt-display-power/control.sock')
            s.sendall(b'{"action":"status"}\n')
            state=json.loads(s.recv(1024))
            return bool(state.get('ok') and state.get('power_key'))
    except (OSError,ValueError):return False


def requested_hardware_sleep():
    # Check from the UI thread, before accepting any further button action.
    # Do not kill a thread midway through Wi-Fi/admin/recovery configuration.
    if time.monotonic()-getattr(requested_hardware_sleep,'last',0)<.25:return False
    requested_hardware_sleep.last=time.monotonic()
    path=pathlib.Path('/run/dlt-display-power/sleep-request.json')
    try:
        st=path.lstat()
        if path.is_symlink() or st.st_uid!=0 or st.st_mode&0o077 or st.st_size>512:return False
        value=json.loads(path.read_text())
        if value.get('boot')!=BOOT_CONTEXT.get('boot_id') or not 0<value.get('deadline_monotonic',0)-time.monotonic()<=60:
            path.unlink();return False
        if APP.display_sleep_inhibited():return False
        # Clear sensitive input and pending confirmation rather than replay it.
        APP.password='';APP.pointer_start=None;APP.power_action=None
        path.unlink();return True
    except FileNotFoundError:return False
    except (OSError,ValueError,TypeError):return False

def tick(state):
    global last_tick,last_poll,poll_failures,SNAPSHOT,last_frame_state
    if requested_hardware_sleep():
        emit(event='hardware-sleep-ready',busy=False);raise SystemExit(0)
    changed=APP.poll()
    if SETTINGS_VIEW is not None and not APP.screen_blank:
        changed=SETTINGS_VIEW.animation_tick() or changed
        state['galaxy_background']=SETTINGS_VIEW.background_status()
    if POWER_KEY is not None:
        for kind in POWER_KEY.events():
            if kind=='short' and delegated_short_power_key():
                emit(event='physical-power-key-delegated',kind=kind);continue
            APP.power_event(kind,'physical-power-key');emit(event='physical-power-key',kind=kind,screen_blank=APP.screen_blank);changed=True
        state['physical_power_key']=POWER_KEY.path
    if UI_CHANNEL is not None:
        for event in UI_CHANNEL.receive():
            if event['type']=='tap':APP.tap(event['x'],event['y'])
            elif event['type']=='key':APP.key(event['key'])
            elif event['type']=='swipe':APP.swipe(event['direction'])
            changed=True
    revision=APP.revision
    if getattr(tick,'last_revision',None)!=revision:
        tick.last_revision=revision;changed=True
    state.update(settings=APP.public_state(),page=APP.page,boot_context=BOOT_CONTEXT)
    state.pop('last_touch',None)
    now=time.monotonic()
    if now-last_tick<2:return changed
    last_tick=now
    notify('WATCHDOG=1')
    if ready and now-last_poll>=15:
        last_poll=now
        try:
            control('status');s=bridge_status()
            if s.get('panel_status_rc')!='0' or s.get('panel_power')!='156':raise RuntimeError(str(s))
            poll_failures=0
        except (OSError,RuntimeError) as exc:
            poll_failures+=1;emit(event='panel-health-failure',count=poll_failures,error=repr(exc))
            if poll_failures>=2:raise RuntimeError('panel failed twice; stop display only')
    try:SNAPSHOT=snapshot()
    except Exception:pass  # A transient status lookup must not tear down the screen.
    marker=(APP.page,json.dumps(SNAPSHOT,sort_keys=True))
    changed=changed or marker!=last_frame_state;last_frame_state=marker
    state.update(resident=True,ui_style='system-console',page=APP.page,modules=SNAPSHOT,
                 privileged_actions_connected=True,device_grants_connected=True,network_settings_connected=True,
                 panel_health_failures=poll_failures)
    return changed

class Renderer(SystemConsole):
    def hardware_view(self):return SETTINGS_VIEW
    def draw(self,mem,pitch,state,touch_ready=False):
        SETTINGS_VIEW.draw(mem,pitch,APP,SNAPSHOT)

console=SystemConsole()
def main():
    global UI_CHANNEL,SETTINGS_VIEW,POWER_KEY,ESD_LEASE
    RUN.mkdir(mode=0o700,exist_ok=True)
    lease=os.open(RUN/'service.lock',os.O_CREAT|os.O_RDWR,0o600)
    fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
    def interrupted(*_):raise SystemExit(0)
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGINT,interrupted)
    try:
        boot=preflight();emit(event='preflight-passed',boot_id=boot,monotonic=time.monotonic())
        ESD_LEASE=DisplayLifecycle()
        if ADOPT_ORPHAN:
            emit(event='orphan-display-adopted',lease=ESD_LEASE.read_lease(),module_reload=False)
        else:
            emit(event='native-ESD-ownership',lease=ESD_LEASE.acquire())
        SETTINGS_VIEW=View(ROOT)
        emit(event='display-view-prepared',monotonic=time.monotonic())
        UI_CHANNEL=Channel()
        POWER_KEY=PowerKeyReader()
        if ADOPT_ORPHAN:
            OWNED.extend(['dlt_dsi_parent_guard','dlt_stock_dsi_clock_adapter','dlt_iris_live','dlt_dsx'])
        else:
            load_stack()
        scanout.RoundedPanel=Renderer
        scanout.DISPLAY_START_HOOK=start_display
        scanout.DISPLAY_STOP_HOOK=stop_display
        scanout.DISPLAY_EVENT_HOOK=touch_event
        scanout.DISPLAY_TICK_HOOK=tick
        sys.argv=[str(ROOT/'dlt_console_scanout.py'),'--resident','--duration','60']
        scanout.main()
    finally:
        if POWER_KEY is not None:POWER_KEY.close()
        if UI_CHANNEL is not None:UI_CHANNEL.close()
        errors=[]
        for module in reversed(OWNED):
            try:command(['rmmod',module],20)
            except Exception as exc:errors.append({'module':module,'error':repr(exc)})
        if ESD_LEASE is not None:
            try:emit(event='native-ESD-restored',result=ESD_LEASE.restore())
            except Exception as exc:errors.append({'ESD_restore':repr(exc)})
        emit(event='display-service-cleanup',errors=errors)
        os.close(lease)
        if errors:raise RuntimeError('display module cleanup incomplete')
if __name__=='__main__':
    try:main()
    except Exception as exc:
        emit(event='display-service-failed',error=repr(exc),traceback=traceback.format_exc())
        raise SystemExit(1)
