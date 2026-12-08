"""Native-mode wallpaper: scan two client-owned XRGB scenes, animate SDE alpha.

No modeset, clock changes or service privileges added. Never take another
client's plane. One event-tagged flip in flight. Idle/sleep owns no buffers.
"""
import ctypes as C, os, struct, select, fcntl, mmap, time, threading, collections, json
from pathlib import Path
class Stamp(C.Structure):
    _fields_=[('t',C.c_double),('alpha',C.c_uint32),('seq',C.c_uint32)]
from dlt_display_probe import ioctl as io
W,H=1080,2340
class Engine:
    def __init__(self,fd,crtc,basefb,mask,view):
        self.fd,self.crtc,self.basefb,self.view=fd,crtc,basefb,view
        self.lock=threading.Lock();self.stop=threading.Event();self.signal=threading.Event()
        self.overlay=None;self.gen=0;self.slots=[];self.active=();self.pending=();self.changed_hw=False
        self.error=None;self.flip=None;self.prep=None;self.snapshot=None;self.events=0;self.distinct=0;self.missed=0
        self.hist=collections.deque(maxlen=3600);self.last_seq=None;self.last_key=None;self.last_time=None;self.last_event=None
        self.started=time.monotonic();self.uploads=0;self.first_test=False;self.timestamp_clock=None
        try:
            self.lib=C.CDLL(str(Path(__file__).resolve().with_name('wall60_batch.so')))
            self.lib.batch.argtypes=[C.c_int,C.c_uint32,C.c_uint32,C.c_uint32,C.c_uint64,C.c_int,C.c_int,C.c_double,C.c_double,C.POINTER(Stamp)]
            for cap in (2,3):fcntl.ioctl(fd,0x4010640d,struct.pack('QQ',cap,1))
            n=io(fd,0xb5,'<QII',0,0,0)[1];assert 0<n<=96
            ids=(C.c_uint*n)();io(fd,0xb5,'<QII',C.addressof(ids),n,0)
            main=[];tops=[]
            for pid in ids:
                q=io(fd,0xb6,'<6IQ',pid,0,0,0,0,0,0)
                if not q[3]&mask:continue
                props=self.properties(pid)
                if q[1]==crtc and q[2]==basefb and props['type'][1]==1:main.append((pid,props))
                if q[1:3]==(0,0) and props['type'][1]==0 and 'multirect_mode' not in props:
                    formats=(C.c_uint*q[5])();io(fd,0xb6,'<6IQ',pid,0,0,0,0,q[5],C.addressof(formats))
                    if int.from_bytes(b'XR24','little') in formats:tops.append((pid,props))
            if len(main)!=1 or not tops:raise RuntimeError('no compatible free physical overlay')
            self.main,self.mp=main[0];self.top,self.tp=tops[0]
            if self.mp['zpos'][1]!=0 or self.tp['alpha'][1]!=255:raise RuntimeError('unexpected factory plane configuration')
            # Recognize the actual opaque enum, not a guessed downstream ABI.
            bp=self.tp['blend_op'][0];desc=io(fd,0xaa,'<QQII32sII',0,0,bp,0,bytes(32),0,0)
            assert 0<desc[6]<=32
            enum=(C.c_ubyte*(40*desc[6]))();io(fd,0xaa,'<QQII32sII',0,C.addressof(enum),bp,0,bytes(32),0,desc[6])
            modes={s.split(b'\0')[0].decode().lower():v for v,s in struct.iter_unpack('=Q32s',bytes(enum))}
            self.opaque=modes['opaque']
            for _ in range(5):self.allocate()
            self.publish(view.overlay_image)
            self.prep=threading.Thread(target=self.prepare,name='wall60-source',daemon=True)
            self.flip=threading.Thread(target=self.present,name='wall60-vblank',daemon=True)
            self.prep.start();self.flip.start()
        except BaseException:
            self.close();raise
    def properties(self,p):
        n=io(self.fd,0xb9,'<QQIIII',0,0,0,p,0xeeeeeeee,0)[2];assert 0<n<=128
        ps=(C.c_uint*n)();vs=(C.c_uint64*n)();io(self.fd,0xb9,'<QQIIII',C.addressof(ps),C.addressof(vs),n,p,0xeeeeeeee,0)
        return {io(self.fd,0xaa,'<QQII32sII',0,0,k,0,bytes(32),0,0)[4].split(b'\0')[0].decode():(k,v) for k,v in zip(ps,vs)}
    def allocate(self):
        _,_,_,_,handle,pitch,size=io(self.fd,0xb2,'<6IQ',H,W,32,0,0,0,0)
        s={'handle':handle,'fb':0,'map':None,'pitch':pitch,'key':None,'im':None};self.slots.append(s)
        if not (W*4<=pitch<=W*4+1024 and pitch*H<=size<=16*1024**2):raise RuntimeError('bad buffer dimensions')
        off=io(self.fd,0xb3,'<IIQ',handle,0,0)[2]
        s['map']=mmap.mmap(self.fd,size,flags=mmap.MAP_SHARED,prot=mmap.PROT_WRITE|mmap.PROT_READ,offset=off)
        s['fb']=io(self.fd,0xae,'<7I',0,W,H,pitch,32,24,handle)[0]
    def publish(self,obj):
        with self.lock:
            if obj is not self.overlay:self.overlay=obj;self.gen+=1;self.signal.set()
    def prepare(self):
        try:
            bg=self.view.background
            while not self.stop.is_set():
                if bg.disabled:raise RuntimeError('wallpaper validation failed')
                i,j,_=bg.sample()
                with self.lock:overlay=self.overlay;gen=self.gen
                if overlay is not None:
                    keys=[(gen,k) for k in (i,j,(j+1)%len(bg.frames))]
                    for key in keys:
                        if self.stop.is_set():return
                        with self.lock:
                            if gen!=self.gen:break
                            if any(s['key']==key for s in self.slots):continue
                            free=next((n for n,s in enumerate(self.slots) if n not in self.active+self.pending and s['key'] not in keys),None)
                            if free is None:break
                            s=self.slots[free];s['key']=None
                        source=bg.image_at(key[1])
                        if source is None:continue
                        im=source.copy();im.paste(overlay,(0,0),overlay)
                        data=im.tobytes('raw','BGRX',s['pitch'],1)
                        ptr=C.c_char.from_buffer(s['map']);C.memmove(C.addressof(ptr),data,len(data));del ptr
                        with self.lock:s['im']=im;s['key']=key;self.uploads+=1
                self.signal.wait(.018);self.signal.clear()
        except Exception as e:self.error='prepare: '+repr(e);self.stop.set()
    def atomic(self,rows,flags,tag=0):
        ids=[];counts=[];props=[];vals=[]
        for pid,pm,changes in rows:
            ids.append(pid);counts.append(len(changes))
            for name,value in changes.items():props.append(pm[name][0]);vals.append(value)
        arr=[(typ*len(vs))(*vs) for typ,vs in [(C.c_uint,ids),(C.c_uint,counts),(C.c_uint,props),(C.c_uint64,vals)]]
        io(self.fd,0xbc,'<II6Q',flags,len(ids),*[C.addressof(x) for x in arr],0,tag)
    def event(self,tag):
        p=select.poll();p.register(self.fd,select.POLLIN)
        if not p.poll(350):raise TimeoutError('KMS vblank event')
        data=os.read(self.fd,4096);k=0
        while k+8<=len(data):
            typ,n=struct.unpack_from('<II',data,k)
            if n<8 or k+n>len(data):raise RuntimeError('malformed DRM event')
            if typ==2 and n>=32:
                _,_,token,sec,usec,seq,crtc=struct.unpack_from('<IIQIIII',data,k)
                if token==tag and crtc in (0,self.crtc):return seq,sec+usec/1e6
            k+=n
        raise RuntimeError('missing owned completion')
    def present(self):
        try:
            bg=self.view.background;tag=0x60100000;prior=None;deadline=time.monotonic()
            while not self.stop.is_set():
                i,j,f=bg.sample();alpha=round(f*255)
                with self.lock:
                    ids={s['key']:n for n,s in enumerate(self.slots) if s['key'] is not None}
                    generation=self.gen
                    pair=(ids.get((generation,i)),ids.get((generation,j)))
                    if None in pair and self.active:
                        # While the refreshed text layer is prepared keep moving
                        # the previously visible scene, never count a frozen pair.
                        generation=self.slots[self.active[0]]['key'][0]
                        pair=(ids.get((generation,i)),ids.get((generation,j)))
                    if None not in pair:self.pending=pair
                if None in pair:
                    if time.monotonic()-(self.last_event or self.started)>4:raise RuntimeError('scene preparation timeout')
                    self.stop.wait(.003);continue
                a,b=(self.slots[n] for n in pair)
                full=not self.changed_hw
                changes={'alpha':alpha}
                if prior!=pair or full:changes['FB_ID']=b['fb']
                if full:changes.update(CRTC_ID=self.crtc,CRTC_X=0,CRTC_Y=0,CRTC_W=W,CRTC_H=H,SRC_X=0,SRC_Y=0,SRC_W=W<<16,SRC_H=H<<16,zpos=1,blend_op=self.opaque)
                rows=[(self.top,self.tp,changes)]
                if prior!=pair or full:rows.insert(0,(self.main,self.mp,{'FB_ID':a['fb']}))
                if full:self.atomic(rows,0x100);self.first_test=True
                tag+=1;self.atomic(rows,0x201,tag);self.changed_hw=True
                seq,ts=self.event(tag);now=time.monotonic()
                with self.lock:
                    self.active=pair;self.pending=();self.snapshot=(a['im'],b['im'],alpha)
                key=(i,j,alpha,generation)
                if seq and self.last_seq is not None and seq>self.last_seq:self.missed+=max(0,seq-self.last_seq-1)
                self.timestamp_clock='kernel' if ts>0 else 'monotonic-event-receipt'
                ts=ts or now
                if self.last_time is not None:self.hist.append(round((ts-self.last_time)*1000,3))
                self.events+=1;self.distinct+=int(key!=self.last_key)
                self.last_key=key;self.last_time=ts;self.last_seq=seq;self.last_event=now;prior=pair
                # Up to eight tagged completions without Python's GIL; only the
                # already-owned overlay alpha may change inside this interval.
                buf=(Stamp*8)();tag+=1
                n=self.lib.batch(self.fd,self.top,self.tp['alpha'][0],self.crtc,tag,i,len(bg.frames),bg.fps,now,buf)
                if n<0:raise OSError(-n,'native alpha event')
                tag+=n
                for rec in buf[:n]:
                    k=(i,j,rec.alpha,generation)
                    self.hist.append(round((rec.t-self.last_event)*1000,3))
                    self.distinct+=int(k!=self.last_key);self.last_key=k;self.events+=1
                    self.last_event=rec.t;self.last_time=rec.t;self.last_seq=rec.seq
                if n:
                    with self.lock:self.snapshot=(a['im'],b['im'],buf[n-1].alpha)
        except Exception as e:self.error='present: '+repr(e);self.stop.set()
    def preview(self):
        from PIL import Image
        with self.lock:s=self.snapshot
        if s is None:return None
        im=Image.blend(s[0],s[1],s[2]/255)
        return ('P6\n%d %d\n255\n'%(W,H)).encode()+im.tobytes()
    def status(self):
        h=sorted(self.hist.copy())
        return dict(backend='SDE two-plane constant-alpha',target_fps=60,source_fps=2,events=self.events,distinct=self.distinct,
            missed_vblanks=self.missed if self.last_seq else None,last_seq=self.last_seq or None,event_time=self.last_time,event_clock=self.timestamp_clock,test_only_passed=self.first_test,
            p50_ms=h[len(h)//2] if h else None,p95_ms=h[int(len(h)*.95)] if h else None,uploads=self.uploads,error=self.error)
    def close(self):
        self.stop.set();self.signal.set()
        for t in (self.flip,self.prep):
            if t is not None and t.is_alive():t.join(2)
            if t is not None and t.is_alive():raise RuntimeError('display worker did not quiesce')
        if self.changed_hw:
            old={k:self.tp[k][1] for k in ('FB_ID','CRTC_ID','zpos','alpha','blend_op','SRC_X','SRC_Y','SRC_W','SRC_H','CRTC_X','CRTC_Y','CRTC_W','CRTC_H')}
            self.atomic([(self.main,self.mp,{'FB_ID':self.basefb}),(self.top,self.tp,old)],0);self.changed_hw=False
        for s in self.slots:
            if s['fb']:io(self.fd,0xaf,'<I',s['fb'])
            if s['map'] is not None:s['map'].close()
            io(self.fd,0xb4,'<I',s['handle'])
        self.slots.clear()
