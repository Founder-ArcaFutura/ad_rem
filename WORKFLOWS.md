# Ad Rem workflow platform

Run the headless milestone with Python 3.11 or newer.

```powershell
python -m ad_rem_workflows catalog
python -m ad_rem_workflows demo
python -m ad_rem_workflows demo --db ad-rem-workflows.sqlite
python -m unittest -v
```

The demo seeds an isolated in-memory copy of the synthetic November 30 fixture. The optional SQLite file persists approved workflow versions and run results. The existing briefing editor and replay remain separate reference implementations.

## Contracts

A graph pins a module ID and integer version at each node. Each input binding has the shape `[node, port]`. Composite graphs use `["$input", port]` to bind their public inputs. Named graph outputs use the same binding format. The optional `editor` field can carry presentation settings. The runner consumes the execution bindings.

The catalog provides labels, icon keys, intended uses, preconditions, guarantees, limitations, examples, settings, port contracts, payload schemas, required permissions, effects, and retry guidance. Trusted Python functions implement atomic modules. A composite exposes an ordinary manifest and a nested graph. Its child steps appear in a run trace and in the catalog. Composites currently accept settings through required input ports.

A port pairs a semantic type with a coverage contract. A ranked evidence batch cannot satisfy an exhaustive input. Built-ins preserve source references and label the scope and selection reason in their output packets. The exhaustive commitment module covers accepted local commitments within one front. The research template uses keyword ranking over fixture evidence.

## Proposal and execution

An external assistant can consume the catalog to draft a graph. The local Python service validates a proposal and returns its digest, changed node IDs, and permissions for review. Approval binds the exact proposal to the expected base version and explicit grants. A future authenticated adapter must supply the operator identity and grants from trusted session state. The demo approves only its bundled fixture graphs. It has no external assistant or model dependency.

The synchronous runner schedules a validated DAG with Python's existing topological sorter. Branch outputs can be absent. An empty list can still be a successful output. A required branch input that was skipped causes its consumer to skip, and a failed dependency blocks its consumer. The run record includes terminal status, output, and compact per-node traces. Execution currently supports trusted, read-only modules in process. Distributed scheduling, crash recovery, sandboxed scripts, real connector permissions, and reconciliation writes remain future milestones.

## Component evaluation

- React Flow supports custom nodes, typed-port rendering through named handles, and keyboard operation. It is the leading canvas candidate. Ad Rem can generate node cards from manifest metadata and share its graph model with a linear editor. [Custom handles](https://reactflow.dev/learn/customization/handles) · [Accessibility](https://reactflow.dev/learn/advanced-use/accessibility)
- LangGraph supports subgraphs and durable execution. Evaluate it as an execution backend when pause and resume are needed. Ad Rem's graph format, context coverage checks, and approval rules can remain at the platform boundary. [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) · [Durable execution](https://docs.langchain.com/oss/python/langgraph/durable-execution)

The next integration should expose the same catalog, proposal, and run operations to a generic studio and a separately authenticated assistant client. Reconciliation can then use the existing atomic transaction behind an approved write module.
