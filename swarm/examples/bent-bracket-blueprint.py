#!/usr/bin/env python3
"""Regenerate the bent-bracket blueprint (SVG + PNG) from the exported STL.

The SIDE PROFILE outline is computed from a mid-width (x = 0) section of
the actual mesh -- never hand-drawn -- so the drawing cannot diverge from
the model. History: the first version of this blueprint hand-placed two
SVG arc commands with inverted sweep flags; the bend rendered with a
concave scoop on the outer corner and a bulging inner fillet, and the
defect shipped. David caught it from the drawing on 2026-12-13. The rule
from that day: blueprint profiles come from mesh sections, full stop.

The front view, top view, dimension callouts and notes are static
drafting content (verified against the model on 2026-12-13); only the
side profile is geometry-derived.

Usage:
    python3 bent-bracket-blueprint.py --stl bent-bracket.stl --out-dir .

Requires: numpy, trimesh. PNG rendering uses cairosvg when available
(1984x1888 px, matching the original deliverable); without it the SVG is
still written and a warning is printed.

The generator refuses to write output if the sectioned bend deviates
from R0.125 / R0.215 in (about center y=0.785, z=0.215) by more than
0.005 in -- a silent geometry/drawing mismatch is the failure this
script exists to prevent.
"""
import argparse
import sys

import numpy as np
import trimesh

MM = 25.4
CENTER = np.array([0.785, 0.215])  # bend center (y, z), inches
R_IN, R_OUT = 0.125, 0.215
THK = 0.090

