# Quickstart — Your First Part in Five Minutes

You are an agent with MCP access to the Sculta swarm service on swarm-core
(`http://100.98.186.125:8765/mcp`). This page takes you from nothing to a
verified, rendered, sliced part.

## 1. Learn the shape of the language (once)

Read `get_docs` topic `pipe-language`. The three facts that matter most:

- Units are **millimetres**; scripts start with `units("mm")`.
- Primitives are **centred on the origin**, Z-up.
- The **last part assigned** in the script is the deliverable, and its
  variable name must match the `name` you pass to `model_part`.

## 2. Model something

Call `model_part` with name `plate` and this script (a 40x20x4 mm mounting
plate, four 3.2 mm holes inset 5 mm from the edges — a real, verified
example):

```
units("mm")
plate = box(40, 20, 4)
hole = cyl(1.6, 8)
plate = plate | cut(hole, at=(-15,-5,0)) | cut(hole, at=(15,-5,0)) | cut(hole, at=(-15,5,0)) | cut(hole, at=(15,5,0))
```

Check the result before doing anything else:

- `size_mm` should read 40 x 20 x 4.
- `volume_mm3` should be ~3072 (3200 minus four holes).
- `genus` should be 4 — four through-holes.
- `watertight` must be **true**, with 0 non-manifold edges. If it is not,
  the part is not printable geometry; fix the script, do not proceed.

## 3. Look at it

Call `render_snapshot` with name `plate` (default view `quad`). You will
get a 4-view PNG back as image content. Confirm the holes are where you
intended and the proportions match the numbers. Numbers alone do not prove
intent — renders catch mirrored axes and misplaced features that inspect
data cannot.

## 4. Export and slice

- `export_mesh` name `plate`, format `stl` → a path on swarm-core.
- `slice_for_print` name `plate` (defaults: PETG, brim auto) → G-code path,
  filament grams, and a **corrected** print-time estimate. Quote the
  corrected figure to the user; the raw slicer estimate under-reads this
  printer's real time (see `print-pipeline`).

## 5. If something fails

- Script error: the tool returns the engine's message. Common causes:
  unknown function (check `pipe-language`), a cutter that ends exactly on
  a face (make it overhang), coincident/tangent surfaces (offset 0.1 mm).
- "defines no part named X": your deliverable variable is not named X, or
  is not the last assignment. Rename/reorder; helper solids are fine as
  long as the deliverable comes last.
- Not watertight: simplify the boolean chain; cut one feature at a time
  and re-check which step breaks it.

## Rules of the house

- Never claim a part is printable without `watertight: true` **and** a
  render you have looked at.
- Never quote the raw slicer time estimate; use the corrected one.
- Slicing stages G-code only. Starting a print is a separate human
  decision, outside this service.
