"""Optional, manifest-covered userspace SIMD compositor. Pillow is the fallback."""
import ctypes,pathlib,math,json

class Blitter:
    def __init__(self):
        self.available=False
        try:
            self.lib=ctypes.CDLL(str(pathlib.Path(__file__).with_name('wallpaper_blend.so')))
            self.lib.dlt_blend_abi.argtypes=[];self.lib.dlt_blend_abi.restype=ctypes.c_uint
            if self.lib.dlt_blend_abi()!=1:raise ValueError('blend ABI')
            self.function=self.lib.dlt_blend
            self.function.argtypes=[ctypes.c_void_p,ctypes.c_char_p,ctypes.c_char_p,ctypes.c_size_t,ctypes.c_uint]
            self.function.restype=ctypes.c_int;self.available=True
        except (OSError,AttributeError,ValueError):
            print(json.dumps({'event':'wallpaper-blend-fallback','mode':'Pillow'}),flush=True)
    def blend(self,mem,a,b,alpha):
        if not self.available:raise RuntimeError('native compositor unavailable')
        if not isinstance(a,bytes) or not isinstance(b,bytes) or len(a)!=len(b) or not 0<len(a)<=32*1024**2 or len(mem)<len(a):raise ValueError('blend buffers')
        if not isinstance(alpha,(int,float)) or not math.isfinite(alpha) or not 0<=alpha<=1:raise ValueError('blend weight')
        target=(ctypes.c_ubyte*len(a)).from_buffer(mem)
        rc=self.function(target,a,b,len(a),round(alpha*256))
        if rc:raise RuntimeError('native compositor rejected frame')
