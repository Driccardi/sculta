#!/usr/bin/env python3
"""Sculta Swarm MCP Server.

Wraps the Sculta headless 3D modeling engine (GPL-3.0, invoked strictly as
a subprocess through its CLI) in a network MCP service for David's agent
swarm, and adds the two capabilities the engine does not have on its own:
multi-angle visual snapshot rendering as MCP image content, and a
print-slicing tool that runs OrcaSlicer (x86-64, under qemu-user emulation
on this aarch64 host) with David's recovered Ender-3 S1 Pro profiles.

Transport: MCP Streamable HTTP (JSON response mode), bound to the swarm-core
tailnet address only. No authentication: the Tailscale tailnet is the trust
boundary. Never expose this port publicly.

State on disk (under SCULTA_HOME, default ~/sculta-service):
  parts/<name>.sculta   stored Sculta-Pipe scripts (the source of truth)
  parts/<name>.json     last inspect observation for the part
  exports/<name>.<fmt>  exported meshes (stl/glb/obj/3mf/step)
  renders/<name>_<view>.png
  gcode/<name>/         OrcaSlicer output

Python 3 standard library only. No pip dependencies.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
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
for d in (PARTS_DIR, EXPORTS_DIR, RENDERS_DIR, GCODE_DIR):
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
            "serverInfo": {"name": "sculta-swarm", "version": "1.0.0"},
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
