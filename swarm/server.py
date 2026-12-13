#!/usr/bin/env python3
"""Sculta Swarm MCP Server.

Wraps the Sculta headless 3D modeling engine (GPL-3.0, invoked strictly as
a subprocess through its CLI) in a network MCP service for David's agent
swarm, and adds the capabilities the engine does not have on its own:
multi-angle visual snapshot rendering as MCP image content, a print-slicing
tool that runs OrcaSlicer (x86-64, under qemu-user emulation on this
aarch64 host) with David's recovered Ender-3 S1 Pro profiles, and a
mesh-section tool that cuts stored parts with section planes and emits
true-scale SVG outline drawings generated from the real geometry.

Transport: MCP Streamable HTTP (JSON response mode), bound to the swarm-core
tailnet address only. No authentication: the Tailscale tailnet is the trust
boundary. Never expose this port publicly.

State on disk (under SCULTA_HOME, default ~/sculta-service):
  parts/<name>.sculta   stored Sculta-Pipe scripts (the source of truth)
  parts/<name>.json     last inspect observation for the part
  exports/<name>.<fmt>  exported meshes (stl/glb/obj/3mf/step)
  renders/<name>_<view>.png
  gcode/<name>/         OrcaSlicer output
  sections/<name>_sections_<axis>.svg   section outline drawings (mm)

Python 3 standard library only. No pip dependencies.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
HOME = Path(os.environ.get("SCULTA_HOME", str(Path.home() / "sculta-service")))
BIND = os.environ.get("SCULTA_BIND", "100.98.186.125")
PORT = int(os.environ.get("SCULTA_PORT", "8765"))
SCULTA_BIN = HOME / "engine" / "node_modules" / ".bin" / "sculta"
DOCS_DIR = Path(__file__).resolve().parent / "docs"
ORCA_DIR = HOME / "orca"
PARTS_DIR = HOME / "parts"
EXPORTS_DIR = HOME / "exports"
RENDERS_DIR = HOME / "renders"
GCODE_DIR = HOME / "gcode"
SECTIONS_DIR = HOME / "sections"
for d in (PARTS_DIR, EXPORTS_DIR, RENDERS_DIR, GCODE_DIR, SECTIONS_DIR):
    d.mkdir(parents=True, exist_ok=True)

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
VIEWS = ("quad", "iso", "front", "back", "right", "left", "top")
EXPORT_FORMATS = ("stl", "glb", "obj", "3mf", "step")
# Filament profiles copied from David's recovered Creality Print config.
FILAMENTS = {
    "PETG": "david-filament.json",        # CR-PETG: nozzle 230 C, bed 80 C
    "PLA": "david-filament-pla.json",
}
BRIM_CONTACT_MM2 = 500.0  # David's rule: under 500 mm^2 bed contact -> brim
# Estimate-vs-actual log (Luna's sandbox, 6 completed prints, Nov 2026):
# ratios 1.00, 1.05, 1.14, 1.15, 1.16, 1.31 -> median ~1.15.
ESTIMATE_CORRECTION = 1.15

_lock = threading.Lock()  # serialize engine/slicer subprocesses


def run(cmd, timeout=120, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    return p.returncode, p.stdout, p.stderr


def sculta_eval(script_path: Path, extra_args: list[str], timeout=120):
    cmd = [str(SCULTA_BIN), "eval", "--json", "--strict", "--unit", "mm",
           *extra_args, str(script_path)]
    rc, out, err = run(cmd, timeout=timeout)
    obs = None
    try:
        obs = json.loads(out)
    except Exception:
        pass
    return rc, obs, out, err


def part_paths(name: str):
    return PARTS_DIR / f"{name}.sculta", PARTS_DIR / f"{name}.json"


def load_meta(name: str):
    _, meta_path = part_paths(name)
    if meta_path.exists():
        try:
            return json.loads(meta_path.read_text())
        except Exception:
            return None
    return None


def summarize_part(obs: dict, name: str) -> dict:
    """Pull the caller-facing inspect summary for one part out of an
    engine observation."""
    parts = obs.get("parts", {})
    info = parts.get(name)
    if info is None:
        return {"name": name, "found": False,
                "available_parts": sorted(parts.keys())}
    size = info.get("size", [0, 0, 0])
    return {
        "name": name,
        "found": True,
        "size_mm": {"x": size[0], "y": size[1], "z": size[2]},
        "bbox_min_mm": info.get("bbox_min"),
        "bbox_max_mm": info.get("bbox_max"),
        "volume_mm3": round(info.get("volume", 0), 2),
        "surface_area_mm2": round(info.get("surface_area", 0), 2),
        "faces": info.get("faces"),
        "triangles": info.get("tris"),
        "components": info.get("components"),
        "genus": info.get("genus"),
        "watertight": bool(info.get("watertight")),
        "non_manifold_edges": info.get("non_manifold_edges"),
        "boundary_edges": info.get("boundary_edges"),
        "unit": "mm",
    }


# --------------------------------------------------------------------------
# Tool implementations. Each returns a list of MCP content blocks.
# --------------------------------------------------------------------------
def text_block(s: str):
    return {"type": "text", "text": s}


def tool_model_part(args: dict):
    name = args.get("name", "")
    script = args.get("script", "")
    if not NAME_RE.match(name):
        return [text_block("ERROR: `name` must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ "
                           "(letters, digits, underscore, hyphen; no spaces or path separators).")], True
    if not script.strip():
        return [text_block("ERROR: `script` is empty. Provide a Sculta-Pipe script; "
                           "see the get_docs topic 'quickstart' for a worked example.")], True
    # Stored scripts are self-contained: guarantee the mm unit line so
    # render/export behave identically to eval.
    if "units(" not in script:
        script = 'units("mm")\n' + script
    script_path, meta_path = part_paths(name)
    with _lock:
        script_path.write_text(script)
        rc, obs, out, err = sculta_eval(script_path, [], timeout=120)
        if rc != 0 or obs is None or not obs.get("ok", False):
            detail = (err or out or "").strip()[:3000]
            return [text_block(
                f"ERROR: the engine rejected the script for part '{name}' "
                f"(exit code {rc}). Fix the script and call model_part again.\n{detail}")], True
        summary = summarize_part(obs, name)
        if not summary.get("found"):
            avail = ", ".join(summary.get("available_parts", []))
            return [text_block(
                f"ERROR: the script ran but defines no part named '{name}'. "
                f"Parts it defines: {avail}. The deliverable part's variable name must "
                f"equal `name`, and it must be the LAST part assigned in the script "
                f"(the engine exports/renders the last-modified part by default).")], True
        # Creation order comes from the SCRIPT's own assignment sequence:
        # the engine exports/renders the last-ASSIGNED part. (The engine's
        # observation "diff" string lists parts alphabetically and must not
        # be used for ordering.)
        order = []
        for line in script.splitlines():
            m = re.match(r"\s*([A-Za-z0-9_]+)\s*=[^=]", line)
            if m:
                order.append(m.group(1))
        meta = {
            "name": name,
            "script_sha256": hashlib.sha256(script.encode()).hexdigest(),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "observation": obs,
            "creation_order": order,
        }
        meta_path.write_text(json.dumps(meta, indent=1))
    lines = [
        f"Part '{name}' modeled and stored on swarm-core.",
        f"Size (mm): {summary['size_mm']['x']} x {summary['size_mm']['y']} x {summary['size_mm']['z']}",
        f"Volume: {summary['volume_mm3']} mm^3 | Surface area: {summary['surface_area_mm2']} mm^2",
        f"Faces: {summary['faces']} | Triangles: {summary['triangles']} | Components: {summary['components']} | Genus: {summary['genus']}",
        f"Watertight/manifold: {'YES' if summary['watertight'] else 'NO'} "
        f"(non-manifold edges: {summary['non_manifold_edges']}, boundary edges: {summary['boundary_edges']})",
        f"Engine eval time: {obs.get('elapsed_ms')} ms",
    ]
    if order and order[-1] != name:
        lines.append(
            f"WARNING: the last part created by the script is '{order[-1]}', not '{name}'. "
            "export_mesh and render_snapshot act on the last-created part; reorder the "
            "script so the deliverable is assigned last.")
    warnings = obs.get("warnings") or []
    if warnings:
        lines.append("Engine warnings: " + json.dumps(warnings)[:800])
    lines.append("Next: render_snapshot to see it, export_mesh for an STL, slice_for_print to slice it.")
    return [text_block("\n".join(lines))], False


def tool_render_snapshot(args: dict):
    name = args.get("name", "")
    if not NAME_RE.match(name):
        return [text_block("ERROR: invalid part name.")], True
    script_path, _ = part_paths(name)
    if not script_path.exists():
        return [text_block(f"ERROR: no stored part named '{name}'. Model it first with model_part "
                           "(list_parts shows what is stored).")], True
    views = args.get("views") or ["quad"]
    views = [v for v in views if v in VIEWS]
    if not views:
        return [text_block(f"ERROR: `views` must be a subset of {list(VIEWS)}.")], True
    size = int(args.get("size", 512))
    size = max(256, min(1024, size))
    blocks = []
    made = []
    with _lock:
        for v in views:
            out_png = RENDERS_DIR / f"{name}_{v}.png"
            rc, out, err = run([str(SCULTA_BIN), "render", "--view", v, "--size", str(size),
                                "--out", str(out_png), str(script_path)], timeout=120)
            if rc != 0 or not out_png.exists():
                return [text_block(f"ERROR: render of view '{v}' failed (exit {rc}). "
                                   f"{(err or out).strip()[:1500]}")], True
            data = base64.b64encode(out_png.read_bytes()).decode()
            blocks.append({"type": "image", "data": data, "mimeType": "image/png"})
            made.append(f"{v}: {out_png} ({out_png.stat().st_size} bytes)")
    blocks.insert(0, text_block(
        f"Snapshots of part '{name}' ({size}x{size} px, Z-up, units mm). "
        "'quad' is a 4-view composite (iso/front/top/right). Files on swarm-core:\n" +
        "\n".join(made)))
    return blocks, False


def tool_export_mesh(args: dict):
    name = args.get("name", "")
    if not NAME_RE.match(name):
        return [text_block("ERROR: invalid part name.")], True
    script_path, _ = part_paths(name)
    if not script_path.exists():
        return [text_block(f"ERROR: no stored part named '{name}'. Model it first with model_part.")], True
    fmt = (args.get("format") or "stl").lower()
    if fmt not in EXPORT_FORMATS:
        return [text_block(f"ERROR: format must be one of {list(EXPORT_FORMATS)}.")], True
    out_file = EXPORTS_DIR / f"{name}.{fmt}"
    with _lock:
        rc, obs, out, err = sculta_eval(script_path, ["--out", str(out_file)], timeout=120)
    if rc != 0 or not out_file.exists():
        return [text_block(f"ERROR: export failed (exit {rc}). {(err or out).strip()[:1500]}")], True
    return [text_block(
        f"Exported part '{name}' to {out_file} ({out_file.stat().st_size} bytes, format {fmt}). "
        "The exported solid is the last part assigned in the stored script. "
        "For 3D printing use format 'stl' and then slice_for_print.")], False


# --------------------------------------------------------------------------
# Mesh sectioning (pure stdlib). Drawings are generated from sections of
# the actual mesh — never hand-drawn — so a drawing cannot diverge from
# the model. (House rule since 2026-12-13, when a hand-placed SVG arc
# with an inverted sweep flag shipped a wrong bend radius on a blueprint
# whose STL was correct.)
# --------------------------------------------------------------------------
SECTION_AXES = {"x": 0, "y": 1, "z": 2}
# 2D projection per section axis: the two remaining axes, in order. The
# second one is drawn pointing UP in the SVG.
SECTION_PLANES = {0: ("y", "z"), 1: ("x", "z"), 2: ("x", "y")}
SECTION_COLORS = ("#16324f", "#b3541e", "#2e7d32", "#6a3fa0", "#8c2f0f", "#005f73")
FACE_NUDGE_MM = 0.01  # sections at fraction 0/1 are cut this far inside the face


def _load_stl_triangles(path: Path):
    """Parse an STL file (binary or ASCII) with the standard library only.
    Returns (triangles, bbox_min, bbox_max); triangles are tuples of three
    (x, y, z) float tuples, in the file's units (mm for this service)."""
    data = path.read_bytes()
    tris = []
    if len(data) >= 84:
        (count,) = struct.unpack_from("<I", data, 80)
        if count > 0 and 84 + 50 * count == len(data):
            for i in range(count):
                v = struct.unpack_from("<12f", data, 84 + 50 * i)
                tris.append((v[3:6], v[6:9], v[9:12]))
    if not tris:
        verts = []
        for m in re.finditer(
                r"vertex\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)",
                data.decode("utf-8", "replace")):
            verts.append((float(m.group(1)), float(m.group(2)), float(m.group(3))))
        for i in range(0, len(verts) - 2, 3):
            tris.append((verts[i], verts[i + 1], verts[i + 2]))
    if not tris:
        raise ValueError(f"no triangles parsed from {path}")
    lo = [min(t[v][a] for t in tris for v in range(3)) for a in range(3)]
    hi = [max(t[v][a] for t in tris for v in range(3)) for a in range(3)]
    return tris, lo, hi


