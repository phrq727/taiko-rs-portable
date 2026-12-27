"""Bake chart time in 25 ms steps. The PSP only reads the current frame."""
import bisect
import colorsys
import json
import math
import struct
import subprocess
from collections import defaultdict


class FrameBank:
    """Keep one offset per 25 ms tick, sharing only byte-identical records."""
    def __init__(self):
        self.data = bytearray()
        self.offsets = []
        self.positions = {}

    def append(self, record):
        record = bytes(record)
        if record not in self.positions:
            self.positions[record] = len(self.data)
            self.data.extend(record)
        self.offsets.append(self.positions[record])

    def encode(self, images, end):
        count = len(self.offsets)
        return (struct.pack("<4sIII", b"FX05", count, len(images), end)
                + struct.pack(f"<{count}I", *self.offsets) + images + self.data)

U = 272/480
LIMIT = 6*1024*1024
SHAPES = ["spiral","zigzag","loop","uturn","meadow","elbow"]
FIELD = set("x y rotation zoom stretch_x stretch_y flip scroll flash fade lane_fade blackout backdrop chroma glitch shake echo echo_fade echo_zoom echo_x echo_y echo_rot vignette wash wash_hue drum kaleido slices slice_y slice_x".split())
PROPS = set("dx dy scale hidden opacity stretch_x stretch_y swirl tint tint_hue".split())
MULT = {"scale","opacity","stretch_x","stretch_y"}


def ease(kind,x):
    if x<=0 or x>=1:
        return float(x>=1)
    if kind=="step": return 0
    if not kind or kind=="linear": return x
    if kind.startswith(("quad","cubic")):
        n = 2 if kind.startswith("quad") else 3
        if kind.endswith("in_out"):
            return (2*x)**n/2 if x<.5 else 1-(2-2*x)**n/2
        return x**n if kind.endswith("in") else 1-(1-x)**n
    if kind=="sine_in": return 1-math.cos(x*math.pi/2)
    if kind=="sine_out": return math.sin(x*math.pi/2)
    if kind=="sine_in_out": return (1-math.cos(x*math.pi))/2
    if kind=="back_out": return 1+2.70158*(x-1)**3+1.70158*(x-1)**2
    if kind=="back_in": return 2.70158*x**3-1.70158*x**2
    if kind=="elastic_out": return 1-2**(-10*x)*math.cos(x*math.tau/.3)
    if kind=="bounce_out":
        for end,mid,b in [(1,0,0),(2,1.5,.75),(2.5,2.25,.9375),(3,2.625,.984375)]:
            if x*2.75<end: return (x*2.75-mid)**2+b
    return x


def value(track,t,default=0):
    keys = track.get("keys",[])
    if not keys: return default
    i = bisect.bisect_right(keys,t,key=lambda k:k["t"])
    if not i or i==len(keys): return keys[i-1 if i else 0]["v"]
    a,b = keys[i-1:i+1]
    return a["v"]+(b["v"]-a["v"])*ease(a.get("ease"),(t-a["t"])/(b["t"]-a["t"]))


def properties(group,t,beats_left):
    result = {p:value(track,t,int(p in MULT)) for p,track in group.get("tracks",{}).items()}
    for p,track in group.get("before",{}).items():
        near = value(track,beats_left,int(p in MULT))
        song = result.get(p,int(p in MULT))
        if p in MULT: result[p] = song*near
        elif p=="hidden": result[p] = max(song,near)
        elif p=="tint_hue": result[p] = near
        else: result[p] = song+near
    return result


def clip_value(c,t,beat):
    a,b = c["start"],c["end"]
    amount = c.get("amount",0)
    curve = c.get("ease","linear")
    moments = c["_events"]
    if moments is None:
        fin,fout = c["_fade"]
        left = ease(curve,(min(b,t)-a)/fin) if fin else 1
        right = ease(curve,(b-t)/fout) if fout and not c.get("keep") else 1
        return amount*min(left,right)
    i = bisect.bisect_right(moments,t)-1
    if i<0: return 0
    m = moments[i]
    duration = max(1,c.get("length",1)*beat(m))
    x = ease(curve,(t-m)/duration)
    if c.get("motion")=="swing":
        side = -1 if i%2 else 1
        start = -side if i else 0
        if t>=b:
            x = ease(curve,(b-m)/duration)
            if not c.get("keep"): amount *= 1-ease(curve,(t-b)/duration)
        return amount*(start+(side-start)*x)
    if c.get("motion")=="step": return amount*(i+x) if t<b or c.get("keep") else 0
    return amount*(1-x)


