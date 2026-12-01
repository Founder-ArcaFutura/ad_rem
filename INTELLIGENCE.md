# Intelligence providers and live ingestion

From the repository root, install the optional integrations and build the Studio when the bundle needs rebuilding.

```powershell
python -m pip install -r requirements-intelligence.txt
npm.cmd --prefix studio ci
npm.cmd --prefix studio run build
python -m ad_rem_workflows.studio_server
```

Open [Ad Rem Studio](http://127.0.0.1:8766/). The **Providers** panel reads provider manifests and builds fields from their schemas. Activation saves nonsecret settings in the workflow database. The credential input writes to the operating system credential store. Connection tests send a synthetic probe. The default local classifier trains a multinomial model on bundled examples and returns a proposed ontology kind with a score and alternatives. A low score is flagged for review. An explicit kind overrides the model.

The default embedding adapter uses a cached Sentence Transformers model on the CPU. Cache `BAAI/bge-small-en-v1.5` beforehand or configure another compatible cached model. Semantic recall ranks authorized records using exact cosine similarity and reports ranked coverage. Ollama adapters use the documented chat and embedding endpoints for replaceable local or remote model serving. Selecting a remote provider authorizes sending source text required for that provider's operation. Only HTTPS or explicitly loopback HTTP is accepted, and credentials are never added to workflow definitions.

The registry describes classifiers, embedding providers, retrieval factories, and storage repository factories. SQLite is the only bundled storage implementation. Adding a provider or connector uses a registry descriptor and its factory or parser. Workflows and the engine keep using the same ports. The Assistant panel offers a lightweight intent model, explicit workflow selection and an ambiguity result that asks the operator to choose.

## Import and review

Use **Import** to stage UTF-8 text, Markdown, JSON, CSV or a Stateboard copy. Structured JSON accepts an object or list of objects with `text`, optional `source_id`, `source_ref`, and `occurred_at`. CSV uses the same column names. A Stateboard export can be a CSV or an XLSX copy with a `Stateboard` or `Activity Log` worksheet. Its rows become reviewable evidence with sheet-and-row source references. The connector only reads bytes from the supplied copy and does not contact Google Sheets.

Select a staged item to open the editable formation workflow. Choose an ontology hint or use auto classification, then dry-run the draft. Inspect the packet before selecting **Approve reviewed memory packet**. Studio then opens the persistence template with that approval. Review and save the workflow definition and choose **Run saved** to commit. The memory explorer can filter kinds and temporal cutoffs and open an associated evidence record or relationship endpoint.

The same connectors can be run locally with `python -m ad_rem_intelligence import json path-to-copy.json`. When a source timestamp is absent, import uses the file modification time. The connector acceptance test covers a generated Stateboard-format workbook. A live workbook and private exports are outside the verified fixture.

## MCP access

Provide `AD_REM_MCP_TOKEN` as a cryptographically random secret of at least 32 ASCII characters through the host environment or secret manager. Keep it out of shell history, project files, and model prompts.

```powershell
python -m ad_rem_intelligence.mcp_server
```

The official MCP SDK serves stateless Streamable HTTP at `http://127.0.0.1:8767/mcp`. Configure the external client to send the bearer token. The default surface discovers approved workflows and retrieves source-cited context. Use `--allow-proposals` to accept reviewable graph drafts and `--allow-ingest` to stage submissions in the assistant inbox. Those operations cannot publish a workflow or approve a memory packet. The Assistant panel can open pending graph proposals for review. The server binds its workflow database and token audience to a single configured workspace. This milestone provides local bearer authentication without a hosted OAuth flow.

The trusted local `ad_rem_intelligence.mcp_relay` offers a read-only stdio path for assistant hosts that cannot use the loopback socket. It forwards discovery and recall through the same authenticated ASGI application. Configure the relay process with the workspace and database paths plus the MCP token.

## Retention and physical deletion

Run Studio with `--retention-days N` to apply a retention period to newly staged evidence, or supply the same option to the ingestion CLI. Expiration is captured at staging, applies to derived revisions, and is enforced even on historical reads. These local source policies are operator configuration.

```powershell
python -m ad_rem_intelligence purge-expired --compact
```

Purging deletes expired inbox text, approved packets, and record revisions from the SQLite store with secure deletion enabled. Compaction checkpoints the WAL and rebuilds the database. Minimal disposition and revision metadata remains to preserve deduplication, source checkpoint integrity, and historical non-resurrection. An expired unprocessed queue item can advance the checkpoint only across a contiguous sequence of recorded expiration dispositions. Exported files, copied databases, OS caches and backups require separate handling.

## Reproduce the public-note acceptance

In Studio, use the JSON connector with a UTF-8 file containing this note. It paraphrases the SQLite FTS5 documentation on prefix indexes.

```json
{
  "source_id": "sqlite-fts5-prefix-public",
  "text": "The SQLite documentation describes how the FTS5 module provides a full-text search interface and supports prefix indexes.",
  "source_ref": "https://www.sqlite.org/fts5.html#the_prefix_option"
}
```

Run the editable formation workflow with kind set to `auto`, review the resulting claim, and persist through the approved workflow. Restart with the same memory database. Ask the authenticated MCP `get_context` tool for `memory_semantic` with the question “Which search extension supports indexing prefixes?” Evidence and its derived claim can both appear in the ranked packet, with separate IDs and the same source reference.
