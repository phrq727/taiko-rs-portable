"""Convert an existing Songs library into a separate directory."""
import re
import shutil
import struct
import sys
from pathlib import Path

from effects import FrameBank
from import_maps import SONGS, pack_audio


def read_fx(blob):
    magic, count, size, end = struct.unpack_from("<4sIII", blob)
    start = 16 + count * 4
    base = start + size
    if magic != b"FX05" or count > 60000 or base > len(blob):
        raise ValueError("Invalid FX05 header")
    frames = []
    for offset, in struct.iter_unpack("<I", blob[16:start]):
        pos = base + offset
        layers, motion = struct.unpack_from("<hh", blob, pos + 124)
        stop = pos + 128 + layers * 16 + motion * 18
        if offset % 2 or min(layers, motion) < 0 or stop > len(blob):
            raise ValueError("Invalid FX05 record")
        frames.append(blob[pos:stop])
    return blob[start:base], end, frames


def optimize(source, target):
    if target.resolve().is_relative_to(source.resolve()):
        raise ValueError("Choose a destination outside Songs")
    target.mkdir(parents=True, exist_ok=False)
    tracks = frames_checked = before = after = 0
    for src in source.rglob("*"):
        if not src.is_file():
            continue
        dest = target / src.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as stream:
            header = stream.read(8)
        if re.fullmatch("a[0-9a-f]{14}", src.name) and header != b"TKIMA001":
            pack_audio(src, dest)
            tracks += 1
        elif src.suffix == ".fx" and header[:4] == b"FX05":
            images, end, frames = read_fx(src.read_bytes())
            bank = FrameBank()
            for record in frames:
                bank.append(record)
            dest.write_bytes(bank.encode(images, end))
            if read_fx(dest.read_bytes()) != (images, end, frames):
                raise ValueError(f"FX mismatch: {src}")
            frames_checked += len(frames)
        else:
            shutil.copy2(src, dest)
        before += src.stat().st_size
        after += dest.stat().st_size
    print(f"{tracks} tracks converted, {frames_checked} frames verified, {before} -> {after} bytes")


if __name__ == "__main__":
    optimize(SONGS, Path(sys.argv[1]) if len(sys.argv) > 1 else SONGS.parents[1] / "Songs-optimized")
