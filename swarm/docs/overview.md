# Sculta Swarm Service — Overview

## What this is

A network 3D-modeling service for David's agent swarm. It wraps the
**Sculta** engine (open source, GPL-3.0, a pure-Rust headless polyhedral
modeling engine: declarative Sculta-Pipe scripts in, watertight solids out)
in an MCP server that adds the capabilities the engine alone does not give
the swarm:

- **Persistent named parts** stored server-side (`model_part`, `list_parts`)
- **Visual snapshots** — real PNG renders returned as MCP image content, so
  an agent can *see* the part it designed (`render_snapshot`)
- **Mesh export** to STL/GLB/OBJ/3MF/STEP (`export_mesh`)
- **Print slicing** for David's Ender-3 S1 Pro with his own recovered
  profiles (`slice_for_print`)
- **These documents**, served over MCP (`get_docs` tool and
  `sculta://docs/<topic>` resources, plus the engine's own language spec at
  `sculta://spec`)

## Where it runs

- Host: **swarm-core** (OCI, aarch64, tailnet `100.98.186.125`)
- Endpoint: `http://100.98.186.125:8765/mcp` (MCP Streamable HTTP, JSON
  response mode), health check at `http://100.98.186.125:8765/health`
- Service: systemd unit `sculta-mcp.service`, user `swarm`
- State: `/home/swarm/sculta-service/` — `parts/` (scripts + inspect data),
  `exports/`, `renders/`, `gcode/`, `engine/` (the npm `sculta-3d`
  install), `app/` (this wrapper), `orca/` (slicer bundle + profiles)

## Trust boundary

The server binds **only** to the tailnet address and has no authentication:
membership in David's Tailscale tailnet is the access control. Never expose
the port through a tunnel, proxy, or public interface.

## Licensing shape

The Sculta engine is GPL-3.0. The wrapper never links it: the engine is
installed from the public npm package and invoked strictly as a subprocess
through its CLI. The wrapper and these docs are David's own code, kept in
the fork under `swarm/`, clearly separate from the upstream tree.

## How to work with it (the loop)

1. `get_docs` topics `quickstart` + `pipe-language` (first time only).
2. `model_part` — write a Sculta-Pipe script; check the returned inspect
   numbers (size, volume, **watertight: YES**) against your intent.
3. `render_snapshot` — look at the part. Watertight does not mean the shape
   is the shape you meant.
4. `export_mesh` (STL for printing) and/or `slice_for_print` for the
   Ender-3 S1 Pro. Slicing stages G-code; it never starts a print.

## Honest limits

- Sculta is young alpha software (v0.4.6, first released December 2026).
  Its strict mode rejects non-manifold results, which is the failure mode
  you want — but verify every part with the inspect data and a render.
- The engine models hard-surface CSG parts. It is not a sculpting tool:
  organic shapes (shoe lasts, figurines, armor scales) are out of scope.
- Slicing runs the x86-64 OrcaSlicer under qemu-user emulation on this
  aarch64 host. It is slower than native; very large plates can take
  minutes. The tool reports real numbers parsed from the produced G-code,
  or says plainly when it could not slice.
