# Ad Rem memory infrastructure

## Run the restart demonstration

Run from the repository root with Python 3.11 or newer. Choose a new SQLite path and a scratch directory for the review file.

```powershell
@'
{"source":"manual","source_id":"observatory-note","position":1,"source_ref":"local:field-notes/observatory","occurred_at":"2026-11-30T12:00:00Z","text":"Send the observatory proposal on Thursday."}
'@ | Set-Content -Encoding utf8 ./unseen.json

python -m ad_rem_memory --db ./acceptance.sqlite stage ./unseen.json
python -m ad_rem_memory --db ./acceptance.sqlite form observatory-note --kind commitment --owner "Research lead" |
    Set-Content -Encoding utf8 ./reviewed.json
Get-Content ./reviewed.json
$review = python -m ad_rem_memory --db ./acceptance.sqlite approve ./reviewed.json --reviewed | ConvertFrom-Json
python -m ad_rem_memory --db ./acceptance.sqlite persist $review.approval

python -m ad_rem_memory --db ./acceptance.sqlite recall briefing
python -m ad_rem_memory --db ./acceptance.sqlite recall research --query observatory
```

Each command opens a fresh process. After persistence, the briefing returns exhaustive open commitments within the authorized workspace and the research workflow returns ranked matches. Compare the common record IDs, evidence IDs and source references. A retry with the same approval returns the existing receipt. Treat the approval token and any exported review packet as workspace data.

The same modules and templates are available in Studio. Start it with `python -m ad_rem_workflows.studio_server --memory-db ./acceptance.sqlite`. The default local workspace is `local`. Use **Memory Formation** to form and inspect a candidate packet, then have the local operator review and approve it via the CLI. In **Memory Persist**, set the returned approval ID in the inspector, approve the workflow definition, and run the saved graph. The two approvals govern different things. Dry runs never commit. **Memory Briefing** and **Memory Research** can be previewed against the same store. Their modules appear through the standard catalog without frontend modifications.

## Ontology, storage and ownership

- Evidence preserves source identity, queue position, source reference and occurrence time. Reviewed interpretation can produce an entity, claim, event, commitment, relationship, decision, preference or goal. Evidence can also be accounted for with an empty reviewed disposition.
- Records share a versioned envelope with stable IDs, workspace, evidence links, typed kind, attributes, and validity. A relationship requires a predicate and two accessible stable record IDs. A commitment requires an owner and lifecycle status. Corrections preserve the record ID, require the expected revision, and create a new revision with the new evidence.
- Knowledge time selects the most recently recorded revision at the requested cutoff. Validity then selects whether that revision applies at the requested time. An operator can review historical snapshots subject to present-day source grants and expiration. The first implementation expects relationship endpoints to have already been accepted.
- The inbox, reviewed packet, version history, receipt and checkpoint are separate persistence concerns inside a single SQLite memory store. Logical domains share the version envelope. A SQLite application identifier and ordered migrations keep this schema independent of the existing Stateboard replay and workflow-service databases.
- The repository checks source authorization and the digest of the independently reviewed packet before committing. Evidence, interpretations, receipt and checkpoint share one transaction. Delivery from the inbox and recall enforce expiration against the service clock. Stored run history retains memory run statuses and topology; payloads are returned only during authorized execution. Physical purge, encrypted storage and authenticated multi-user access are future work. The default local source policy has no expiry. Set `--retention-days` on staging to assign an expiration at intake.

## Replaceable components

`MemoryRepository` is the persistence boundary. A PostgreSQL implementation can use indexed record IDs, source queue uniqueness, transactional checkpoint row locks, and row-level security for defense in depth. Keep policy decisions at the service boundary and implement SQL dialect and transaction differences in the repository. [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)

The information service provides structured, lexical and relationship retrieval against authorized snapshots. The semantic adapter consumes a ranking provider and requires a separate grant. The default lexical implementation is a deterministic fixture-scale baseline. SQLite FTS5 and PostgreSQL full-text search are candidates for indexed lexical retrieval. PostgreSQL with pgvector can provide similarity search behind the semantic adapter as scale requires. Ranked results keep their coverage label. [SQLite FTS5](https://www.sqlite.org/fts5.html) · [PostgreSQL full-text search](https://www.postgresql.org/docs/current/textsearch.html) · [pgvector](https://github.com/pgvector/pgvector)

The local classifier uses a hint and the remote adapter accepts an operator-supplied model transport. Both return proposals. Remote classification requires an explicit egress grant and receives the evidence text and suggested kind, with credentials held outside the workflow. The local Studio CLI uses the local classifier. Remote provider calls are exercised through a test transport. No distributed services are required.

