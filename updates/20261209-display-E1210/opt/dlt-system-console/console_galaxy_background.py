"""Bounded native-frame cache and clock-driven interpolated wallpaper playback.

Only three trusted decoded source frames are retained. No network, GPU context,
subprocess, unbounded preloading or frame writes. Source cadence is not claimed
to be newly rendered motion; presentation interpolates the existing assets.
"""
import pathlib,json,time,hashlib,math,io,collections,threading
from PIL import Image

class Background:
    def __init__(self,root,width,height):
        self.width,self.height=width,height;self.last_index=None
        self.last_image=Image.new('RGB',(width,height),'black')
        self.disabled=False;self.drawn=0;self.loads=0;self.decode_ms=0
        self.last_tick=None;self.override_frame=None;self.cache=collections.OrderedDict()
        self.presentation_fps=24;self.started=time.monotonic()
        self.lock=threading.Lock();self.stop_event=threading.Event();self.worker=None;self.underflows=0
        try:
            self.config=json.loads((pathlib.Path(root)/'galaxy-background.json').read_text())
            self.fps=float(self.config['fps']);self.frames=self.config['frames'];self.asset_root=pathlib.Path(self.config['asset_root'])
            if not 0<self.fps<=4 or not math.isfinite(self.fps) or not 1<=len(self.frames)<=400:raise ValueError('animation bounds')
            if self.asset_root!=pathlib.Path('/srv/dlt-state/ui-assets/deep-space-E1208'):raise ValueError('asset root')
            if not (1<=self.config['width']<=1080 and 1<=self.config['height']<=2340):raise ValueError('source dimensions')
            if self.asset_root.is_symlink() or self.asset_root.stat().st_uid!=0 or self.asset_root.stat().st_mode&0o022:raise ValueError('asset directory trust')
            for i,f in enumerate(self.frames):
                if f['file']!='frame-%03d.jpg'%i or len(f['sha256'])!=64 or not 0<f['bytes']<=2*1024**2:raise ValueError('frame manifest')
        except (OSError,ValueError,KeyError,TypeError):self.disable('configuration')
    def disable(self,reason):
        if not self.disabled:print(json.dumps({'event':'galaxy-background-fallback','reason':reason}),flush=True)
        self.disabled=True
        with self.lock:self.cache.clear()
    def index(self):return self.sample()[0]
    def sample(self):
        if self.disabled:return 0,0,0.0
        if self.override_frame is not None:
            i=int(self.override_frame)%len(self.frames);return i,i,0.0
        position=time.monotonic()*self.fps;i=int(position)%len(self.frames)
        return i,(i+1)%len(self.frames),position-math.floor(position)
    def tick(self):
        if self.disabled:return False
        self.start_worker()
        slot=int(time.monotonic()*self.presentation_fps) if self.override_frame is None else self.override_frame
        changed=slot!=self.last_tick;self.last_tick=slot;return changed
    def start_worker(self):
        if self.worker is None and not self.disabled and self.override_frame is None:
            self.worker=threading.Thread(target=self.prefetch_loop,name='wallpaper-decode',daemon=True);self.worker.start()
    def prefetch_loop(self):
        while not self.stop_event.is_set() and not self.disabled:
            i,j,_=self.sample()
            wanted=(i,j,(j+1)%len(self.frames))
            for index in dict.fromkeys(wanted):
                if self.stop_event.is_set() or self.disabled:break
                with self.lock:present=index in self.cache
                if not present:self.decode(index)
            with self.lock:
                for index in list(self.cache):
                    if index not in wanted:del self.cache[index]
            self.stop_event.wait(.05)
    def close(self):self.stop_event.set()
    def image_at(self,i):
        if self.disabled:return self.last_image
        with self.lock:im=self.cache.get(i)
        if im is not None:return im
        if self.override_frame is not None:return self.decode(i)
        self.start_worker();self.underflows+=1;return None
    def decode(self,i):
        try:
            begin=time.monotonic();f=self.frames[i];p=self.asset_root/f['file'];st=p.stat()
            if p.is_symlink() or st.st_uid!=0 or st.st_mode&0o022 or st.st_size!=f['bytes']:raise ValueError('asset trust')
            data=p.read_bytes()
            if hashlib.sha256(data).hexdigest()!=f['sha256']:raise ValueError('asset hash')
            with Image.open(io.BytesIO(data)) as source:
                if source.size!=(self.config['width'],self.config['height']):raise ValueError('frame size')
                im=source.convert('RGB').resize((self.width,self.height),Image.Resampling.BILINEAR)
            with self.lock:
                self.cache[i]=im
                while len(self.cache)>3:self.cache.popitem(last=False)
            self.loads+=1;self.decode_ms+=(time.monotonic()-begin)*1000
            self.last_index=i;self.last_image=im;return im
        except (OSError,ValueError,KeyError,TypeError,IndexError):
            self.disable('asset-unavailable-or-invalid');return self.last_image
    def image(self):
        i,j,alpha=self.sample();a=self.image_at(i)
        b=self.image_at(j)
        if a is None or b is None:return self.last_image
        return a if i==j or not alpha or self.disabled else Image.blend(a,b,alpha)
    def status(self):
        return {'enabled':not self.disabled,'fps':self.presentation_fps,'source_fps':getattr(self,'fps',0),
                'interpolation':'linear-between-trusted-source-frames','frame':self.last_index,
                'frame_loads':self.loads,'decoded_frames_cached':len(self.cache),'decode_total_ms':round(self.decode_ms,2),
                'decode_thread':bool(self.worker),'waiting_for_source_frames':self.underflows,
                'period_seconds':len(getattr(self,'frames',[]))/getattr(self,'fps',1),'panel_opacity':0,
                'panel_color':'transparent','panel_border_width':2}