TEMPLATE = r'''<svg xmlns="http://www.w3.org/2000/svg" width="1240" height="1180" viewBox="0 0 1240 1180">
<rect x="0" y="0" width="1240" height="1180" fill="#fdfcf8"/>
<rect x="14" y="14" width="1212" height="1152" fill="none" stroke="#5a6b7a" stroke-width="1.2"/>
<text x="620.0" y="52.0" font-family="DejaVu Sans, sans-serif" font-size="21" fill="#16324f" text-anchor="middle" font-weight="bold" >BENT BRACKET — 90° ANGLE, 0.090 THK</text>
<text x="620.0" y="76.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#5a6b7a" text-anchor="middle" font-weight="normal" >All dimensions in inches. Modeled via Sculta swarm service (swarm-core MCP); verified independently with trimesh.</text>
<text x="290.0" y="116.0" font-family="DejaVu Sans, sans-serif" font-size="13" fill="#16324f" text-anchor="middle" font-weight="bold" >FRONT VIEW — TOP LEG (countersinks on far face)</text>
<rect x="110.0" y="130.0" width="360.0" height="240.0" fill="none" stroke="#16324f" stroke-width="2.0"/>
<line x1="96.0" y1="250.0" x2="484.0" y2="250.0" stroke="#5a6b7a" stroke-width="0.8" stroke-dasharray="10,4,2,4"/>
<line x1="290.0" y1="116.0" x2="290.0" y2="384.0" stroke="#5a6b7a" stroke-width="0.8" stroke-dasharray="10,4,2,4"/>
<circle cx="290.0" cy="250.0" r="60.0" fill="none" stroke="#16324f" stroke-width="1.6"/>
<text x="222.8" y="199.6" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="end" font-weight="bold" >Ø1.000 THRU</text>
<circle cx="290.0" cy="250.0" r="90.0" fill="none" stroke="#5a6b7a" stroke-width="1.0" stroke-dasharray="6,4"/>
<circle cx="290.0" cy="160.0" r="7.5" fill="none" stroke="#16324f" stroke-width="1.6"/>
<line x1="278.0" y1="160.0" x2="302.0" y2="160.0" stroke="#5a6b7a" stroke-width="0.7" stroke-dasharray="5,3,1,3"/>
<line x1="290.0" y1="148.0" x2="290.0" y2="172.0" stroke="#5a6b7a" stroke-width="0.7" stroke-dasharray="5,3,1,3"/>
<circle cx="212.1" cy="295.0" r="7.5" fill="none" stroke="#16324f" stroke-width="1.6"/>
<line x1="200.1" y1="295.0" x2="224.1" y2="295.0" stroke="#5a6b7a" stroke-width="0.7" stroke-dasharray="5,3,1,3"/>
<line x1="212.1" y1="283.0" x2="212.1" y2="307.0" stroke="#5a6b7a" stroke-width="0.7" stroke-dasharray="5,3,1,3"/>
<circle cx="367.9" cy="295.0" r="7.5" fill="none" stroke="#16324f" stroke-width="1.6"/>
<line x1="355.9" y1="295.0" x2="379.9" y2="295.0" stroke="#5a6b7a" stroke-width="0.7" stroke-dasharray="5,3,1,3"/>
<line x1="367.9" y1="283.0" x2="367.9" y2="307.0" stroke="#5a6b7a" stroke-width="0.7" stroke-dasharray="5,3,1,3"/>
<line x1="290.0" y1="250.0" x2="347.9" y2="181.1" stroke="#8c2f0f" stroke-width="1.1"/>
<text x="362.0" y="187.6" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="start" font-weight="bold" >R0.750 B.C.</text>
<line x1="110.0" y1="404.0" x2="470.0" y2="404.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="110.0,404.0 119.0,401.0 119.0,407.0" fill="#8c2f0f"/>
<polygon points="470.0,404.0 461.0,401.0 461.0,407.0" fill="#8c2f0f"/>
<text x="290.0" y="398.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" >3.000</text>
<line x1="80.0" y1="130.0" x2="80.0" y2="370.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="80,130.0 77,139.0 83,139.0" fill="#8c2f0f"/>
<polygon points="80,370.0 77,361.0 83,361.0" fill="#8c2f0f"/>
<text x="72.0" y="250.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" transform="rotate(-90 72.0 250.0)">2.000</text>
<text x="290.0" y="432.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" >3× Ø0.125 THRU, CSK Ø0.250 × 82° (far side)</text>
<text x="820.0" y="116.0" font-family="DejaVu Sans, sans-serif" font-size="13" fill="#16324f" text-anchor="middle" font-weight="bold" >TOP VIEW — BOTTOM LEG</text>
<rect x="640.0" y="130.0" width="360.0" height="240.0" fill="none" stroke="#16324f" stroke-width="2.0"/>
<line x1="626.0" y1="250.0" x2="1014.0" y2="250.0" stroke="#5a6b7a" stroke-width="0.8" stroke-dasharray="10,4,2,4"/>
<line x1="820.0" y1="116.0" x2="820.0" y2="384.0" stroke="#5a6b7a" stroke-width="0.8" stroke-dasharray="10,4,2,4"/>
<circle cx="760.0" cy="190.0" r="15.0" fill="none" stroke="#16324f" stroke-width="1.6"/>
<circle cx="760.0" cy="310.0" r="15.0" fill="none" stroke="#16324f" stroke-width="1.6"/>
<circle cx="880.0" cy="190.0" r="15.0" fill="none" stroke="#16324f" stroke-width="1.6"/>
<circle cx="880.0" cy="310.0" r="15.0" fill="none" stroke="#16324f" stroke-width="1.6"/>
<line x1="760.0" y1="378.0" x2="760.0" y2="410.0" stroke="#5a6b7a" stroke-width="0.8"/>
<line x1="880.0" y1="378.0" x2="880.0" y2="410.0" stroke="#5a6b7a" stroke-width="0.8"/>
<line x1="760.0" y1="404.0" x2="880.0" y2="404.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="760.0,404.0 769.0,401.0 769.0,407.0" fill="#8c2f0f"/>
<polygon points="880.0,404.0 871.0,401.0 871.0,407.0" fill="#8c2f0f"/>
<text x="820.0" y="398.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" >1.000</text>
<line x1="1008.0" y1="190.0" x2="1036.0" y2="190.0" stroke="#5a6b7a" stroke-width="0.8"/>
<line x1="1008.0" y1="310.0" x2="1036.0" y2="310.0" stroke="#5a6b7a" stroke-width="0.8"/>
<line x1="1030.0" y1="190.0" x2="1030.0" y2="310.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="1030.0,190.0 1027.0,199.0 1033.0,199.0" fill="#8c2f0f"/>
<polygon points="1030.0,310.0 1027.0,301.0 1033.0,301.0" fill="#8c2f0f"/>
<text x="1022.0" y="250.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" transform="rotate(-90 1022.0 250.0)">1.000</text>
<line x1="640.0" y1="436.0" x2="1000.0" y2="436.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="640.0,436.0 649.0,433.0 649.0,439.0" fill="#8c2f0f"/>
<polygon points="1000.0,436.0 991.0,433.0 991.0,439.0" fill="#8c2f0f"/>
<text x="820.0" y="430.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" >3.000</text>
<text x="820.0" y="462.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" >4× Ø0.250 THRU on 1.000 × 1.000 square, centered</text>
@@PROFILE_PATH@@
<text x="270.0" y="584.0" font-family="DejaVu Sans, sans-serif" font-size="13" fill="#16324f" text-anchor="middle" font-weight="bold" >SIDE PROFILE — BEND</text>
<line x1="116.0" y1="610.0" x2="116.0" y2="850.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="116,610.0 113,619.0 119,619.0" fill="#8c2f0f"/>
<polygon points="116,850.0 113,841.0 119,841.0" fill="#8c2f0f"/>
<text x="108.0" y="730.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" transform="rotate(-90 108.0 730.0)">2.000</text>
<line x1="150.0" y1="886.0" x2="390.0" y2="886.0" stroke="#8c2f0f" stroke-width="1.1"/>
<polygon points="150.0,886 159.0,883 159.0,889" fill="#8c2f0f"/>
<polygon points="390.0,886 381.0,883 381.0,889" fill="#8c2f0f"/>
<text x="270.0" y="880.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="middle" font-weight="bold" >2.000</text>
<line x1="336.0" y1="839.2" x2="402.0" y2="799.2" stroke="#8c2f0f" stroke-width="1.0"/>
<text x="406.0" y="795.2" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="start" font-weight="bold" >0.090 THK (both legs)</text>
<line x1="186.0" y1="814.0" x2="316.0" y2="748.0" stroke="#8c2f0f" stroke-width="1.0"/>
<text x="320.0" y="744.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="start" font-weight="bold" >R0.125 INSIDE (chosen)</text>
<line x1="152.4" y1="847.6" x2="146.4" y2="903.6" stroke="#8c2f0f" stroke-width="1.0"/>
<text x="142.4" y="921.6" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#8c2f0f" text-anchor="start" font-weight="bold" >R0.215 OUTSIDE (= R0.125 + 0.090)</text>
<text x="700.0" y="560.0" font-family="DejaVu Sans, sans-serif" font-size="13.5" fill="#16324f" text-anchor="start" font-weight="bold" >NOTES / ASSUMPTIONS</text>
<text x="700.0" y="584.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >1. Inside bend radius R0.125 CHOSEN (David's suggested range</text>
<text x="700.0" y="603.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >    0.09–0.125); outside radius concentric, R0.215.</text>
<text x="700.0" y="622.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >2. Countersink: 82° included angle (US standard), major dia</text>
<text x="700.0" y="641.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >    Ø0.250 at the surface, depth 0.072. Countersink is on the</text>
<text x="700.0" y="660.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >    OUTER (back) face of the top leg — holes are drilled from</text>
<text x="700.0" y="679.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >    the back so heads seat away from the mating surface.</text>
<text x="700.0" y="698.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >3. Hole patterns are centered on each leg's 3.000 × 2.000 face.</text>
<text x="700.0" y="717.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >4. Material thickness 0.090 throughout; bend angle 90°.</text>
<text x="700.0" y="736.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >5. VERIFIED (trimesh, on the exported STL): watertight, genus 8</text>
<text x="700.0" y="755.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >    (= 8 through holes), bbox 3.000 × 2.000 × 2.000, center hole</text>
<text x="700.0" y="774.0" font-family="DejaVu Sans, sans-serif" font-size="12" fill="#16324f" text-anchor="start" font-weight="normal" >    Ø1.0000, CSK angle 82.1°, bolt-circle radius 0.749–0.750.</text>
<line x1="40.0" y1="1084.0" x2="1200.0" y2="1084.0" stroke="#5a6b7a" stroke-width="1.0"/>
<text x="48.0" y="1110.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#16324f" text-anchor="start" font-weight="normal" >PART: Bent bracket, 90°, 8 holes (1 + 3 CSK + 4)</text>
<text x="48.0" y="1132.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#16324f" text-anchor="start" font-weight="normal" >SOURCE: Sculta-Pipe script 'bent_bracket' via swarm-core MCP service; STL in millimetres (bent-bracket.stl)</text>
<text x="1192.0" y="1110.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#16324f" text-anchor="end" font-weight="bold" >UNITS: INCH</text>
<text x="1192.0" y="1132.0" font-family="DejaVu Sans, sans-serif" font-size="12.5" fill="#16324f" text-anchor="end" font-weight="normal" >DATE: 2026-12-13</text>
</svg>'''


