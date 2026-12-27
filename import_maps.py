"""Convert local charts to the PSP player's fixed-width binary formats."""
import csv
import bisect
import itertools
import math
import re
import effects
import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "TAIKORS"
OUT.mkdir(exist_ok=True)
FONT = dict(struct.iter_unpack("<I7s", (HERE/"font.bin").read_bytes()))
INDEX = struct.Struct("<16s16s4i216s216s")


def label(s):
    buf = bytearray()
    for ch in s:
        glyph = FONT.get(ord(ch), FONT[63])
        buf += glyph[:5 if ord(ch)<1200 else 7]+b"\0"
    return bytes(buf[:216])


def scroll_velocity(sm, sv, beat):
    # Gimmick maps use subnormal beat lengths to hide notes.
    return max(1, min(1000000, 140000*sm*sv/max(beat, 1e-4)))


def roll_art(notes, art):
    return b"".join(struct.pack("<ii",*art.get(id(n),(0,0)))
                    for n in sorted(notes) if n[1]>=-2000 and n[3]&2)


def osu(text, roll_meta=None, visual_notes=None, art=None):
    m, timing, objects, section = {}, [], [], ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("//"):
            continue
        if s.startswith("["):
            section = s
        elif section == "[TimingPoints]":
            f = s.split(",")
            timing.append((float(f[0]), float(f[1]), int(f[2] or 4) if len(f)>2 else 4,
                           int(f[7] or 0) if len(f)>7 else 0))
        elif section == "[Events]" and s.startswith("0,0,"):
            m["bg"] = next(csv.reader([s]))[2]
        elif section == "[HitObjects]":
            objects.append(s.split(","))
        elif ":" in s and section in ("[General]", "[Metadata]", "[Difficulty]"):
            k, v = s.split(":", 1)
            m[k.strip()] = v.strip()
    if int(m.get("Mode", 0)) != 1:
        raise ValueError("Only native taiko (Mode 1)")
    od = float(m.get("OverallDifficulty", 5))
    tick_rate = 3 if float(m.get("SliderTickRate",1)) == 3 else 4
    swell_rate = (3 + .4*od if od<=5 else 5 + .5*(od-5))*1.65
    sm = float(m.get("SliderMultiplier", 1.4))
    timing.sort(key=lambda t: t[0])
    # Group scroll points by millisecond independently of roll timing.
    beat = next((p[1] for p in timing if p[1]>0 and math.isfinite(p[1])),500)
    clock, speeds = [], []
    for at, points in itertools.groupby(timing, lambda p: math.floor(p[0])):
        sv = 1
        for point in points:
            length = point[1]
            if not math.isfinite(length): continue
            if length>0: beat = length
            elif length<0: sv = max(.01,-100/length)
        clock.append(at)
        speeds.append(scroll_velocity(sm,sv,beat))

    def velocity(t):
        return speeds[max(0,bisect.bisect_right(clock,t)-1)] if speeds else scroll_velocity(sm,1,500)

    # For stationary sliders the lead time uses the predominant beat.
    spans = {}
    last = max((int(row[2]) for row in objects),default=0)
    reds = [(t,b) for t,b,*_ in timing if b>0 and math.isfinite(b)]
    for j,(at,b) in enumerate(reds):
        until = reds[j+1][0] if j+1<len(reds) else last
        spans[b] = spans.get(b,0)+max(0,until-at)
    main_beat = max(spans,key=spans.get) if spans else 500
    beat, sv, i = 500, 1, 0
    notes = []
    hidden = set()
    for f in sorted(objects, key=lambda row: int(row[2])):
        t, typ, sound = map(int, f[2:5])
        while i<len(timing) and timing[i][0]<=t:
            length = timing[i][1]
            if length > 0:
                beat, sv = length, 1
            elif length < 0:
                sv = max(.1, min(10, -100/length))
            i += 1
        end = t
        kind = int(bool(sound & 10)) + (sound & 4)
        if typ & 2:
            length = float(f[7])
            if math.isnan(length):
                # The last strictly earlier don/kat stays visible but cannot
                # be hit. Consecutive NaN sliders may target the same note.
                for j in range(len(notes)-1, -1, -1):
                    if notes[j][0] < t+23 and not notes[j][3]&2:
                        hidden.add(j)
                        break
                continue
            end += max(0, int(length*int(f[6])*beat/(100*sm*sv)))
            kind = 2 | (sound & 4)
        elif typ & 8:
            end = int(f[5].split(":")[0])
            kind = 3
        note=(t+23, end+23, min(3000,velocity(t)), kind)
        notes.append(note)
        if art is not None and typ&2 and length<0:
            pixels = -length*max(1,int(f[6]))
            beats_long = pixels/(100*sm*sv)
            duration = beats_long*beat
            # Negative time marks a fixed popup. Positive time extends
            # the moving body on both sides of the head, without adding ticks.
            popup = duration>=1 and velocity(t)*16>690000
            span = max(1,min(3600000,round(beats_long*main_beat if popup else duration)))
            art[id(note)] = (min(100000,max(1,round(pixels))),-span if popup else span)
        if roll_meta is not None and kind&2:
            rate=tick_rate*(2 if beat>=480 else .5 if beat<240 else 1)
            roll_meta[id(note)]=(-max(1,int((end-t)*swell_rate/1000)) if kind==3
                                 else max(8,min(80000,round(beat*8/rate))))
    if hidden:
        if visual_notes is not None:
            for j in sorted(hidden):
                at, _, speed, kind = notes[j]
                visual_notes.append(dict(t=at-23, kat=bool(kind&1), big=bool(kind&4),
                                         velocity=round(speed)))
        notes = [note for j,note in enumerate(notes) if j not in hidden]
    # Measures restart on red lines. Inherited SV is sampled at each bar.
    bars = []
    first = min((n[0]-23 for n in notes), default=0)
    end = max((n[1]-23 for n in notes), default=0)
    reds = [p for p in timing if p[1]>0]
    for j,(at,length,meter,flags) in enumerate(reds):
        until = min(end+1, reds[j+1][0]) if j+1<len(reds) else end+1
        step = length*max(1,meter)
        if step < 1:
            if first<=at<until and not flags&8 and len(bars)<32768:
                bars.append((round(at)+23,velocity(at)))
            continue
        t = at + max(0, int((first-at)//step))*step
        while t < until and len(bars)<32768:
            if t>=first and not (t==at and flags&8):
                bars.append((round(t)+23,velocity(t)))
            t += step
    hp = float(m.get("HPDrainRate",5))
    yield (m["Title"], m.get("Version","Taiko")+" / "+m.get("Artist",""),
           m["AudioFilename"], m.get("bg",""), (int(50-3*od)-1,int(120-8*od+2*max(0,od-5))-1,int(135-8*od+3*max(0,od-5))-1),notes,bars,hp)


def tja(text, roll_meta=None):
    m, course, active = {}, "Oni", False
    for line in text.splitlines():
        s = line.split("//")[0].strip()
        if not s:
            continue
        if not active:
            if ":" in s:
                k,v = s.split(":",1)
                m[k.upper()] = v.strip()
                course = m.get("COURSE",course)
            if s.startswith("#START"):
                if "P2" in s:
                    continue
                active, notes, bar, roll = True, [], [], None
                balloons=iter(int(v) for v in m.get("BALLOON","").split(",") if v.strip().isdigit())
                bpm, scroll, measure = float(m.get("BPM",120)), 1, 1
                t = -1000*float(m.get("OFFSET",0))
                bars, visible = [], True
                branch = False
            continue
        if s=="#END":
            easy = course.lower() in ("0","1","easy","normal")
            yield (m["TITLE"],course+" / Lv."+m.get("LEVEL","?"),m["WAVE"],
                   m.get("BGIMAGE",""), (42,108,125) if easy else (25,75,108),notes,bars,5)
            active = False
            continue
        if s in ("#N","#E","#M","#BRANCHEND"):
            branch = s in ("#E","#M")
            continue
        if branch:
            continue
        if s.startswith("#"):
            bar.append(s)
            continue
        for char in s.replace(" ",""):
            if char != ",":
                bar.append(char)
                continue
            count = sum(len(c)==1 for c in bar)
            if not count:
                bar.append("0")
            first = True
            for c in bar:
                if c.startswith("#"):
                    op,_,arg = c.partition(" ")
                    if op in ("#BARLINEOFF","#BARLINEON"):
                        visible = op=="#BARLINEON"
                    elif op=="#MEASURE":
                        a,b = arg.split("/")
                        measure = float(a)/float(b)
                    elif op=="#BPMCHANGE":
                        bpm = float(arg)
                    elif op=="#DELAY":
                        t += float(arg)*1000
                    elif op=="#SCROLL":
                        scroll = abs(float(arg.split("+")[0]))
                    continue
                if first and visible:
                    bars.append((round(t),196000*bpm*scroll/60000))
                first = False
                if c=="8" and roll is not None:
                    notes[roll][1] = round(t)
                    roll = None
                elif c in "12345679AB":
                    if c in "5679":
                        roll = len(notes)
                    notes.append([round(t),round(t),196000*bpm*scroll/60000,
                                  dict(zip("12345679AB",[0,1,4,5,2,6,3,3,4,5]))[c]])
                if c in "79" and roll_meta is not None:
                    roll_meta[id(notes[-1])]=-min(100000,next(balloons,0))
                t += 240000*measure/(max(1,count)*bpm)
            bar = []


def local(folder, name):
    path = (folder/name.strip('"').replace("\\","/")).resolve()
    if not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise ValueError("Missing or external file: "+name)
    return path


def pack_audio(pcm, dest):
    # Mono IMA WAV blocks have one predictor and two samples per payload byte.
    # Preserve the exact length because FFmpeg pads the last block.
    size = pcm.stat().st_size
    if not size or size % 2 or size > 0x7ffffffe:
        raise ValueError("Invalid PCM length")
    samples = size // 2
    tmp = dest.with_suffix(".ima.tmp")
    try:
        with tmp.open("wb") as stream:
            stream.write(struct.pack("<8sII", b"TKIMA001", samples, 1024))
            stream.flush()
            subprocess.run(["ffmpeg","-v","error","-nostdin","-f","s16le",
                            "-ar","44100","-ac","1","-i",str(pcm),
                            "-map","0:a:0","-c:a","adpcm_ima_wav",
                            "-block_size","1024","-f","data","pipe:1"],
                           stdout=stream, check=True)
        if tmp.stat().st_size != 16 + (samples + 2040) // 2041 * 1024:
            raise ValueError("Incomplete IMA audio")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def convert(src, dest, image=False):
    args = ["ffmpeg","-v","error","-nostdin","-y","-protocol_whitelist","file",
            "-i",str(src)]
    if image:
        args += ["-frames:v","1","-vf","scale=480:272:force_original_aspect_ratio=increase,crop=480:272,eq=brightness=-0.36:saturation=0.75",
                 "-pix_fmt","bgr565le","-f","rawvideo"]
    else:
        args += ["-vn","-ac","1","-ar","44100","-f","s16le"]
    tmp = dest.with_suffix(".tmp")
    try:
        subprocess.run(args+[str(tmp)],check=True)
        if image:
            tmp.replace(dest)
        else:
            pack_audio(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def preview_ms(text):
    m = re.search(r"(?im)^\s*(PreviewTime|DEMOSTART)\s*:\s*(-?\d+(?:\.\d+)?)",text)
    if not m:
        return -1
    t = float(m[2]) * (1000 if m[1].upper()=="DEMOSTART" else 1)
    return round(t) if 0<=t<=7200000 else -1


def beat_data(text):
    points = {}
    flags = []
    timing = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            timing = s == "[TimingPoints]"
        elif timing and "," in s and not s.startswith("//"):
            f = s.split(",")
            length = float(f[1])
            flag = int(f[7])&1 if len(f)>7 and f[7].strip().isdigit() else 0
            flags.append((round(float(f[0]))+23, flag))
            if 0 < length <= 60000:
                points[round(float(f[0]))+23] = (max(20,round(length)), flag)
    if not points:
        bpm = re.search(r"(?im)^BPM:\s*([0-9.]+)",text)
        points[0] = (round(60000/max(1,float(bpm[1]))) if bpm else 500,0)
    # Kiai is mostly switched on inherited (green) lines. Add a point for each
    # switch, snapped to the beat so the beat phase does not move.
    reds = sorted(points)
    red = reds[0]
    kiai = 0
    pending = sorted(flags, key=lambda p: p[0])
    for t, flag in pending:
        if flag == kiai:
            continue
        kiai = flag
        red = max((r for r in reds if r <= t), default=reds[0])
        length = points[red][0]
        at = red + round((t - red) / length) * length
        points[at] = (length, flag)
    return b"".join(struct.pack("<iii",t,*points[t]) for t in sorted(points)[:4096])


def search_data(text, title, difficulty, tja_chart=False):
    """First line is the difficulty, followed by searchable map metadata."""
    fields = {}
    in_metadata = tja_chart
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            in_metadata = line == "[Metadata]"
        elif in_metadata and ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip().lower()] = value.strip()
    version = difficulty if tja_chart else fields.get("version", difficulty)
    values = [version, title, difficulty]
    values.extend(fields.get(key, "") for key in (
        "artist", "creator", "author", "maker", "charter", "subtitle",
        "titleunicode", "artistunicode", "source", "beatmapid", "beatmapsetid", "tags"))
    lines = dict.fromkeys(" ".join(v.lower().split()) for v in values if v)
    return "\n".join(lines).encode("utf-8")[:4095]


def add(path, index, out):
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        text = data.decode("cp932")
    parser = tja if path.suffix.lower()==".tja" else osu
    roll_meta={}
    visual_notes=[]
    art={}
    charts=osu(text,roll_meta,visual_notes,art) if parser is osu else tja(text,roll_meta)
    for n,(name,diff,wave,bg,windows,notes,bars,hp) in enumerate(charts):
        if not 0<len(notes)<=32000:
            raise ValueError("Expected 1..32000 notes")
        audio = local(path.parent,wave)
        digest = hashlib.sha256(audio.read_bytes()).digest()
        aid = "a"+digest.hex()[:14]
        cid = "m"+hashlib.sha256(digest+data+str(n).encode()).hexdigest()[:14]
        if cid not in index and len(index)>=2047:
            raise ValueError("Library full")
        if not (out/aid).exists():
            convert(audio,out/aid)
        if bg:
            try:
                convert(local(path.parent,bg),out/(cid+".bg"),True)
            except (ValueError,subprocess.CalledProcessError) as err:
                print(err)
        rows = bytearray()
        details=bytearray()
        for note in sorted(notes):
            start,end,v,k=note
            if end < -2000:
                continue
            if end>7200000 or end<start:
                raise ValueError("Invalid note time")
            if k&2:
                details+=struct.pack("<i",roll_meta.get(id(note),0))
            rows += struct.pack("<4i",max(start,-2000),end,max(1,min(3000,round(v))),k)
        if not rows:
            raise ValueError("No playable notes")
        if details:
            (out/(cid+".rlt")).write_bytes(details)
        if art:
            (out/(cid+".frl")).write_bytes(roll_art(notes,art))
        roll_meta.clear()
        if parser is osu:
            try:
                scroll = []
                fx = effects.bake(text,list(struct.iter_unpack("<4i",rows)),path.parent,local,FONT,scroll,visual_notes)
                if scroll:
                    (out/(cid+".sv")).write_bytes(struct.pack(f"<{len(scroll)}i",*scroll))
                (out/(cid+".fx")).write_bytes(fx)
            except Exception as exc:
                print("FX skipped:",exc)
        (out/(cid+".pre")).write_bytes(struct.pack("<i",preview_ms(text)))
        measures = bytearray(struct.pack("<i", max(0,min(1000,round(hp*100)))))
        for t,v in sorted(bars)[:32768]:
            if -2000 <= t <= 7200000:
                measures += struct.pack("<ii",t,max(1,min(1000000,round(v))))
        (out/(cid+".bar")).write_bytes(measures)
        (out/(cid+".bt")).write_bytes(beat_data(text))
        (out/cid).write_bytes(rows)
        (out/(cid+".qry")).write_bytes(search_data(text,name,diff,parser is tja))
        (out/(cid+".ttl")).write_bytes(name.lower()[:36].encode("utf-8"))
        index[cid] = INDEX.pack(cid.encode(),aid.encode(),len(rows)//16,*windows,label(name),label(diff))
        print("+",name,diff)


CHARTS = (".osu", ".tko", ".tja")
ARCHIVES = (".osz", ".rsz", ".olz")


SONGS = OUT / "Songs"


def folder_name(p):
    """ASCII-only, short and unique: safe on any memory stick."""
    clean = re.sub(r"[^A-Za-z0-9 ()\[\]._-]+", "_", p.stem).strip(" ._") or "map"
    suffix = hashlib.sha256(p.name.encode()).hexdigest()[:6]
    return clean[:36].rstrip(" .") + "-" + suffix


def recycle(path):
    """Send a file to the Windows Recycle Bin. Never deletes permanently on purpose."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_ushort), ("fAborted", wintypes.BOOL),
                    ("mappings", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]
    op = Operation(None, 3, str(path.resolve()) + "\0\0", None,
                   0x40 | 0x10 | 0x400 | 0x4000, False, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.fAborted


def find_sources(p):
    if p.is_dir():
        found = []
        for f in sorted(p.iterdir()):
            if f.is_dir() and f.name not in ("Songs", "Skins"):
                found += find_sources(f)
            elif f.is_file() and f.suffix.lower() in CHARTS + ARCHIVES:
                found.append(f)
        return found
    return [p] if p.suffix.lower() in CHARTS + ARCHIVES and p.is_file() else []


def build(source, charts, name):
    """Convert into a temporary folder, publish it only if something worked."""
    final, work = SONGS / name, SONGS / (name + ".part")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    index, errors = {}, []
    for f in charts:
        try:
            add(f, index, work)
        except Exception as e:
            # Other osu! modes in a set are expected, not a failed import.
            if "Only native taiko" not in str(e):
                errors.append(f"{f.name}: {e}")
    if not index and not errors:
        errors.append("нет ни одной taiko-сложности")
    if index:
        (work / "songs.bin").write_bytes(b"".join(index.values()))
        shutil.rmtree(final, ignore_errors=True)
        work.rename(final)
    else:
        shutil.rmtree(work, ignore_errors=True)
    return len(index), errors


def process(source):
    if source.suffix.lower() in ARCHIVES:
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(source) as z:
            if sum(f.file_size for f in z.infolist()) > 1024**3:
                raise ValueError("Архив больше 1 ГиБ")
            z.extractall(tmp)
            charts = [f for f in Path(tmp).rglob("*")
                      if f.is_file() and f.suffix.lower() in CHARTS]
            if not charts:
                raise ValueError("Нет карт .osu, .tko или .tja в архиве")
            return build(source, charts, folder_name(source))
    return build(source, [source], folder_name(source.parent if source.suffix.lower() != ".tja" else source))


def main(args):
    if not shutil.which("ffmpeg"):
        sys.exit("Установите FFmpeg и добавьте его в PATH.")
    SONGS.mkdir(parents=True, exist_ok=True)
    sources = [f for a in (args or [OUT]) for f in find_sources(Path(a))]
    if not sources:
        sys.exit("Карт нет. Перетащите .osz / .rsz на Import.cmd или положите их в TAIKORS.")
    # Loose .osu / .tko difficulties of one folder belong to one map folder.
    jobs, loose = [], {}
    for f in sources:
        if f.suffix.lower() in (".osu", ".tko"):
            loose.setdefault(f.parent, []).append(f)
        else:
            jobs.append((f, None))
    jobs += [(folder, files) for folder, files in loose.items()]
    total, failed = 0, []
    for n, (source, files) in enumerate(jobs, 1):
        done = 20 * (n - 1) // len(jobs)
        print(f"\n[{'#' * done}{'-' * (20 - done)}] {n}/{len(jobs)}  {source.name}")
        try:
            count, errors = (build(source, files, folder_name(source)) if files
                             else process(source))
        except Exception as e:
            count, errors = 0, [str(e)]
        total += count
        for e in errors:
            print("  ! " + e)
        failed += [source.name] * bool(errors or not count)
        # The archive goes to the Recycle Bin only after a fully clean import.
        if count and not errors and source.suffix.lower() in ARCHIVES:
            print("  Архив в корзине." if recycle(source) else "  Архив оставлен на месте.")
    print(f"\n[{'#' * 20}] Готово. Сложностей: {total}.")
    if failed:
        print("С ошибками (архивы не удалены): " + ", ".join(failed))
    print("Папки карт: " + str(SONGS))


if __name__ == "__main__":
    main(sys.argv[1:])
