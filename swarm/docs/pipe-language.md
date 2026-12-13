# Sculta-Pipe — Language Notes for Agents

Distilled from the installed engine's own `sculta spec` output (v0.4.6;
the live text is always available as the MCP resource `sculta://spec`).
When this summary and the spec disagree, the spec wins.

## Mental model

- A script is a sequence of assignments. Each assignment creates or
  transforms a **watertight solid**. There is no scene graph to manage.
- **Z-up.** The build plate is the XY plane; Z is height.
- **All units are millimetres in this service.** Scripts begin with
  `units("mm")` (the wrapper adds it if you forget). The engine's own
  default is metres — a script written for metres will be 1000x off here.
- **Primitives are centred on the origin.** `box(40, 20, 4)` spans
  x -20..20, y -10..10, z -2..2. `cyl(r, h)` stands on the Z axis, centred
  vertically. Plan positions from the centre, or use `move`, `align`,
  `on(base)`, `align_z0(z)` to place things.
- **The last part created is the deliverable.** Without `--scene`, export
  and render act on the last-modified part only. End your script with the
  assignment of the part you want delivered, named exactly as the
  `model_part` `name` argument.
- Statements are separated by newlines (or `|` chains for transforms).
  Scalars persist across statements. `_tmp` names are local scratch.
  `del("name")` removes a part. `def f(a=1) = expr` defines a function.
  List comprehensions exist: `[e for i in range(n)]`.
- Math: `+ - * / sqrt sin cos tan asin acos atan atan2 abs pi`.

## Primitives

| Call | Meaning |
|---|---|
| `box(sx, sy, sz)` | Box, centred |
| `cyl(r, h, segs=32, axis=z)` | Cylinder; `segs` controls facet count |
| `cone(r0, r1, h)` | Cone/frustum |
| `sphere(r)` | Sphere |
| `torus(R, r)` | Torus (R = ring radius, r = tube radius) |
| `pipe(ro, ri, h)` | Hollow tube (outer r, inner r) |
| `revolve([(r,z),...], segs=32)` | Lathe a profile |
| `extrude2d([(x,y),...], z0, z1, holes=)` | Extrude a 2D polygon |
| `loft([(z,[(x,y),...]),...], t=0)` | Loft between cross-sections |
| `sheet([[...]], t=0.02, closed=false)` | Thicken a surface patch |
| `gear(z, m=, h=, bore=)` | Spur gear (z teeth, module m) |
| `arc_tube(center=, rx=, rz=, start=-90, end=90, r=)` | Bent tube |
| `tube([(x,y,z),...], r=)` | Tube along a path |
| `thread(r0, r1, pitch, turns)` | Helical thread solid |
| `text3d("T", height=, depth=)` | 3D text |

Most primitives accept `at=(x,y,z)` or a list, `z0=`, and `rot=(rx,ry,rz)`.

## Operators (pipe style: `part | op(...)`)

| Op | Meaning |
|---|---|
| `add(b, at=)` | Union with solid b |
| `cut(b, at=)` | Subtract solid b |
| `intersect(b)` | Keep only the overlap |
| `mirror(x\|y\|z)` | Mirror across an axis plane |
| `array(n, step)` | Linear copies |
| `radial(n, r=, axis=z)` | Circular pattern |
| `shell(t, open_top=true)` | Hollow out to wall thickness t |
| `subsurf(levels=1, crease=false)` | Catmull-Clark subdivision |
| `bevel(edges, w, segs=1)` | Bevel selected edges: `vertical\|top_rim\|bottom_rim\|outer_rim\|sharp\|all` |
| `extrude(faces, d)` | Push selected faces: `top\|bottom\|sides\|all` |
| `inset(faces, amt, depth=0)` | Inset selected faces |
| `move(x,y,z)` / `rot(rx,ry,rz)` / `scale(sx,sy,sz)` | Transforms (degrees for rot) |
| `align(x\|y\|z, min\|center\|max, val)` | Align a bbox extreme/centre to a value |
| `on(base)` | Sit this part on top of base |
| `mat(name, color=(r,g,b), metallic=, roughness=, ...)` | Material (affects renders) |
| `color(r,g,b)` / `smooth(angle=35)` / `flat()` | Appearance / shading |
| `clearance(a, b)` | Measure clearance between two parts |
| `section(part, z)` / `features(part)` | Inspection helpers |

## Conventions that keep prints working

- **Cutters must overhang.** A hole cutter should extend past both faces
  (a 4 mm plate gets an 8 mm cutter) so the boolean is clean.
- **Facets are real.** `cyl` defaults to 32 segments; a printed Ø3.2 mm
  hole is a 32-gon whose *inscribed* diameter is slightly under nominal.
  For a clearance hole for an M3 screw, model r=1.7-1.8, not 1.6, if the
  fit must be loose; r=1.6 is a snug/press fit. State which you chose.
- **Genus = through-holes.** The inspect result's genus counts independent
  through-holes in simple parts: a plate with 4 holes reports genus 4.
  Use it as a cheap correctness check.
- **Strict mode is on.** The wrapper always evaluates with `--strict`:
  non-manifold output fails the call instead of silently storing junk.
  If a boolean fails, simplify: fewer coincident faces, overhang cutters,
  avoid exactly-tangent surfaces (offset by 0.1 mm).
