# swarm/ — Sculta MCP service for David's agent swarm

This directory is **our wrapper code**, added on top of the upstream
Sculta engine (GPL-3.0) in this fork. The engine is never linked or
modified: it is installed from the public npm package (`sculta-3d`) and
invoked strictly as a subprocess through its CLI, which keeps the GPL
boundary at arm's length.

## What it provides

An MCP (Streamable HTTP) server on swarm-core's tailnet address,
`http://100.98.186.125:8765/mcp`, with six tools:

| Tool | Purpose |
|---|---|
| `model_part` | Evaluate a Sculta-Pipe script (mm), store the named part, return inspect data (bbox, volume, watertight verdict) |
| `render_snapshot` | PNG renders of a stored part from named views, returned as MCP image content |
| `export_mesh` | Export a stored part to STL/GLB/OBJ/3MF/STEP on the server |
| `slice_for_print` | Slice an exported STL with OrcaSlicer (Ender-3 S1 Pro, David's profiles); G-code path + grams + corrected time estimate |
| `list_parts` | List stored parts |
| `get_docs` | The agent documents in `docs/` (also published as MCP resources `sculta://docs/<topic>` and `sculta://spec`) |

## Layout

- `server.py` — the whole server. Python 3 standard library only.
- `docs/` — agent documents, written for first-use success by another agent.
- `examples/` — the verified example scripts the docs quote.
- `sculta-mcp.service` — systemd unit.

## Deploy (on swarm-core)

```sh
# engine (public npm package; zero-dependency WASM build, Node >= 18)
mkdir -p ~/sculta-service/engine && cd ~/sculta-service/engine
npm init -y && npm install sculta-3d

# wrapper (this directory, from the fork)
cp -r swarm/ ~/sculta-service/app/

# slicer bundle (copied from Luna's sandbox: OrcaSlicer 2.5.0 x86-64 +
# bundled host libs + David's profiles; runs under qemu-user on aarch64)
#   ~/sculta-service/orca/{squashfs-root,host-libs,profiles,sysroot}

sudo cp swarm/sculta-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now sculta-mcp
```

## Rules

- Bind the tailnet interface only. No public exposure, ever.
- Tool descriptions are a designed surface: keep units, constraints, and
  failure modes in them when the tools change.
- Docs quote only engine behavior that has been executed and verified.