def _section_loops(tris, axis: int, pos: float):
    """Cut the mesh with the plane coord[axis] == pos and chain the
    intersection segments into outline loops. Returns a list of
    (points, closed) pairs; points is a list of (u, v) points in mm (see
    SECTION_PLANES for the axis mapping) without a repeated closing
    point, and closed says whether the chain returned to its start
    point. Note: at a point where the section boundary touches itself,
    the greedy chain may take either branch — the drawn segments are
    the true boundary either way; only the loop decomposition differs."""
    # A plane resting exactly on vertices makes edge tests degenerate;
    # shift by a micron until no vertex is on the plane (max shift 5 um,
    # geometrically irrelevant at drawing scale).
    for _ in range(6):
        if all(abs(t[v][axis] - pos) > 1e-9 for t in tris for v in range(3)):
            break
        pos += 1e-6
    segments = []
    for tri in tris:
        pts = []
        for a in range(3):
            p, q = tri[a], tri[(a + 1) % 3]
            dp, dq = p[axis] - pos, q[axis] - pos
            if (dp < 0) != (dq < 0):
                t = dp / (dp - dq)
                pts.append(tuple(p[k] + t * (q[k] - p[k]) for k in range(3)))
        if len(pts) == 2 and pts[0] != pts[1]:
            segments.append((pts[0], pts[1]))

    def key(p):
        return (round(p[0], 4), round(p[1], 4), round(p[2], 4))

    adj = defaultdict(list)
    for si, (p, q) in enumerate(segments):
        adj[key(p)].append((si, q))
        adj[key(q)].append((si, p))
    used = [False] * len(segments)
    others = [i for i in (0, 1, 2) if i != axis]
    loops = []
    for si, (p, q) in enumerate(segments):
        if used[si]:
            continue
        used[si] = True
        chain = [p, q]
        for at_head in (False, True):
            while True:
                cur = chain[0] if at_head else chain[-1]
                nxt = None
                for sj, other in adj[key(cur)]:
                    if not used[sj]:
                        nxt = (sj, other)
                        break
                if nxt is None:
                    break
                used[nxt[0]] = True
                if at_head:
                    chain.insert(0, nxt[1])
                else:
                    chain.append(nxt[1])
        closed = key(chain[0]) == key(chain[-1])
        loop = []
        for pt in chain:
            uv = (pt[others[0]], pt[others[1]])
            if not loop or uv != loop[-1]:
                loop.append(uv)
        if len(loop) > 1 and loop[0] == loop[-1]:
            loop.pop()
        if len(loop) >= 3:
            # Drop degenerate micro-loops: where the plane grazes a mesh
            # vertex, the crossing fan can chain into a zero-area loop a
            # few microns across. Real section outlines are orders of
            # magnitude larger; 1e-6 mm^2 is far below any real feature.
            area = 0.0
            for i in range(len(loop)):
                (x0, y0), (x1, y1) = loop[i], loop[(i + 1) % len(loop)]
                area += x0 * y1 - x1 * y0
            if abs(area) / 2.0 >= 1e-6:
                loops.append((loop, closed))
    return loops