def rgb565(c):
    return ((c>>19)&31)|((c>>5)&2016)|((c<<8)&63488)


def hue(angle):
    r,g,b = colorsys.hsv_to_rgb(angle%360/360,1,1)
    return int(r*31)+int(g*63)*32+int(b*31)*2048


def sprite(layer,folder,local,font):
    show = layer["show"]
    if show["kind"]=="picture":
        path = local(folder,show["file"])
        raw = subprocess.check_output(["ffmpeg","-v","error","-nostdin","-protocol_whitelist","file",
            "-i",str(path),"-frames:v","1","-vf","scale=320:320:force_original_aspect_ratio=decrease",
            "-pix_fmt","rgba","-f","image2pipe","-vcodec","pam","-"])
        header,body = raw.split(b"ENDHDR\n",1)
        data = dict(line.split() for line in header.splitlines()[1:])
        w,h = int(data[b"WIDTH"]),int(data[b"HEIGHT"])
        pixels = bytearray()
        for r,g,b,a in struct.iter_unpack("4B",body):
            pixels.extend(struct.pack("<H",r//16+16*(g//16)+256*(b//16)+4096*(a//16)))
        return w,h,pixels
    if show["kind"]!="text": raise ValueError(show["kind"])
    lines = show["text"][:120].splitlines() or [" "]
    cols = [b"".join(font.get(ord(c),font[63])[:5 if ord(c)<1200 else 7]+b"\0" for c in line) for line in lines]
    w,h = max(1,max(map(len,cols))),len(cols)*8-1
    c = layer.get("colour",0xffffff)
    ink = struct.pack("<H",0xf000+((c>>20)&15)+((c>>8)&240)+((c&240)<<4))
    pixels = bytearray(w*h*2)
    for i,line in enumerate(cols):
        for x,col in enumerate(line):
            for y in range(7):
                if col & (1<<y):
                    pos = ((i*8+y)*w+(w-len(line))//2+x)*2
                    pixels[pos:pos+2] = ink
    return w,h,pixels


def path_point(path,t,progress):
    # Match PathTable: sixteen samples per Catmull-Rom segment, travelled by arc length.
    if "_curve" not in path:
        pts = [[0,0]]
        for point in reversed(path["points"]):
            if point!=pts[-1]: pts.append(point)
        curve = [pts[0]]
        distance = [0.]
        for i in range(len(pts)-1):
            a,b,c,d = (pts[max(0,min(len(pts)-1,i+j))] for j in [-1,0,1,2])
            for step in range(1,17):
                u=step/16
                xy = [b[k]+.5*u*(c[k]-a[k]+u*(2*a[k]-5*b[k]+4*c[k]-d[k]+u*(3*(b[k]-c[k])+d[k]-a[k]))) for k in (0,1)]
                distance.append(distance[-1]+math.dist(curve[-1],xy))
                curve.append(xy)
        path["_curve"] = curve,distance
    curve,distance = path["_curve"]
    if len(curve)<2: return (0,0)
    target = value(path.get("pace",{}),progress,progress)*distance[-1]
    if progress>1: target=distance[-1]+(progress-1)*687
    if progress<0: target=progress*687
    i = max(1,min(len(curve)-1,bisect.bisect_right(distance,target)))
    u = (target-distance[i-1])/max(.000001,distance[i]-distance[i-1])
    return [curve[i-1][k]*(1-u)+curve[i][k]*u for k in (0,1)]


def short(x):
    return max(-32768,min(32767,round(x)))


def bake(text,notes,folder,local,font,scroll_samples=None,visual_notes=()):
    g = json.loads(text.split("[Gimmick]",1)[1].strip().splitlines()[0]) if "[Gimmick]" in text else {}
    timing = []
    section = ""
    for line in text.splitlines():
        if line.startswith("["): section=line
        elif section=="[TimingPoints]" and "," in line and not line.startswith("//"):
            f = line.split(",")
            timing.append((float(f[0]),float(f[1]),int(f[7])&1 if len(f)>7 else 0))
    timing.sort(key=lambda v:v[0])
    beats = [(t,b) for t,b,k in timing if b>0] or [(0,500)]
    def beat(t):
        return max(1,beats[max(0,bisect.bisect_right(beats,(t,math.inf))-1)][1])
    times = [n[0]-23 for n in notes]
    groups = {round(t):group for group in g.get("groups",[]) for t in group.get("notes",[])}
    targets = [groups.get(t) for t in times]
    fake_notes = sorted([*g.get("fakes",[]), *visual_notes],key=lambda x:x["t"])
    fake_times = [n["t"] for n in fake_notes]
    shared = g.get("scroll",{})
    def scroll_x(t):
        j = max(0,min(len(scroll)-2,int(t/25)))
        return scroll[j]+(scroll[j+1]-scroll[j])*(t/25-j)

    clips = sorted(g.get("clips",[]),key=lambda c:c["start"])
    images = bytearray()
    cache = {}
    unsupported = set(g.keys())-{"field","groups","marks","clips","scroll","fakes"}
    unsupported |= set(g.get("field",{}))-FIELD
    for c in clips:
        a,b = c["start"],c["end"]
        what = c["what"]
        if what not in FIELD|{"notes.opacity","layer","copy.show","copy.y","copy.lane_fade","copy.x","copy.turn","copy.zoom","notes.stretch_x","notes.stretch_y"} and what not in ["lane."+name for name in SHAPES]:
            unsupported.add(what)
        when = c.get("when",{"kind":"span"})
        mode = when["kind"]
        c["_fade"] = [c.get(key,0)*beat(a) for key in ("fade_in","fade_out")]
        moments = None
        if mode=="beats":
            m,moments = a,[]
            while m<b and len(moments)<50000:
                moments.append(m)
                m += max(1,beat(m)*when.get("every",1))
        elif mode=="notes":
            which = when.get("notes","all")
            moments = [t for t,(_,_,_,k) in zip(times,notes) if a<=t<b and
                       (which=="all" or (which=="big" and k&4) or (which=="dons" and k%2==0) or (which=="kats" and k%2))]
        elif mode!="span":
            unsupported.add(mode)
            moments = []
        c["_events"] = moments
        c["_until"] = math.inf if c.get("keep") else b+(max(1,c.get("length",1)*beat(b)) if moments and what!="layer" else 0)
        if what=="layer":
            layer = c["layer"]
            key = str((layer["show"],layer.get("colour")))
            if key not in cache:
                try:
                    w,h,pixels = sprite(layer,folder,local,font)
                    cache[key] = (len(images),w,h)
                    images += struct.pack("<HH",w,h)+pixels
                except (ValueError,OSError,subprocess.CalledProcessError) as err:
                    unsupported.add(str(err))
                    cache[key] = None
            c["_image"] = cache[key]
    end = max(max(note[1] for note in notes)+1100,max((c["end"]+23 for c in clips),default=0))
    frames = int(end//25)+2
    if frames>LIMIT//80: raise ValueError("FX duration")
    scroll = [0.]
    if shared:
        for i in range(frames+1):
            scroll.append(scroll[-1]+sum(value(shared,25*i-23+j+.5,1) for j in range(25)))
        # A common clock moves barlines, roll tails and dots with the notes.
        if scroll_samples is not None:
            scroll_samples.extend(round(x) for x in scroll)
    bank = FrameBank()
    active = []
    next_clip = 0
    for j in range(frames):
        t = j*25-23
        while next_clip<len(clips) and clips[next_clip]["start"]<=t:
            active.append(clips[next_clip])
            next_clip+=1
        active = [c for c in active if t<c["_until"]]
        f = defaultdict(float,zoom=1,scroll=1,stretch_x=1,stretch_y=1,echo_zoom=1,echo_fade=.6,echo_x=-30)
        for k,tr in g.get("field",{}).items(): f[k]=value(tr,t,f[k])
        layers = bytearray()
        copies = [defaultdict(float) for _ in range(4)]
        shape,bend = 0,0
        for c in active:
            what = c["what"]
            val = clip_value(c,t,beat)
            if what=="layer":
                if not c["_image"]: continue
                image,w,h = c["_image"]
                layer = c["layer"]
                a,b = c["start"],c["end"]
                dt = min(b,t)-a
                u = ease(c.get("ease"),dt/max(1,b-a))
                start = layer["from"]
                dest = layer.get("to",start)
                x,y,size,turn,alpha = [start.get(k,z)*(1-u)+dest.get(k,z)*u for k,z in zip(("x","y","size","turn","alpha"),(0,0,36,0,1))]
                turn += layer.get("spin",0)*dt/beat(a)
                fin,fout = c["_fade"]
                alpha *= min(1,dt/fin if fin else 1,(b-t)/fout if fout and not c.get("keep") else 1)
                if alpha<.02: continue
                if c["_events"] is not None: size *= max(0,1+val/100)
                height = size*U
                layers += struct.pack("<I6h",image,short(x*U+240),short(y*U),short(height),short(turn%360),short(alpha*32),int(layer.get("behind",False)))
            elif what.startswith("copy.") and 1<=c.get("group",0)<=4:
                copies[c["group"]-1][what[5:]] += val
            elif what.startswith("lane.") and what[5:] in SHAPES:
                if val>bend: shape,bend = SHAPES.index(what[5:])+1,val
            else: f[what]+=val
        ti = bisect.bisect_right(timing,(t,math.inf,math.inf))-1
        bi = max(0,bisect.bisect_right(beats,(t,math.inf))-1)
        phase = (t-beats[bi][0])/beat(t)%1
        fields = [f["x"]*U,f["y"]*U,f["rotation"]%360,256*f["zoom"],256*f["stretch_x"]*math.cos(math.pi*max(0,min(1,f["flip"]))),256*f["stretch_y"],256*f["scroll"],shape,256*bend,
                  *[32*f[k] for k in ("lane_fade","fade","flash","blackout","backdrop")],f["chroma"]*U,*[32*f[k] for k in ("glitch","vignette","wash")],
                  hue(f["wash_hue"])-32768,f["shake"]*U, f["echo"],f["echo_x"]*U,f["echo_y"]*U,f["echo_rot"],256*f["echo_zoom"],32*f["echo_fade"],
                  32*f["notes.opacity"],f["drum"]*U,32*(1-phase),timing[ti][2] if ti>=0 else 0, f["kaleido"],0]
        for cp in copies: fields += [cp["y"]*U,cp["show"]*32,cp["lane_fade"]*32]
        motion = bytearray()
        if groups or (shared and scroll_samples is None):
            for i in range(bisect.bisect_left(times,t-180),bisect.bisect_right(times,t+5000)):
                group = targets[i]
                if not group and (not shared or scroll_samples is not None): continue
                group = group or {}
                dt = times[i]-t
                v = properties(group,t,dt/beat(times[i]))
                path = group.get("path",{})
                dist = dt*notes[i][2]*.001*U*f["scroll"]
                dx,dy = v.get("dx",0)*U,v.get("dy",0)*U
                if shared:
                    actual = (scroll_x(times[i]+23)-scroll_x(t+23))*notes[i][2]*.001*U*f["scroll"]
                    if scroll_samples is None:
                        dx += actual-dist
                    dist = actual
                if path.get("points"):
                    x,y = path_point(path,t,dist/390)
                    weight = value(path.get("weight",{}),t,1)
                    dx += (x*U-dist)*weight
                    dy += y*U*weight
                scale = v.get("scale",1)
                alpha = 0 if v.get("hidden",0)>=.5 else v.get("opacity",1)
                if not group and abs(dx)<.5: continue
                motion += struct.pack("<9h",i,short(dx),short(dy),short(v.get("swirl",0)%360),
                    short(256*scale*v.get("stretch_x",1)),short(256*scale*v.get("stretch_y",1)),
                    short(32*alpha),short(32*v.get("tint",0)),hue(v.get("tint_hue",0))-32768)
        for i in range(bisect.bisect_left(fake_times,t),bisect.bisect_right(fake_times,t+4000)):
            obj = fake_notes[i]
            kind = int(bool(obj.get("kat")))+4*int(bool(obj.get("big")))
            gi = obj.get("group",0)
            group = g["groups"][gi-1] if 0<gi<=len(g.get("groups",[])) else groups.get(round(obj["t"]),{})
            near = (obj["t"]-t)/beat(obj["t"])
            props = properties(group,t,near)
            if props.get("hidden",0)>=.5: continue
            alpha = props.get("opacity",1)
            dy = props.get("dy",0)
            dx = props.get("dx",0)
            scale = props.get("scale",1)
            v = obj.get("velocity",notes[min(len(notes)-1,bisect.bisect_left(times,fake_times[i]))][2])
            motion += struct.pack("<9h",-1-kind,short(fake_times[i]-t),v,short(dx*U),short(dy*U),short(scale*256),short(alpha*32),0,0)
        fields += [f["slices"], f["slice_y"]*U,f["slice_x"]*U,0]
        for cp in copies: fields += [cp["x"]*U,cp["turn"],cp["zoom"]*256]
        fields += [f["notes.stretch_x"]*256,f["notes.stretch_y"]*256]
        bank.append(struct.pack("<64h",*map(short,fields),len(layers)//16,len(motion)//18)+layers+motion)
        if len(bank.data)+len(images)+frames*4+16>LIMIT: raise ValueError("FX > 6 MiB")
    if unsupported: print("FX skipped:",", ".join(sorted(unsupported)))
    if clips: print("FX:",len(clips),"clips,",len(cache),"sprites,",len(groups),"note timings")
    return bank.encode(images, round(end))
