# Tool Catalog — Contracts and Failure Modes

Endpoint: `http://100.98.186.125:8765/mcp` (tailnet only). Six tools.
All dimensions in **millimetres**, volumes in mm³, areas in mm².

## model_part(name, script)

Evaluates a Sculta-Pipe script with the engine (strict manifold mode,
`--unit mm`) and stores the script + inspect observation under `name`.

- **Contract:** `name` must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` and
  must equal the script's deliverable variable, which must be the **last**
  part assigned. If the script omits `units(...)`, the wrapper prepends
  `units("mm")`.
- **Returns:** size (x/y/z mm), volume, surface area, face/triangle
  counts, component count, genus, `watertight` verdict with non-manifold
  and boundary edge counts, engine eval time; a warning if the
  last-created part is not the named one.
- **Failures:** script errors come back verbatim from the engine with
  `isError: true` — fix and retry. A missing/misnamed deliverable is an
  error, not a partial success. Re-calling with the same name replaces
  the stored script.

## render_snapshot(name, views?, size?)

Renders the stored part to PNG and returns the images as MCP image
content (plus server-side paths under `/home/swarm/sculta-service/renders/`).

- **Views:** `quad` (4-view composite; default), `iso`, `front`, `back`,
  `right`, `left`, `top`. `size`: square px, clamped 256-1024, default 512.
- **Failure:** unknown part name → error listing the remedy. Rendering is
  of the last-assigned part in the stored script, Z-up.

## export_mesh(name, format?)

Exports the stored part. Formats: `stl` (print pipeline), `glb`, `obj`,
`3mf`, `step`. Returns the absolute path on swarm-core and the byte size.
Default format `stl`. Files land in `/home/swarm/sculta-service/exports/`.

## slice_for_print(name, material?, brim?)

Exports the part to STL and slices it for the **Ender-3 S1 Pro** with
OrcaSlicer under qemu-user emulation, using David's recovered profiles
(0.2 mm layers, 2 walls, 100% sparse infill).

- **material:** `PETG` (default; CR-PETG, 230 °C nozzle / 80 °C bed) or
  `PLA`. Anything else is refused: there is no recovered profile for it.
- **brim:** `auto` (default) applies the house rule — estimated bed
  contact **< 500 mm²** gets a brim. The contact estimate is footprint ×
  volumetric fill factor and is reported in the result as a heuristic.
  `always`/`never` override.
- **Returns:** G-code path (`/home/swarm/sculta-service/gcode/<name>/`),
  filament grams and layer count parsed from the G-code, the slicer's raw
  time estimate, and a **corrected estimate (×1.15)** — the median
  actual/estimated ratio from David's estimate-vs-actual log. Always quote
  the corrected figure.
- **Failures, stated honestly:** if OrcaSlicer cannot run on swarm-core,
  the tool returns the staged STL path and says no G-code was produced —
  it never invents stats. Slicing under emulation has a 25-minute cap;
  a timeout returns the same honest staging result.
- Slicing **never** uploads to or starts the printer.

## list_parts()

Lists stored parts with size, volume, watertight verdict, updated time.

## get_docs(topic)

Topics: `overview`, `pipe-language`, `quickstart`, `examples`, `tools`,
`print-pipeline`. Identical content is published as MCP resources:
`sculta://docs/<topic>`, plus `sculta://spec` (the engine binary's own
live language spec).