def _sections_svg(label, axis_name, sections):
    """Build the overlay SVG. `sections` is a list of dicts with keys
    label, pos_mm, loops. Units: 1 SVG user unit = 1 mm; width/height are
    set in mm, so the drawing is true-scale. The second projected axis
    points up (SVG y is flipped)."""
    all_pts = [pt for s in sections for loop, _c in s["loops"] for pt in loop]
    umin = min(p[0] for p in all_pts)
    umax = max(p[0] for p in all_pts)
    vmin = min(p[1] for p in all_pts)
    vmax = max(p[1] for p in all_pts)
    margin = 5.0
    legend_h = 6.0 * len(sections) + 4.0
    width = (umax - umin) + 2 * margin
    # Keep the longest legend line inside the canvas (legend text starts
    # at margin + 18 mm and runs ~1.9 mm per character at font-size 3.6).
    legend_texts = [f'{s["label"]}: {axis_name} = {s["pos_mm"]:.3f} mm' for s in sections]
    if legend_texts:
        width = max(width, margin + 18.0 + 1.9 * max(len(t) for t in legend_texts))
    height = (vmax - vmin) + 2 * margin + legend_h
    u_name, v_name = SECTION_PLANES[SECTION_AXES[axis_name]]

    def sx(u):
        return u - umin + margin

    def sy(v):
        return legend_h + margin + (vmax - v)

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.2f}mm" '
        f'height="{height:.2f}mm" viewBox="0 0 {width:.2f} {height:.2f}">',
        f"<title>Sections of {label} perpendicular to the {axis_name} axis. "
        f"Units: millimetres, true scale (1 SVG unit = 1 mm). Horizontal axis: "
        f"{u_name} (mm, increasing right). Vertical axis: {v_name} (mm, increasing "
        f"up). Outlines are sectioned from the actual mesh, not drawn from the "
        f"modeling script.</title>",
        f'<rect x="0" y="0" width="{width:.2f}" height="{height:.2f}" fill="#ffffff"/>',
    ]
    for i, s in enumerate(sections):
        color = SECTION_COLORS[i % len(SECTION_COLORS)]
        y = 5.0 + 6.0 * i
        out.append(
            f'<line x1="{margin:.1f}" y1="{y - 1.2:.1f}" x2="{margin + 8:.1f}" '
            f'y2="{y - 1.2:.1f}" stroke="{color}" stroke-width="0.6"/>')
        out.append(
            f'<text x="{margin + 10:.1f}" y="{y:.1f}" font-family="sans-serif" '
            f'font-size="3.6" fill="{color}">{s["label"]}: {axis_name} = '
            f'{s["pos_mm"]:.3f} mm</text>')
    for i, s in enumerate(sections):
        color = SECTION_COLORS[i % len(SECTION_COLORS)]
        out.append(f'<g fill="none" stroke="{color}" stroke-width="0.25">')
        for loop, closed in s["loops"]:
            d = "M " + " L ".join(f"{sx(u):.3f} {sy(v):.3f}" for u, v in loop)
            if closed:
                d += " Z"
            out.append(f'<path d="{d}"/>')
        out.append("</g>")
    out.append("</svg>")
    return "\n".join(out) + "\n"