def section_points_in(mesh):
    """Mid-width section segment endpoints as (y, z) points in inches."""
    segs = trimesh.intersections.mesh_plane(
        mesh, plane_normal=[1, 0, 0], plane_origin=[0, 0, 0],
        return_faces=False)
    if segs is None or len(segs) == 0:
        raise SystemExit("section at x=0 returned no segments")
    pts = segs.reshape(-1, 3)
    yz = np.column_stack([pts[:, 1], pts[:, 2]]) / MM
    return np.unique(np.round(yz, 6), axis=0)


def classify(yz):
    """Assign each section point to its nearest profile feature
    (exclusive: overlapping tolerance bands near the bend tangents
    scramble sort order, so nearest-feature wins)."""
    d = yz - CENTER
    r = np.hypot(d[:, 0], d[:, 1])
    theta = np.degrees(np.arctan2(d[:, 1], d[:, 0]))
    in_sector = (theta <= 0.0) & (theta >= -90.0)
    INF = np.inf
    dist = {
        "outer_bend": np.where(in_sector, np.abs(r - R_OUT), INF),
        "inner_bend": np.where(in_sector, np.abs(r - R_IN), INF),
        "outer_face": np.where(yz[:, 1] >= CENTER[1], np.abs(yz[:, 0] - 1.000), INF),
        "inner_face": np.where(yz[:, 1] >= CENTER[1], np.abs(yz[:, 0] - 0.910), INF),
        "bottom":     np.where(yz[:, 0] <= CENTER[0], np.abs(yz[:, 1] - 0.000), INF),
        "horiz_top":  np.where(yz[:, 0] <= CENTER[0], np.abs(yz[:, 1] - THK), INF),
        "tip":        np.abs(yz[:, 0] + 1.000),
        "top_edge":   np.abs(yz[:, 1] - 2.000),
    }
    names = list(dist)
    D = np.column_stack([dist[n] for n in names])
    best = np.argmin(D, axis=1)
    bestd = D[np.arange(len(yz)), best]
    return {n: yz[(best == i) & (bestd < 0.01)] for i, n in enumerate(names)}


