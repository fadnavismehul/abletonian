#!/usr/bin/env python3
"""Build a 'Love Story' style arrangement as a Move Set bundle.

Starts from a copy of Set 60 (drum rack, Dark Bass, keys, pluck) and swaps the
keys track to Ac Piano Upright (taken from Set 33).  The harmony is the I-V-vi-IV
loop in D major at 119 BPM, with the last chorus a whole step up in E.
This is an approximation written from the chord loop, not a transcription.

Usage: python scripts/move_love_story.py SRC_DIR OUT.ablbundle
SRC_DIR holds the unzipped downloads of Set 60 (set60/) and Set 33 (set33/), each with
Song.abl, BundleInfo.json and Samples/. See docs/engineering/move-exploration.md.
The output carries Ableton's core library samples, so it is not committed.
"""
import copy
import json
import sys
import zipfile
from pathlib import Path

SRC = Path(sys.argv[1])          # dir holding set60/ and set33/ (unzipped)
OUT = Path(sys.argv[2])          # output .ablbundle path

song = json.loads((SRC / "set60/Song.abl").read_text())
info = json.loads((SRC / "set60/BundleInfo.json").read_text())
song33 = json.loads((SRC / "set33/Song.abl").read_text())
info33 = json.loads((SRC / "set33/BundleInfo.json").read_text())

# ---- chords -------------------------------------------------------------
# name -> (bass root, bass fifth, piano voicing)
D = ("D", 38, 45, [62, 66, 69])
A = ("A", 33, 40, [61, 64, 69])
Bm = ("Bm", 35, 42, [62, 66, 71])
G = ("G", 31, 38, [62, 67, 71])


def up(ch, n=2):
    name, r, f, v = ch
    return (name, r + n, f + n, [x + n for x in v])


E, B, Csm, A_hi = up(D), up(A), up(Bm), up(G)

# ---- bar builders: each returns notes (start, dur, pitch, vel) -----------


def note(p, s, d, v):
    return {"noteNumber": p, "startTime": float(s), "duration": float(d),
            "velocity": float(v), "offVelocity": 0.0}


# drums (Heavy Mellow Kit pads: 36 kick, 37 rim, 38 snare, 40 triangle,
# 41 snare roll, 42/44 closed hats, 45 tom, 46 open hat, 49 splash)
def hats(pat, vel_on=70, vel_off=52):
    return [(i * 0.5, 0.25, pat, vel_on if i % 2 == 0 else vel_off) for i in range(8)]


def drums_bar(kind, bar, nbars):
    n = []
    first, last = bar == 0, bar == nbars - 1
    if kind == "intro":
        n += [(1, .25, 37, 62), (3, .25, 37, 62)]
    elif kind == "verse":
        n += [(0, .25, 36, 96), (2, .25, 36, 90), (2.5, .25, 36, 78)]
        n += [(1, .25, 37, 82), (3, .25, 37, 82)]
        n += hats(44, 58, 44)
    elif kind == "pre":
        n += [(0, .25, 36, 98), (2, .25, 36, 92)]
        n += [(1, .25, 38, 92), (3, .25, 38, 92)]
        n += hats(44, 66, 50)
        if last:
            n = [x for x in n if x[2] != 38 or x[0] < 2]
            n += [(2 + i * .25, .2, 38, 70 + i * 7) for i in range(8)]
    elif kind in ("chorus", "final"):
        n += [(0, .25, 36, 108), (1.5, .25, 36, 86), (2, .25, 36, 102), (2.5, .25, 36, 84)]
        n += [(1, .25, 38, 104), (3, .25, 38, 104)]
        n += hats(44, 80, 60)
        if kind == "final":
            n += [(0.25 + i * .5, .15, 42, 40) for i in range(8)]
        if first:
            n.append((0, 1.5, 49, 90))
        if last:
            n.append((3.5, .5, 46, 84))
    elif kind == "verse2":
        n += [(0, .25, 36, 100), (2, .25, 36, 94), (2.5, .25, 36, 82)]
        n += [(1, .25, 38, 94), (3, .25, 38, 94)]
        n += hats(44, 70, 54)
    elif kind == "bridge":
        n += [(0, .25, 36, 96)]
        n += [(1, .25, 45, 88), (3, .25, 45, 88)]
        n += [(i, .25, 42, 60) for i in range(4)]
        if last:
            n = [x for x in n if x[0] < 2]
            n += [(2 + i * .25, .2, 38, 66 + i * 8) for i in range(8)]
    elif kind == "outro":
        if first or bar == 1:
            n += [(0, .25, 36, 90), (2, .25, 36, 80), (1, .25, 37, 70), (3, .25, 37, 70)]
        if bar == 2:
            n += [(0, .25, 36, 84), (2, .25, 36, 74)]
        if last:
            n = [(0, 2.0, 49, 84), (0, .25, 36, 96), (2, 1.5, 40, 60)]
    return n


def bass_bar(kind, ch, bar, nbars):
    _, r, f, _ = ch
    last = bar == nbars - 1
    if kind == "intro":
        return []
    if kind in ("verse", "verse2"):
        return [(0, 1.5, r, 92), (2, 1.0, r, 84), (3, .9, f, 78)]
    if kind == "pre":
        return [(i * .5, .4, r, 70 + (i % 2) * 14 + (6 if last else 0)) for i in range(8)]
    if kind in ("chorus", "final"):
        return [(0, 1.5, r, 104), (1.5, .5, r, 86), (2, 1.0, r, 98),
                (3, .5, f, 84), (3.5, .4, r + 12, 88)]
    if kind == "bridge":
        return [(0, 3.9, r, 88)]
    if kind == "outro":
        return [(0, 3.9, r, 84)] if not last else [(0, 3.5, r, 90)]
    return []