def tool_section_svg(args: dict):
    name = args.get("name", "") or ""
    stl_arg = args.get("stl_path", "") or ""
    if stl_arg:
        stl = Path(stl_arg)
        if stl.suffix.lower() != ".stl" or not stl.exists():
            return [text_block(f"ERROR: stl_path '{stl_arg}' is not an existing .stl file.")], True
        if HOME.resolve() not in stl.resolve().parents:
            return [text_block(f"ERROR: stl_path must be under the service home ({HOME}); "
                               f"'{stl_arg}' is not.")], True
        label = stl.stem
    elif name:
        if not NAME_RE.match(name):
            return [text_block("ERROR: invalid part name.")], True
        script_path, _ = part_paths(name)
        if not script_path.exists():
            return [text_block(f"ERROR: no stored part named '{name}'. Model it first with "
                               "model_part (list_parts shows what is stored).")], True
        stl = EXPORTS_DIR / f"{name}.stl"
        with _lock:
            rc, obs, out, err = sculta_eval(script_path, ["--out", str(stl)], timeout=120)
        if rc != 0 or not stl.exists():
            return [text_block(f"ERROR: STL export for sectioning failed (exit {rc}). "
                               f"{(err or out).strip()[:1200]}")], True
        label = name
    else:
        return [text_block("ERROR: provide `name` (a stored part) or `stl_path` "
                           "(an .stl file under the service home).")], True

    axis_name = (args.get("axis") or "x").lower()
    if axis_name not in SECTION_AXES:
        return [text_block("ERROR: `axis` must be 'x', 'y' or 'z'.")], True
    axis = SECTION_AXES[axis_name]
    try:
        tris, lo, hi = _load_stl_triangles(stl)
    except Exception as exc:
        return [text_block(f"ERROR: could not parse STL {stl}: {exc}")], True
    span = hi[axis] - lo[axis]
    if span <= 0:
        return [text_block(f"ERROR: part has zero extent along the {axis_name} axis.")], True

    # Resolve requested positions to (legend label, plane mm, result label).
    requested = []
    offsets = args.get("offsets_mm")
    if offsets:
        for off in offsets:
            pos = lo[axis] + float(off)
            if not (lo[axis] - 1e-6 <= pos <= hi[axis] + 1e-6):
                return [text_block(
                    f"ERROR: offset {off} mm is outside the part along {axis_name} "
                    f"(bbox {lo[axis]:.3f}..{hi[axis]:.3f} mm).")], True
            requested.append((f"offset {float(off):.3f} mm", pos,
                              f"offset {float(off):.3f} mm"))
    else:
        fractions = args.get("positions") or [0, 0.5, 1]
        for f in fractions:
            f = float(f)
            if not (0.0 <= f <= 1.0):
                return [text_block(f"ERROR: position fraction {f} is outside 0..1.")], True
            pos = lo[axis] + f * span
            note = ""
            if f == 0.0:
                pos += FACE_NUDGE_MM
                note = f" (nudged +{FACE_NUDGE_MM} mm inside the face)"
            elif f == 1.0:
                pos -= FACE_NUDGE_MM
                note = f" (nudged -{FACE_NUDGE_MM} mm inside the face)"
            tag = {0.0: "bottom", 0.5: "midline", 1.0: "top"}.get(f, f"fraction {f}")
            requested.append((tag, pos, f"{tag}{note}"))

    sections = []
    lines = []
    for lab, pos, result_lab in requested:
        loops = _section_loops(tris, axis, pos)
        if not loops:
            return [text_block(
                f"ERROR: section at {axis_name} = {pos:.3f} mm produced no outline — "
                "the plane misses the solid there, or the mesh is not watertight.")], True
        npts = sum(len(loop) for loop, _c in loops)
        nclosed = sum(1 for _l, c in loops if c)
        sections.append({"label": lab, "pos_mm": pos, "loops": loops})
        lines.append(f"- {result_lab}: {axis_name} = {pos:.3f} mm — {len(loops)} outline(s), "
                     f"{nclosed} closed, {npts} points total")
    svg = _sections_svg(label, axis_name, sections)
    out_file = SECTIONS_DIR / f"{label}_sections_{axis_name}.svg"
    out_file.write_text(svg)
    u_name, v_name = SECTION_PLANES[axis]
    header = [
        f"Section outlines for '{label}' written to {out_file} ({out_file.stat().st_size} bytes).",
        f"Source mesh: {stl} ({len(tris)} triangles, sectioned directly — outlines come "
        "from the mesh, never from the modeling script).",
        f"SVG units/scale: 1 SVG user unit = 1 mm; width/height are set in mm, so the "
        "drawing is TRUE SCALE. All sections are overlaid in one coordinate frame for "
        "direct shape comparison.",
        f"Projection: sections are perpendicular to the {axis_name} axis; the drawing's "
        f"horizontal axis is {u_name} (mm, increasing right) and its vertical axis is "
        f"{v_name} (mm, increasing up).",
        f"Part bounding box along {axis_name}: {lo[axis]:.3f}..{hi[axis]:.3f} mm.",
        "Sections (bottom = fraction 0 at the bbox minimum, midline = 0.5, top = 1):",
    ]
    return [text_block("\n".join(header + lines))], False


