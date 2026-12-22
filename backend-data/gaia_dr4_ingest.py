#!/usr/bin/env python3
"""Cross-match diskatlas systems with the Gaia DR4 diffuse-light atlas and stage
one Gaia DR4 quick-look image record per matched system.

Source repo: https://github.com/SiminTong/gaia_dr4_diffuse_light
  data/sources.csv  (source_id, ra, dec, parallax, ..., SIMBAD main_id)
  images/SrcId<source_id>[_NNNN].png   (matplotlib quick-look plots, +-1.1")

Match rule: nearest diskatlas system within MATCH_ARCSEC of the Gaia position.
Offsets of the true matches scale with parallax (proper motion between the
J2000 SIMBAD position and the Gaia epoch) and stay < 1.5"; the next-nearest
pairs are >14" apart (different stars), so the threshold is unambiguous.

Crop: the panel inside the matplotlib axes frame (axis labels + colorbar
trimmed, per crop discipline), resized to <=480 px.

Usage:
  python3 backend-data/gaia_dr4_ingest.py --gaia ../gaia_dr4_diffuse_light
  python3 backend-data/merge_staging.py   # then validate + build
"""
import argparse
import csv
import json
import math
import re
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
MATCH_ARCSEC = 2.0
MAXPX = 480
GAIA_GH = "https://github.com/SiminTong/gaia_dr4_diffuse_light/blob/main/"

# Gaia source sits on a different component than the atlas position
COMPONENT_NOTE = {
    "6731210258265107584": "Gaia source is S CrA B (the secondary, 1.4\" from the atlas position of the primary)",
}

PAPER = {  # canonical Gaia reference (DR4 release papers not yet citable)
    "first_author": "Gaia Collaboration",
    "year": 2016,
    "title": "The Gaia mission",
    "journal": "A&A 595, A1",
    "arxiv": "1609.04153",
    "bibcode": "2016A&A...595A...1G",
}


def sep_arcsec(ra1, de1, ra2, de2):
    ra1, de1, ra2, de2 = map(math.radians, (ra1, de1, ra2, de2))
    h = math.sin((de2 - de1) / 2) ** 2 + \
        math.cos(de1) * math.cos(de2) * math.sin((ra2 - ra1) / 2) ** 2
    return math.degrees(2 * math.asin(math.sqrt(h))) * 3600


def axes_box(img):
    """Bounding box of the inner axes frame: the longest dark horizontal and
    vertical lines in the left (non-colorbar) part of the figure."""
    a = np.asarray(img.convert("L"), dtype=np.int16)
    h, w = a.shape
    dark = a < 80
    left = dark[:, : int(w * 0.85)]
    rows = left.sum(1)
    cols = dark.sum(0)
    rthr = rows.max() * 0.8
    r = np.where(rows >= rthr)[0]
    top, bot = r.min(), r.max()
    # left/right ends of the top frame line: the first contiguous dark run on it
    # (the colorbar, further right, is separated by a white gap)
    line = dark[top]
    lft = int(np.argmax(line))
    gap = np.where(~line[lft:])[0]
    rgt = lft + (int(gap[0]) - 1 if gap.size else line.size - lft - 1)
    return lft + 2, top + 2, rgt - 1, bot - 1  # just inside the frame lines


def crop(src, dst):
    im = Image.open(src).convert("RGBA")
    bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
    im = Image.alpha_composite(bg, im).convert("RGB")
    box = axes_box(im)
    p = im.crop(box)
    # both axes span +-1.1" but matplotlib stretched them unequally
    # (~360 px/" in x, ~335 px/" in y): resample to square = isotropic scale
    p = p.resize((MAXPX, MAXPX), Image.LANCZOS)
    dst.parent.mkdir(parents=True, exist_ok=True)
    p.save(dst)
    if dst.stat().st_size > 300_000:
        p.quantize(256, method=Image.Quantize.FASTOCTREE).save(dst)
    return box, p.size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gaia", required=True, help="path to gaia_dr4_diffuse_light checkout")
    ap.add_argument("--out", default=str(ROOT / "data/staging/gaia_dr4.json"))
    args = ap.parse_args()
    g = Path(args.gaia)

    systems = [json.loads(f.read_text()) for f in (ROOT / "data/systems").glob("*.json")]
    systems = [s for s in systems if s.get("ra_deg") is not None]
    srcs = list(csv.DictReader(open(g / "data/sources.csv")))
    pngs = sorted((g / "images").rglob("*.png"))
    ids = sorted({r["source_id"] for r in srcs}, key=len, reverse=True)

    def imgs_for(sid):
        out = []
        for p in pngs:
            for m in re.finditer(r"\d+", p.name):
                if m.group().startswith(sid) and \
                        next(i for i in ids if m.group().startswith(i)) == sid:
                    out.append(p)
                    break
        return out

    staged, report = [], []
    for r in srcs:
        ra, de = float(r["ra"]), float(r["dec"])
        d, s = min(((sep_arcsec(ra, de, s["ra_deg"], s["dec_deg"]), s) for s in systems),
                   key=lambda t: t[0])
        if d > MATCH_ARCSEC:
            continue
        files = imgs_for(r["source_id"])
        for k, src in enumerate(files):
            suffix = "" if len(files) == 1 else f"_{k + 1}"
            iid = f"{s['id']}_gaia_dr4{suffix}"
            dst = ROOT / "images" / s["id"] / f"{iid}.png"
            box, size = crop(src, dst)
            note = (f"Gaia DR4 source_id {r['source_id']} (match {d:.2f}\"); "
                    f"field +-1.1\" (2.2\" across) centred on the Gaia source, dashed circles = 0.5\" and 1.0\" radius; "
                    f"colour = uncalibrated flux (EPS); diffuse emission flagged by visual "
                    f"inspection in the Gaia DR4 diffuse-light candidate list")
            if r["source_id"] in COMPONENT_NOTE:
                note = COMPONENT_NOTE[r["source_id"]] + "; " + note
            staged.append({
                "system_id": s["id"],
                "image_id": iid,
                "type": "disk_scattered",
                "facility": "Gaia",
                "instrument": "DR4",
                "wavelength_um": 0.64,
                "wavelength_label": "Gaia G band (0.33-1.05 um) diffuse emission",
                "technique": "other",
                "content": "continuum",
                "survey": "Gaia DR4",
                "file": str(dst.relative_to(ROOT)),
                "credit": "Gaia DR4 quick-look image, ESA/Gaia/DPAC (archive product, crop)",
                "hires_url": GAIA_GH + str(src.relative_to(g)),
                "note": note,
                "paper": dict(PAPER),
                "epoch": "2014-2020",
            })
            report.append((s["id"], r["source_id"], d, src.name, size))

    Path(args.out).write_text(json.dumps(staged, indent=1) + "\n")
    for row in sorted(report):
        print(f"{row[0]:28s} {row[1]:20s} {row[2]:5.2f}\"  {row[3]}  -> {row[4]}")
    print(f"{len({x[0] for x in report})} systems, {len(staged)} records -> {args.out}")


if __name__ == "__main__":
    main()
