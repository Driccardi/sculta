# Print Pipeline — From Model to Staged G-code

## The printer

Creality **Ender-3 S1 Pro**: 220x220 mm textured bed, 270 mm Z, 0.4 mm
nozzle, at David's house in Newington CT. Keep modeled parts inside
200x200x250 mm to leave margin; the slicer will not stop you designing a
part the printer cannot hold.

## Profiles (David's own, recovered — do not improvise new ones)

`slice_for_print` uses profiles recovered from the CONFIG_BLOCK of David's
own known-good G-code and converted to Orca JSON:

- Machine: `david-machine.json` (his start sequence: anti-ooze 150 °C,
  bed set, partial warmup, G28, prime lines)
- Process: `david-process.json` — 0.2 mm layers, 2 wall loops, 100%
  sparse infill (his functional-part habit), retraction 1 mm @ 40 mm/s,
  z-hop 0.2, **no brim** baseline
- Process variant: `david-process-brim.json` — same, with a brim
- Filaments: `david-filament.json` (CR-PETG: 230 °C / bed 80 °C),
  `david-filament-pla.json`

## Materials

On hand at the house: **ASA** (including a carbon-fiber ASA spool),
**PETG**, **PLA**. Not on hand: any TPU/flexible, any foaming filament,
any nylon.

Only **PETG and PLA have recovered profiles**, so `slice_for_print`
accepts only those two. ASA parts can be modeled and exported, but there
is no honest slice for them yet — say so rather than slicing ASA on a
PETG profile.

Material choice guidance for functional parts:

- **PETG** — default for brackets, mounts, anything that flexes or lives
  near heat/water.
- **PLA** — stiff, easy, indoor/cosmetic; softens in a hot car.
- **ASA** — the outdoor/UV choice (e.g. parts for the cabin), once a
  profile exists.

## The brim rule (David, 2026-11-12)

**Measured bed-contact area under 500 mm² → add a brim.** Over that, no
brim: at print temperature it fuses to the part and tears up the bottom
edge coming off. `slice_for_print` in `auto` mode estimates contact as
footprint × fill factor (a heuristic, reported as such) and applies the
brim profile variant when the estimate is under threshold. Small parts
like the Ø10 standoff in `examples` (~78 mm²) get a brim; the 40x20
mounting plate (~770 mm² effective) does not.

Related, from David's bench notes: same-material PETG rafts fuse to the
part — do not reach for a raft to solve adhesion; a brim is the tool for
small footprints.

## Time estimates — the correction is mandatory

OrcaSlicer's estimate under-reads this printer's firmware-limited real
time. David's estimate-vs-actual log (completed prints, Nov 2026):
ratios **1.00, 1.05, 1.14, 1.15, 1.16, 1.31** — median ≈ **1.15**.
`slice_for_print` returns both numbers. **Quote the corrected one.**
Telling David the raw slicer number as the print time is a known failure
mode in this house.

## Where slicing runs

The MCP service slices **on swarm-core**: the x86-64 OrcaSlicer 2.5.0
binary runs under qemu-user emulation with the same bundled host libraries
and profiles as Luna's proven sandbox launcher. Emulation is slower than
native — small parts slice in well under a minute of CPU; large plates
can take several minutes. If the slicer is ever unavailable on swarm-core,
the tool stages the STL and states the gap instead of fabricating stats;
the fallback is slicing on Luna's sandbox with the local launcher.

Implementation notes (verified Dec 13, 2026): the Ubuntu noble distro
qemu-user **8.2 segfaults inside OrcaSlicer** (guest reads
`/proc/self/maps` during TBB init; qemu 8.2's synthesized maps crash it).
The service therefore uses a vendored **Debian qemu 10.0.13**
(`~/sculta-service/orca/qemu10/usr/bin/qemu-x86_64`, from the Debian
trixie `qemu-user` package), which slices correctly. The x86-64 sysroot
(`~/sculta-service/orca/sysroot`) contains Ubuntu noble glibc 2.39 plus
libstdc++/libgcc/libdw/libelf from noble amd64 packages and the full
system-library closure the sandbox's native run resolves (GTK/pango/X11
stack) — Orca links those even for headless CLI slicing.

## Drawings and blueprints — generated from sections, never hand-drawn

Any drawing of a part — a blueprint profile, a comparison figure, a
dimensioned view — is generated from **mesh sections** with the
`section_svg` tool, which cuts the exported STL at the requested
positions (bottom / midline / top by default) and emits true-scale SVG
outlines. Nobody hand-draws arcs, fillets, or profiles into a drawing
by hand, and nobody derives a drawing from the modeling script's
intent: the section comes from the mesh, so the drawing cannot diverge
from the model.

Why this is a hard rule: on 2026-12-13 the bent bracket's blueprint
shipped with its side-profile bend drawn by two hand-placed SVG arc
commands whose sweep flags were inverted. The drawing showed a concave
scoop on the outer corner and a bulging inner fillet (the drawn arcs
passed at radii ≈0.052 in / ≈0.089 in from the bend center); the STL
itself was correct all along (inner R0.125 in, outer R0.215 in,
concentric). David caught it from the drawing. The blueprint generator
(`swarm/examples/bent-bracket-blueprint.py`) now builds its side
profile from a mid-width mesh section and refuses to write output if
the sectioned bend deviates from spec by more than 0.005 in.

Working habit: when a drawing and a part disagree, section the part
and measure the outline — the mesh is the primary source, the drawing
is a derived view.

## What this pipeline does NOT do

- It does not upload G-code to the printer or start prints. That is a
  separate, human-approved workflow (OctoPrint, with a visual bed check
  before any start).
- It does not choose orientation for you. Orientation is a design
  decision: largest flat face down, loads within layers not across them,
  supports are a cost. Model the part in its print orientation.
- It does not repair meshes. Strict-mode engine output is watertight by
  construction; if inspect says otherwise, the model is wrong, not the
  pipeline.