def _qemu_bin():
    """Newest usable qemu-x86_64. The distro qemu-user 8.2 (Ubuntu noble)
    segfaults inside OrcaSlicer (guest /proc/self/maps handling); the
    vendored Debian qemu 10.0.13 static-tree binary under ORCA_DIR/qemu10
    slices correctly, so it wins when present."""
    vendored = ORCA_DIR / "qemu10" / "usr" / "bin" / "qemu-x86_64"
    if vendored.exists():
        return str(vendored)
    for cand in ("/usr/bin/qemu-x86_64", shutil.which("qemu-x86_64")):
        if cand and Path(cand).exists():
            return cand
    return None


def _orca_available():
    binary = ORCA_DIR / "squashfs-root" / "bin" / "orca-slicer"
    sysroot = ORCA_DIR / "sysroot"
    return (_qemu_bin() is not None and binary.exists()
            and (sysroot / "lib64" / "ld-linux-x86-64.so.2").exists())


def _parse_gcode_stats(path: Path):
    """Read OrcaSlicer's own summary comments out of the produced G-code."""
    grams = None
    est = None
    layers = None
    with path.open(errors="replace") as f:
        head = [next(f, "") for _ in range(400)]
    tail = []
    with path.open(errors="replace") as f:
        for line in f:
            tail.append(line)
            if len(tail) > 60:
                tail.pop(0)
    for line in head + tail:
        m = re.search(r"filament used \[g\]\s*=\s*([0-9.]+)", line)
        if m:
            grams = float(m.group(1))
        m = re.search(r"estimated printing time \(normal mode\)\s*=\s*(.+)", line)
        if m:
            est = m.group(1).strip()
        m = re.search(r"total layers count\s*=\s*(\d+)", line) or \
            re.search(r"total layer number:\s*(\d+)", line)
        if m:
            layers = int(m.group(1))
    return grams, est, layers


def _est_to_seconds(est: str):
    total = 0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])", est or ""):
        total += float(num) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit]
    return int(total) if total else None


def tool_slice_for_print(args: dict):
    name = args.get("name", "")
    if not NAME_RE.match(name):
        return [text_block("ERROR: invalid part name.")], True
    script_path, _ = part_paths(name)
    if not script_path.exists():
        return [text_block(f"ERROR: no stored part named '{name}'. Model it first with model_part.")], True
    material = (args.get("material") or "PETG").upper()
    if material not in FILAMENTS:
        return [text_block(
            f"ERROR: no recovered Ender-3 S1 Pro filament profile for material '{material}'. "
            f"Profiles on hand: {sorted(FILAMENTS)}. (ASA/PETG/PLA filament is in stock at the "
            "house, but only PETG and PLA profiles have been recovered from David's own G-code; "
            "do not slice other materials until a profile exists.)")], True
    brim_arg = (args.get("brim") or "auto").lower()
    if brim_arg not in ("auto", "always", "never"):
        return [text_block("ERROR: brim must be 'auto', 'always' or 'never'.")], True

    stl = EXPORTS_DIR / f"{name}.stl"
    with _lock:
        rc, obs, out, err = sculta_eval(script_path, ["--out", str(stl)], timeout=120)
        if rc != 0 or not stl.exists():
            return [text_block(f"ERROR: STL export before slicing failed (exit {rc}). "
                               f"{(err or out).strip()[:1200]}")], True
        meta = load_meta(name) or {}
        summary = summarize_part(meta.get("observation", {}), name) \
            if meta.get("observation") else {"found": False}

    # Brim rule (David): parts with < 500 mm^2 of bed contact get a brim.
    # Contact area is estimated as footprint x volumetric fill factor; it is
    # a heuristic and is reported as one.
    contact_est = None
    if summary.get("found"):
        sx, sy, sz = summary["size_mm"]["x"], summary["size_mm"]["y"], summary["size_mm"]["z"]
        if sz > 0:
            fill = summary["volume_mm3"] / max(1.0, sx * sy * sz)
            contact_est = round(sx * sy * fill, 1)
    use_brim = brim_arg == "always" or (
        brim_arg == "auto" and contact_est is not None and contact_est < BRIM_CONTACT_MM2)

    if not _orca_available():
        return [text_block(
            f"STL staged for part '{name}': {stl} ({stl.stat().st_size} bytes).\n"
            "SLICER GAP: OrcaSlicer is not runnable on swarm-core right now "
            "(x86-64 binary + qemu-user + x86-64 loader sysroot not all present), so NO "
            "G-code was produced and no time/grams estimate exists. Do not quote a print "
            "time for this part. The STL is ready to slice on Luna's sandbox with the "
            "proven local OrcaSlicer launcher instead.")], False

    outdir = GCODE_DIR / name
    outdir.mkdir(parents=True, exist_ok=True)
    for old in outdir.glob("*.gcode"):
        old.unlink()
    sq = ORCA_DIR / "squashfs-root"
    bundle = ORCA_DIR / "host-libs" / "lib"
    sysroot = ORCA_DIR / "sysroot"
    profiles = ORCA_DIR / "profiles"
    process = "david-process-brim.json" if use_brim else "david-process.json"
    ld = f"{bundle}:{sq}/lib/orca-runtime:{sq}/usr/lib:{sq}/lib:{sysroot}/lib/x86_64-linux-gnu"
    cmd = [_qemu_bin(), "-L", str(sysroot), str(sq / "bin" / "orca-slicer"),
           "--load-settings", f"{profiles}/david-machine.json;{profiles}/{process}",
           "--load-filaments", str(profiles / FILAMENTS[material]),
           "--slice", "0", "--outputdir", str(outdir), str(stl)]
    try:
        with _lock:
            rc, out, err = run(cmd, timeout=1500, env_extra={"LD_LIBRARY_PATH": ld})
    except subprocess.TimeoutExpired:
        return [text_block(
            f"ERROR: OrcaSlicer under qemu emulation exceeded 25 minutes on part '{name}' "
            "and was stopped. The STL is staged at " + str(stl) + "; slice it on Luna's "
            "sandbox instead.")], True
    gcodes = sorted(outdir.glob("*.gcode"))
    if rc != 0 or not gcodes:
        return [text_block(
            f"ERROR: OrcaSlicer failed on part '{name}' (exit {rc}). "
            f"{(err or out).strip()[-1800:]}\nSTL staged at {stl}.")], True
    gcode = gcodes[0]
    grams, est, layers = _parse_gcode_stats(gcode)
    secs = _est_to_seconds(est) if est else None
    corrected = None
    if secs:
        c = int(secs * ESTIMATE_CORRECTION)
        corrected = f"{c // 3600}h {(c % 3600) // 60}m {c % 60}s"
    lines = [
        f"Sliced part '{name}' for the Ender-3 S1 Pro ({material}, "
        f"{'with brim' if use_brim else 'no brim'}).",
        f"G-code: {gcode} ({gcode.stat().st_size} bytes)",
        f"Filament: {grams} g" if grams is not None else "Filament: (not found in G-code header)",
        f"Slicer estimate: {est}" if est else "Slicer estimate: (not found in G-code header)",
    ]
    if layers:
        lines.append(f"Layers: {layers}")
    if corrected:
        lines.append(
            f"Corrected estimate (x{ESTIMATE_CORRECTION}, the median actual/estimated ratio "
            f"from David's estimate-vs-actual log): ~{corrected}. Slicer estimates for this "
            "printer have historically UNDER-read real print time; plan around the corrected figure.")
    if contact_est is not None:
        lines.append(
            f"Bed-contact estimate: ~{contact_est} mm^2 (footprint x fill factor, heuristic) "
            f"-> brim rule (< {BRIM_CONTACT_MM2:.0f} mm^2 gets a brim): "
            f"{'BRIM applied' if use_brim else 'no brim'}.")
    lines.append("Slicing only stages G-code. Uploading/starting a print is a separate, "
                 "human-approved step that this service does not perform.")
    return [text_block("\n".join(lines))], False


