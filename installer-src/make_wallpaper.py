from pathlib import Path
import math,random,hashlib,json
from PIL import Image,ImageDraw,ImageFilter
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def artwork(dest):
    # Original code-generated nebula; no Steam/Wallpaper Engine artwork.
    rng=random.Random(1211);stars=[(rng.randrange(540),rng.randrange(1170),rng.choice([1,1,1,2]),rng.uniform(0,6.28)) for _ in range(220)]
    fs=[]
    for n in range(200):
        p=n*2*math.pi/200;small=Image.new('RGB',(135,293));pix=small.load()
        for y in range(293):
            for x in range(135):
                a=math.exp(-((x-67-18*math.sin(y*.023+p))**2/550+(y-155)**2/18000))
                b=math.exp(-((x-64+30*math.sin(y*.018-p))**2/950+(y-130)**2/12000))
                k=.75+.25*math.sin(x*.06+y*.027+p)
                pix[x,y]=(int(4+42*a*k+12*b),int(6+15*a+10*b*k),int(14+70*b*k+45*a))
        im=small.resize((540,1170),Image.Resampling.BILINEAR);d=ImageDraw.Draw(im)
        for x,y,r,ph in stars:
            c=int(135+65*math.sin(p+ph));d.ellipse((x,y,x+r,y+r),fill=(c,c,min(255,c+35)))
        f=dest/('frame-%03d.jpg'%n);f.parent.mkdir(parents=True,exist_ok=True);im.save(f,quality=86,optimize=True)
        fs.append({'file':f.name,'sha256':sha(f),'bytes':f.stat().st_size})
    return {'fps':2,'width':540,'height':1170,'asset_root':'/srv/dlt-state/ui-assets/deep-space-E1208','frames':fs,
            'source':'Original procedural nebula generated for this project, E1211','brightness':0.78,'panel_opacity':0,'panel_border_width':2}

if __name__=='__main__':
 import argparse
 p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args()
 if a.output.exists():raise SystemExit('Use a new empty output path')
 config=artwork(a.output)
 (a.output/'galaxy-background.json').write_text(json.dumps(config,indent=2)+'\n')
