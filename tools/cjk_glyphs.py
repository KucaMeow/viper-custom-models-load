"""Glyphs of Noto Sans CJK for the mod's movies: only those the mod's own tables use, for each language in its
own shapes. Writes src/lang/<code>.glyphs, which src/lang.rs adds to the movies' fonts when they are loaded.

The file is packed as zlib: a count (u16), then for all glyphs their codes (u16), advances (i16) and shape
sizes (u16), then the shapes (SWF SHAPE, as in DefineFont3: 20480 units an em, y down).
Usage: python cjk_glyphs.py "Noto Sans CJK Regular.woff2" """
import struct
import sys
import zlib
from pathlib import Path

from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

LANG = Path(__file__).resolve().parent.parent / "src" / "lang"
# The languages, and the font's names for them (its own shapes are the simplified Chinese ones).
CODES = {"ko": ("hang", "KOR "), "ja": ("kana", "JAN "), "zh-hans": ("hani", None), "zh-hant": ("hani", "ZHT ")}
EM = 20480


class Bits:
    def __init__(self):
        self.v, self.n = 0, 0

    def put(self, v, n):
        self.v, self.n = self.v << n | v & (1 << n) - 1, self.n + n

    def bytes(self):
        pad = -self.n % 8
        return (self.v << pad).to_bytes((self.n + pad) // 8, "big")


def size(*vs):
    """The bits that hold all of these numbers with their signs."""
    return max(max(v.bit_length() if v >= 0 else (-v - 1).bit_length() for v in vs) + 1, 2)


def shape(contours):
    b = Bits()
    b.put(1, 4)  # one bit for a fill, none for a line
    b.put(0, 4)
    first, x, y = True, 0, 0
    for (sx, sy), parts in contours:
        n = size(sx, sy)
        b.put(0, 1)
        b.put(0b00011 if first else 0b00001, 5)  # a move; the first one sets fill 0 too
        b.put(n, 5)
        b.put(sx, n)
        b.put(sy, n)
        if first:
            b.put(1, 1)
        first, x, y = False, sx, sy
        for part in parts:
            if len(part) == 1:
                dx, dy = part[0][0] - x, part[0][1] - y
                if not (dx or dy):
                    continue
                n = size(dx, dy)
                b.put(0b11, 2)
                b.put(n - 2, 4)
                b.put(1, 1)
                b.put(dx, n)
                b.put(dy, n)
            else:
                (cx, cy), (ax, ay) = part
                d = (cx - x, cy - y, ax - cx, ay - cy)
                if not any(d):
                    continue
                n = size(*d)
                b.put(0b10, 2)
                b.put(n - 2, 4)
                for v in d:
                    b.put(v, n)
            assert n <= 17
            x, y = part[-1]
    b.put(0, 6)
    return b.bytes()


def contours(glyphs, name, scale):
    rec = DecomposingRecordingPen(glyphs)
    glyphs[name].draw(Cu2QuPen(rec, 1.0, reverse_direction=True))
    at = lambda p: (round(p[0] * scale), round(-p[1] * scale))
    out = []
    for op, args in rec.value:
        if op == "moveTo":
            out.append((at(args[0]), []))
        elif op == "lineTo":
            out[-1][1].append([at(args[0])])
        elif op == "qCurveTo":
            assert args[-1] is not None
            for i, c in enumerate(args[:-1]):
                end = args[-1] if i == len(args) - 2 else ((c[0] + args[i + 1][0]) / 2, (c[1] + args[i + 1][1]) / 2)
                out[-1][1].append([at(c), at(end)])
        elif op == "closePath":
            out[-1][1].append([out[-1][0]])
        else:
            raise ValueError(op)
    return out


def local(font, script, system):
    """What this language draws instead of the font's own shapes."""
    if not system:
        return {}
    gsub = font["GSUB"].table
    s = next(r.Script for r in gsub.ScriptList.ScriptRecord if r.ScriptTag == script)
    l = next(r.LangSys for r in s.LangSysRecord if r.LangSysTag == system)
    swap = {}
    for i in l.FeatureIndex:
        f = gsub.FeatureList.FeatureRecord[i]
        if f.FeatureTag != "locl":
            continue
        for n in f.Feature.LookupListIndex:
            for t in gsub.LookupList.Lookup[n].SubTable:
                t = getattr(t, "ExtSubTable", t)
                for a, b in getattr(t, "mapping", {}).items():
                    if isinstance(b, str):
                        swap.setdefault(a, b)
    return swap


def main(path):
    font = TTFont(path)
    cmap, glyphs, scale = font.getBestCmap(), font.getGlyphSet(), EM / font["head"].unitsPerEm
    for code, (script, system) in CODES.items():
        lines = (LANG / f"{code}.txt").read_text(encoding="utf-8").splitlines()
        used = "".join(l.split("\t", 1)[1] for l in lines if "\t" in l and not l.startswith("#"))
        # The movies' own fonts end at U+2193.
        chars = sorted({ord(c) for c in used if ord(c) > 0x2193})
        swap = local(font, script, system)
        names = [cmap[c] for c in chars]
        names = [swap.get(n, n) for n in names]
        shapes = [shape(contours(glyphs, n, scale)) for n in names]
        wide = [round(glyphs[n].width * scale) for n in names]
        n = len(chars)
        raw = struct.pack(f"<H{n}H{n}h{n}H", n, *chars, *wide, *map(len, shapes)) + b"".join(shapes)
        out = zlib.compress(raw, 9)
        (LANG / f"{code}.glyphs").write_bytes(out)
        print(code, "glyphs", n, "own shapes", sum(cmap[c] != m for c, m in zip(chars, names)), "bytes", len(raw), "packed", len(out))


if __name__ == "__main__":
    main(sys.argv[1])