def tool_list_parts(args: dict):
    rows = []
    for meta_path in sorted(PARTS_DIR.glob("*.json")):
        meta = json.loads(meta_path.read_text())
        s = summarize_part(meta.get("observation", {}), meta["name"])
        if s.get("found"):
            rows.append(f"- {s['name']}: {s['size_mm']['x']}x{s['size_mm']['y']}x{s['size_mm']['z']} mm, "
                        f"{s['volume_mm3']} mm^3, watertight={'yes' if s['watertight'] else 'NO'}, "
                        f"updated {meta.get('updated_at')}")
        else:
            rows.append(f"- {meta['name']}: (inspect data unavailable)")
    if not rows:
        return [text_block("No parts are stored yet. Create one with model_part.")], False
    return [text_block("Stored parts on swarm-core:\n" + "\n".join(rows))], False


DOC_TOPICS = {
    "overview": "overview.md",
    "pipe-language": "pipe-language.md",
    "quickstart": "quickstart.md",
    "examples": "examples.md",
    "tools": "tools.md",
    "print-pipeline": "print-pipeline.md",
}


def tool_get_docs(args: dict):
    topic = (args.get("topic") or "overview").lower()
    if topic not in DOC_TOPICS:
        return [text_block(f"ERROR: unknown topic '{topic}'. Topics: {sorted(DOC_TOPICS)}. "
                           "The same documents are also published as MCP resources "
                           "(sculta://docs/<topic>).")], True
    path = DOCS_DIR / DOC_TOPICS[topic]
    if not path.exists():
        return [text_block(f"ERROR: document {path.name} is missing on the server.")], True
    return [text_block(path.read_text())], False


