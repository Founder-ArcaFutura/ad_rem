# Ad Rem Studio

From the repository root, using Python 3.11+ and Node.js 22:

```powershell
npm.cmd --prefix studio ci
npm.cmd --prefix studio run build
python -m ad_rem_workflows.studio_server
```

Open [Ad Rem Studio](http://127.0.0.1:8766/). Choose a template or start a new workflow. Drag modules from the palette onto the canvas, or click to add one. Connect compatible handles, or choose a connection in the inspector using a keyboard or touch. Select one or more node outputs for the workflow to return. Dry runs use the current draft with synthetic evidence. **Review and save** presents the graph and permissions for approval. **Run saved** executes the approved version and records its result.

Project Briefing and Research Context are JSON graphs under `templates/`. The server discovers these files generically. The studio derives node labels, icon keys, ports, settings and composite contents from manifests. Palette categories group modules by their ID prefix.

## Install an independently implemented module

```powershell
python -m ad_rem_workflows.studio_server --plugin ad_rem_workflows.script_plugin
```

The palette gains **Normalize front with script** using the same frontend build. Any trusted installed Python package can export `install(registry)`. See `ad_rem_workflows/sdk.py` for the JSON stdin/stdout adapter. Only operator-installed trusted scripts are supported. The subprocess adapter uses a fixed executable and arguments, with a timeout. A trusted script runs with the local process user's access. A future sandbox must enforce the manifest's read-only declaration for untrusted code.

## API and source boundaries

The studio and local clients use the same JSON API. Write operations require the exact loopback Origin. The service stores approved versions and run results in `ad-rem-studio.sqlite` by default.

| Operation | Endpoint |
|---|---|
| Discover module manifests and composites | GET `/api/catalog` |
| Discover templates | GET `/api/templates` |
| List and load approved workflows | GET `/api/workflows`, GET `/api/workflows/{name}/{version}` |
| Validate a graph | POST `/api/validate` |
| Dry run an unsaved graph | POST `/api/preview` |
| Prepare and review a proposed version | POST `/api/proposals` |
| Approve the exact proposal | POST `/api/approve` |
| Execute and inspect a saved run | POST `/api/runs`, GET `/api/runs/{id}` |

The local service uses fixture evidence. `SourceAdapter`, `MemoryReader`, and `Classifier` in the SDK describe adapter entry points for future implementations. A production MCP adapter would authenticate the caller and bind per-source grants before calling the service. The current localhost service trusts the local operator, uses a fixed fixture grant, and has no remote authentication. Its classifier module applies a configured label. Reconciliation remains in its existing tested transaction path.