def keys_bar(kind, ch, bar, nbars):
    _, r, f, v = ch
    last = bar == nbars - 1
    if kind in ("intro",):
        return [(0, 2.0, v[0] - 12, 66)] + [(i * .5, .6, v[[0, 1, 2, 1][i % 4]], 64 + (i % 2) * 8)
                                              for i in range(8)]
    if kind in ("verse", "verse2"):
        base = 66 if kind == "verse" else 74
        return [(i * .5, .6, v[[0, 1, 2, 1][i % 4]], base + (i % 2) * 8) for i in range(8)]
    if kind in ("pre", "chorus", "final"):
        vel = {"pre": 76, "chorus": 96, "final": 104}[kind]
        out = []
        for s, d, k in ((0, 1.5, 1.0), (1.5, .5, .82), (2, 1.5, .94), (3.5, .5, .78)):
            out += [(s, d, p, vel * k) for p in v]
        return out
    if kind == "bridge":
        return [(0, 3.9, p, 72) for p in v]
    if kind == "outro":
        if last:
            return [(0, 3.9, p, 74) for p in v]
        return [(i * .5, .6, v[[0, 1, 2, 1][i % 4]], 58 + (i % 2) * 8) for i in range(8)]
    return []


# ---- sections -----------------------------------------------------------
LOOP = [D, A, Bm, G]
SECTIONS = [
    ("Intro", "intro", LOOP),
    ("Verse", "verse", LOOP * 2),
    ("Pre-Chorus", "pre", [Bm, G, D, A]),
    ("Chorus", "chorus", LOOP * 2),
    ("Verse 2", "verse2", LOOP * 2),
    ("Bridge", "bridge", [Bm, G, D, A] * 2),
    ("Final Chorus (up a step)", "final", [E, B, Csm, A_hi] * 2),
    ("Outro", "outro", [D, A, G, D]),
]
assert len(SECTIONS) == len(song["scenes"]) == 8

song["tempo"] = 119.0
song["scale"] = "Major"
song["rootNote"] = 2  # D

# keys track -> Ac Piano Upright
song["tracks"][2]["devices"] = copy.deepcopy(song33["tracks"][2]["devices"])
for t, nm in zip(song["tracks"], ("Drums", "Bass", "Keys", "Pluck (spare)"), strict=True):
    t["name"] = nm

# a template clip without the swing groove
template = copy.deepcopy(song["tracks"][0]["clipSlots"][0]["clip"])
template["isPlaying"] = False
template.pop("envelopes", None)
template["envelopes"] = []
# grooveId stays 1 like every clip on the device; globalGrooveAmount is 0, so no swing
template["notes"] = []

BUILDERS = [drums_bar, bass_bar, keys_bar]
for ti, builder in enumerate(BUILDERS):
    slots = song["tracks"][ti]["clipSlots"]
    for si, (title, kind, chords) in enumerate(SECTIONS):
        raw = []
        for bar, ch in enumerate(chords):
            nb = len(chords)
            items = builder(kind, bar, nb) if ti == 0 else builder(kind, ch, bar, nb)
            for s, d, p, v in items:
                raw.append(note(p, bar * 4 + s, d, round(min(127, v))))
        if not raw:
            slots[si]["clip"] = None
            continue
        clip = copy.deepcopy(template)
        clip["name"] = title
        clip["color"] = song["tracks"][ti]["color"]
        end = float(len(chords) * 4)
        loop = {"start": 0.0, "end": end, "isEnabled": True}
        clip["region"] = {"start": 0.0, "end": end, "loop": loop}
        raw.sort(key=lambda n: (n["startTime"], n["noteNumber"]))
        for n in raw:
            n["duration"] = min(n["duration"], end - n["startTime"])
            assert n["startTime"] + n["duration"] <= end + 1e-6, (title, n)
        clip["notes"] = raw
        slots[si]["clip"] = clip

# pluck track unused: empty its slots too
for s in song["tracks"][3]["clipSlots"]:
    s["clip"] = None

for sc, (title, _, _) in zip(song["scenes"], SECTIONS, strict=True):
    sc["name"] = title

# ---- bundle ---------------------------------------------------------------
PIANO = "Samples/Upright%20Piano%20C3.aif"
info["originalSampleUris"][PIANO] = info33["originalSampleUris"][PIANO]
text = json.dumps(song, indent=2)
# drop samples nothing references any more
used = {k for k in info["originalSampleUris"] if k in text}
used.add(PIANO)
info["originalSampleUris"] = {k: v for k, v in info["originalSampleUris"].items() if k in used}

OUT.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for k in info["originalSampleUris"]:
        rel = k.replace("%20", " ")
        src = SRC / ("set33" if k == PIANO else "set60") / rel
        z.write(src, rel)
    z.writestr("Song.abl", text)
    z.writestr("BundleInfo.json", json.dumps(info, indent=2))

print("wrote", OUT, OUT.stat().st_size, "bytes")
for ti, name in enumerate(("Drums", "Bass", "Keys")):
    counts = []
    for i, section in enumerate(SECTIONS):
        clip = song["tracks"][ti]["clipSlots"][i]["clip"]
        counts.append((section[0], len(clip["notes"]) if clip else 0))
    print(name, counts)