TOOLS = [
    {
        "name": "model_part",
        "description": (
            "Model a 3D part with the Sculta engine and store it on swarm-core under a name. "
            "The script is Sculta-Pipe, a declarative CSG language (Z-up, watertight solids). "
            "ALL UNITS ARE MILLIMETRES: the wrapper evaluates with --unit mm and prepends "
            "units(\"mm\") if the script lacks a units() call. Rules that matter: (1) the "
            "deliverable part's variable name must equal `name` and must be the LAST part "
            "assigned in the script, because export/render act on the last-created part; "
            "(2) primitives are centred on the origin (box(40,20,4) spans x -20..20, y -10..10, "
            "z -2..2); (3) booleans chain with pipes: plate | cut(hole, at=(15,5,0)). "
            "Returns the part's bounding-box size in mm, volume in mm^3, surface area, face and "
            "triangle counts, genus (through-hole count for simple parts), and the watertight/"
            "manifold verdict with non-manifold and boundary edge counts. A watertight=YES part "
            "with 0 non-manifold edges is printable geometry. On a script error the engine's "
            "message is returned verbatim so you can fix and retry. Read get_docs topics "
            "'quickstart' and 'pipe-language' before your first script. "
            "Example script for a 40x20x4 mm plate with four 3.2 mm holes: "
            "units(\"mm\") / plate = box(40, 20, 4) / hole = cyl(1.6, 8) / "
            "plate = plate | cut(hole, at=(-15,-5,0)) | cut(hole, at=(15,-5,0)) | "
            "cut(hole, at=(-15,5,0)) | cut(hole, at=(15,5,0))  (newlines separate statements)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "Part name: ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$. Must equal the script's deliverable variable name."},
                "script": {"type": "string",
                           "description": "Complete Sculta-Pipe script in millimetres. Replaces any previous script stored under this name."},
            },
            "required": ["name", "script"],
        },
    },
    {
        "name": "render_snapshot",
        "description": (
            "Render PNG snapshots of a stored part so you (or the user) can actually see it. "
            "Returns real MCP image content, one image per requested view. Views: 'quad' "
            "(4-view composite: iso/front/top/right — the best single default), 'iso', 'front', "
            "'back', 'right', 'left', 'top'. Size is square pixels, 256-1024, default 512. "
            "The part is rendered exactly as stored by model_part (last-assigned part, Z-up, mm). "
            "Always render and look before exporting or slicing a new design: a watertight "
            "verdict does not prove the shape is the one you intended."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Stored part name (see list_parts)."},
                "views": {"type": "array", "items": {"type": "string", "enum": list(VIEWS)},
                          "description": "Views to render. Default ['quad']."},
                "size": {"type": "integer", "description": "Square PNG size in px, 256-1024. Default 512."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "export_mesh",
        "description": (
            "Export a stored part to a mesh file on swarm-core and return its path and size. "
            "Formats: 'stl' (what the print pipeline consumes), 'glb' (default for viewers/"
            "scenes), 'obj', '3mf', 'step'. The exported solid is the last part assigned in "
            "the stored script. Exporting does not re-check your design intent — render first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Stored part name (see list_parts)."},
                "format": {"type": "string", "enum": list(EXPORT_FORMATS),
                           "description": "Mesh format. Default 'stl'."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "section_svg",
        "description": (
            "Cut a part with section planes and write a true-scale SVG of the section "
            "outlines. USE IT FOR: (1) comparing shapes directly — several sections are "
            "overlaid in ONE SVG in a single coordinate frame, so a bottom/midline/top "
            "family or two design variants can be diffed by eye; (2) generating blueprint "
            "or drawing views from REAL geometry; (3) verifying that a modeled shape "
            "matches a drawing (measure radii and thicknesses off the section outline "
            "instead of trusting the script that made the part). The outlines are "
            "sectioned from the actual exported mesh on the server — never derived from "
            "the Sculta script's intent. HOUSE RULE: engineering drawings and blueprint "
            "profiles are GENERATED FROM SECTIONS with this tool, never hand-drawn — a "
            "hand-placed SVG arc shipped a wrong bend radius on 2026-12-13 while the "
            "model itself was correct. INPUTS: `name` (a stored part; its STL is "
            "exported first) or `stl_path` (an .stl already on the server, under the "
            "service home). `axis` is the axis the section planes are perpendicular to: "
            "'x' draws the (y,z) profile, 'y' draws (x,z), 'z' draws (x,y); in every "
            "case the second listed axis points UP in the drawing. Positions are "
            "fractions of the bounding box along `axis` — 0 = bottom (the bbox minimum "
            "face), 0.5 = midline, 1 = top — given as `positions`, default [0, 0.5, 1]; "
            "or give `offsets_mm`, absolute offsets in mm from the bbox minimum, which "
            "overrides `positions`. A plane exactly on a face sections nothing, so "
            "fractions 0 and 1 are cut 0.01 mm inside the face (stated in the result). "
            "OUTPUT: the SVG path on swarm-core plus, per section, the plane position "
            "in mm, the outline count, how many outlines are closed, and the total "
            "outline point count. SVG SCALE: 1 user unit = 1 mm and width/height are "
            "set in mm — the drawing is true-scale; coordinates in the file are mm "
            "offsets inside the viewBox, with the part's own mm coordinates recoverable "
            "from the legend positions and the projection note in the result."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "Stored part name (see list_parts). Its STL is exported, then sectioned."},
                "stl_path": {"type": "string",
                             "description": "Absolute path of an .stl file on swarm-core (must be under the service home). Use instead of `name` to section a mesh that is not a stored part."},
                "axis": {"type": "string", "enum": ["x", "y", "z"],
                         "description": "Axis the section planes are perpendicular to. 'x' draws (y,z), 'y' draws (x,z), 'z' draws (x,y). Default 'x'."},
                "positions": {"type": "array", "items": {"type": "number"},
                              "description": "Section positions as fractions of the bounding box along `axis`: 0 = bottom, 0.5 = midline, 1 = top. Default [0, 0.5, 1]. Ignored when offsets_mm is given."},
                "offsets_mm": {"type": "array", "items": {"type": "number"},
                               "description": "Section positions as absolute offsets in mm from the bounding-box minimum along `axis`. Overrides `positions`."},
            },
        },
    },
    {
        "name": "slice_for_print",
        "description": (
            "Slice a stored part for David's Ender-3 S1 Pro (220x220x270 mm, 0.4 mm nozzle) "
            "with OrcaSlicer and his recovered profiles (0.2 mm layers, 2 walls, 100% sparse "
            "infill — his functional-part baseline). Exports the STL, slices it on swarm-core, "
            "and returns the G-code path on swarm-core, filament grams, layer count, and print "
            "time. Materials with recovered profiles: 'PETG' (default; CR-PETG 230 C / bed 80 C) "
            "and 'PLA'. Other materials are refused — no profile, no slice. Brim: 'auto' "
            "(default) applies David's rule — estimated bed contact under 500 mm^2 gets a brim; "
            "the contact estimate is footprint x fill factor and is reported as a heuristic. "
            "IMPORTANT: OrcaSlicer's time estimate UNDER-reads this printer's real time "
            "(estimate-vs-actual log, 6 completed prints: ratios 1.00-1.31, median ~1.15). The "
            "tool returns a corrected estimate; quote the corrected figure, never the raw one. "
            "Slicing only stages G-code — it never uploads to or starts the printer. If the "
            "slicer is unavailable on swarm-core the tool says so plainly and returns the "
            "staged STL path instead of inventing numbers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Stored part name (see list_parts)."},
                "material": {"type": "string", "enum": sorted(FILAMENTS),
                             "description": "Filament profile. Default 'PETG'."},
                "brim": {"type": "string", "enum": ["auto", "always", "never"],
                         "description": "Brim policy. Default 'auto' (David's 500 mm^2 rule)."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "list_parts",
        "description": (
            "List every part stored on swarm-core with its size in mm, volume in mm^3, "
            "watertight verdict, and last-updated time. Use this to discover what exists "
            "before rendering, exporting, or slicing."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_docs",
        "description": (
            "Read this service's agent documentation. Topics: 'overview' (what the system is, "
            "architecture, trust boundary, where files live), 'pipe-language' (the Sculta-Pipe "
            "language distilled from the engine's own spec: primitives, operators, selectors, "
            "conventions), 'quickstart' (your first part in five minutes), 'examples' (worked, "
            "verified example scripts: holed mounting plate, L-bracket, bored standoff), "
            "'tools' (the full tool catalog with contracts and failure modes), 'print-pipeline' "
            "(materials, profiles, the brim rule, estimate correction, what slicing does not do). "
            "The same texts are published as MCP resources at sculta://docs/<topic>. "
            "Read 'quickstart' + 'pipe-language' before writing your first script."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "enum": sorted(DOC_TOPICS),
                          "description": "Document topic. Default 'overview'."},
            },
        },
    },
]