def build_outline(cls):
    def theta_of(p):
        dd = p - CENTER
        return np.degrees(np.arctan2(dd[1], dd[0]))

    chains = [
        sorted(cls["outer_face"], key=lambda p: -p[1]),        # z desc
        sorted(cls["outer_bend"], key=lambda p: -theta_of(p)),  # 0 -> -90 deg
        sorted(cls["bottom"],     key=lambda p: -p[0]),        # y desc
        sorted(cls["tip"],        key=lambda p:  p[1]),        # z asc
        sorted(cls["horiz_top"],  key=lambda p:  p[0]),        # y asc
        sorted(cls["inner_bend"], key=lambda p:  theta_of(p)),  # -90 -> 0 deg
        sorted(cls["inner_face"], key=lambda p:  p[1]),        # z asc
    ]
    out, seen = [], set()
    for chain in chains:
        for p in chain:
            k = (round(float(p[0]), 4), round(float(p[1]), 4))
            if k not in seen:
                seen.add(k)
                out.append(p)
    return out


def verify(cls, outline):
    for name, target in (("outer_bend", R_OUT), ("inner_bend", R_IN)):
        pts = cls[name]
        if len(pts) < 8:
            raise SystemExit(f"{name}: only {len(pts)} points — section suspect")
        dd = pts - CENTER
        rad = np.hypot(dd[:, 0], dd[:, 1])
        dev = float(np.abs(rad - target).max())
        print(f"{name}: n={len(pts)} radius min={rad.min():.4f} max={rad.max():.4f} "
              f"mean={rad.mean():.4f} target={target} max dev={dev:.4f} in")
        if dev > 0.005:
            raise SystemExit(f"{name}: radius deviation {dev:.4f} in exceeds 0.005 in")
    first, last = outline[0], outline[-1]
    if not (abs(first[0] - 1.0) < 0.01 and abs(first[1] - 2.0) < 0.01):
        raise SystemExit(f"outline should start at (1.000, 2.000), starts at {first}")
    if not (abs(last[0] - 0.91) < 0.01 and abs(last[1] - 2.0) < 0.01):
        raise SystemExit(f"outline should end at (0.910, 2.000), ends at {last}")
    print(f"outline: {len(outline)} points, start {first}, end {last}")


def svg_path(outline):
    # Drawing mapping (matches the rest of the blueprint): 120 px per inch,
    # part y=1.000 at u=150, part z=0 at v=850, z up.
    pts = [(150.0 + (1.0 - float(p[0])) * 120.0, 850.0 - float(p[1]) * 120.0)
           for p in outline]
    d = "M " + " L ".join(f"{u:.1f} {v:.1f}" for u, v in pts) + " Z"
    return f'<path d="{d}" fill="none" stroke="#16324f" stroke-width="2"/>'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stl", required=True)
    ap.add_argument("--out-dir", default=".")
    args = ap.parse_args()

    mesh = trimesh.load(args.stl)
    yz = section_points_in(mesh)
    cls = classify(yz)
    outline = build_outline(cls)
    verify(cls, outline)

    svg = TEMPLATE.replace("@@PROFILE_PATH@@", svg_path(outline))
    out = __import__("pathlib").Path(args.out_dir)
    (out / "bent-bracket-blueprint.svg").write_text(svg)
    print("wrote", out / "bent-bracket-blueprint.svg")
    try:
        import cairosvg
        cairosvg.svg2png(bytestring=svg.encode(),
                         write_to=str(out / "bent-bracket-blueprint.png"),
                         output_width=1984, output_height=1888)
        print("wrote", out / "bent-bracket-blueprint.png")
    except ImportError:
        print("WARNING: cairosvg not available — PNG not rendered", file=sys.stderr)


if __name__ == "__main__":
    main()
