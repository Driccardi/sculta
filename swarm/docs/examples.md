# Worked Examples (verified against the live engine, v0.4.6)

Every script below was executed on the swarm-core engine before being
documented. The inspect numbers quoted are the engine's actual output, so
you can check your own run against them.

## 1. Holed mounting plate — `plate`

40x20x4 mm plate, four Ø3.2 mm holes inset 5 mm from the edges (hole
centres at x ±15, y ±5). Cutters are 8 mm long so they overhang the 4 mm
plate on both sides.

```
units("mm")
plate = box(40, 20, 4)
hole = cyl(1.6, 8)
plate = plate | cut(hole, at=(-15,-5,0)) | cut(hole, at=(15,-5,0)) | cut(hole, at=(-15,5,0)) | cut(hole, at=(15,5,0))
```

Verified inspect: size 40 x 20 x 4 mm; volume **3072.15 mm³** (analytic:
3200 − 4·π·1.6²·4 ≈ 3071.3, the difference is facet approximation);
genus **4**; watertight **true**; 548 faces. STL export: 27,484 bytes.
Bed contact ≈ 800 mm² x fill factor — over the 500 mm² brim threshold, so
`slice_for_print` runs it with no brim.

## 2. L-bracket with two base holes — `bracket`

60x30 mm base, 4 mm thick; a 4 mm wall standing at the back edge, total
height 26 mm; two Ø3.2 mm holes in the base. Note how the wall is built as
a centred box and then moved: its centre sits at y=-13 (back edge) and
z=11, so it spans z -2..24 and merges with the base (z -2..2).

```
units("mm")
base = box(60, 30, 4)
wall = box(60, 4, 26) | move(0, -13, 11)
bracket = base | add(wall)
hole = cyl(1.6, 8)
bracket = bracket | cut(hole, at=(-20,0,0)) | cut(hole, at=(20,0,0))
```

Verified inspect: size 60 x 30 x 26 mm; volume **12416.07 mm³**; genus
**2**; watertight **true**; 294 faces.

## 3. Bored standoff — `standoff`

Ø10 mm post, 12 mm tall, with a Ø3.2 mm through-bore. A one-line boolean:
the bore cutter (14 mm) overhangs the post (12 mm) by 1 mm each end.

```
units("mm")
post = cyl(5, 12)
bore = cyl(1.6, 14)
standoff = post | cut(bore)
```

Verified inspect: size 10 x 10 x 12 mm; volume **840.54 mm³**; genus
**1**; watertight **true**. Bed contact is the Ø10 base disc ≈ 78 mm² —
well under 500 mm², so `slice_for_print` in `auto` mode applies a brim to
this part. This is the brim rule working as intended.

## Patterns to reuse

- **Hole patterns:** define the cutter once, chain `cut(...)` calls with
  different `at=` positions. For grids, build the chain in a loop with a
  comprehension or unrolled lines — unrolled is easier to debug.
- **Standing features:** model centred, then `move` into place; overlap
  the base solid generously (coplanar faces are where booleans go to die —
  sink the feature 1-2 mm into its neighbour instead of landing exactly
  on the surface).
- **Hollow parts:** `part | shell(1.2)` gives a 1.2 mm wall; check the
  volume drop in inspect to confirm the shell actually happened.
- **Fillets:** `bevel(top_rim, 1)` / `bevel(all, 0.8)` — small bevels
  (0.5-1 mm) also improve printability of top edges.