TOOL_FUNCS = {
    "model_part": tool_model_part,
    "render_snapshot": tool_render_snapshot,
    "export_mesh": tool_export_mesh,
    "section_svg": tool_section_svg,
    "slice_for_print": tool_slice_for_print,
    "list_parts": tool_list_parts,
    "get_docs": tool_get_docs,
}


def resource_list():
    out = []
    for topic, fname in DOC_TOPICS.items():
        out.append({
            "uri": f"sculta://docs/{topic}",
            "name": f"Sculta swarm docs: {topic}",
            "description": f"Agent documentation topic '{topic}' ({fname}).",
            "mimeType": "text/markdown",
        })
    out.append({
        "uri": "sculta://spec",
        "name": "Sculta-Pipe language spec (from the engine binary)",
        "description": "The engine's own `sculta spec` output, captured live from the installed binary.",
        "mimeType": "text/plain",
    })
    return out


_spec_cache = None


def resource_read(uri: str):
    global _spec_cache
    if uri == "sculta://spec":
        if _spec_cache is None:
            rc, out, err = run([str(SCULTA_BIN), "spec"], timeout=60)
            _spec_cache = out if rc == 0 else f"(spec unavailable: {err.strip()[:300]})"
        return _spec_cache, "text/plain"
    prefix = "sculta://docs/"
    if uri.startswith(prefix):
        topic = uri[len(prefix):]
        if topic in DOC_TOPICS:
            path = DOCS_DIR / DOC_TOPICS[topic]
            if path.exists():
                return path.read_text(), "text/markdown"
    raise KeyError(uri)


# --------------------------------------------------------------------------
# MCP JSON-RPC over Streamable HTTP
# --------------------------------------------------------------------------
def handle_rpc(msg: dict):
    """Return (status, payload_dict_or_None). None payload = 202 no-body."""
    method = msg.get("method", "")
    mid = msg.get("id")
    is_notification = mid is None
    params = msg.get("params") or {}

    def result(payload):
        return 200, {"jsonrpc": "2.0", "id": mid, "result": payload}

    def error(code, message):
        return 200, {"jsonrpc": "2.0", "id": mid,
                     "error": {"code": code, "message": message}}

    if is_notification:
        return 202, None
    if method == "initialize":
        client_version = params.get("protocolVersion", "2025-03-26")
        return result({
            "protocolVersion": client_version,
            "capabilities": {"tools": {"listChanged": False},
                             "resources": {"listChanged": False}},
            "serverInfo": {"name": "sculta-swarm", "version": "1.1.0"},
        })
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name", "")
        func = TOOL_FUNCS.get(name)
        if func is None:
            return error(-32602, f"Unknown tool: {name}")
        try:
            content, is_error = func(params.get("arguments") or {})
        except subprocess.TimeoutExpired:
            content, is_error = [text_block("ERROR: engine subprocess timed out.")], True
        except Exception as exc:  # keep the server alive; report honestly
            content, is_error = [text_block(f"ERROR: internal failure in {name}: {exc!r}")], True
        return result({"content": content, "isError": is_error})
    if method == "resources/list":
        return result({"resources": resource_list()})
    if method == "resources/read":
        uri = params.get("uri", "")
        try:
            text, mime = resource_read(uri)
        except KeyError:
            return error(-32002, f"Resource not found: {uri}")
        return result({"contents": [{"uri": uri, "mimeType": mime, "text": text}]})
    if method in ("prompts/list",):
        return result({"prompts": []})
    return error(-32601, f"Method not found: {method}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, status, payload, session_id=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if session_id:
            self.send_header("Mcp-Session-Id", session_id)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "service": "sculta-swarm",
                                  "engine": str(SCULTA_BIN),
                                  "engine_present": SCULTA_BIN.exists(),
                                  "orca_available": _orca_available()})
            return
        # Streamable HTTP: GET opens an SSE stream; we run JSON-response mode.
        self._send_json(405, {"error": "GET not supported; POST JSON-RPC to /mcp"})

    def do_POST(self):
        if self.path not in ("/mcp", "/"):
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            msg = json.loads(raw.decode())
        except Exception:
            self._send_json(400, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32700, "message": "Parse error"}})
            return
        if isinstance(msg, list):  # JSON-RPC batch: answer each, skip notifications
            replies = []
            for item in msg:
                status, payload = handle_rpc(item)
                if payload is not None:
                    replies.append(payload)
            self._send_json(200, replies)
            return
        status, payload = handle_rpc(msg)
        sid = uuid.uuid4().hex if msg.get("method") == "initialize" else None
        if payload is None:
            self._send_json(202, None)
        else:
            self._send_json(status, payload, session_id=sid)

    def do_DELETE(self):
        self._send_json(200, {})


def main():
    if not SCULTA_BIN.exists():
        sys.stderr.write(f"FATAL: sculta engine binary not found at {SCULTA_BIN}\n")
        sys.exit(1)
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    sys.stderr.write(f"sculta-swarm MCP listening on http://{BIND}:{PORT}/mcp\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
