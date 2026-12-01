# ad_rem

Have your AI assistant attend to the matter at hand.

Ad Rem assembles context for a specific workflow from durable records.

## Project Briefing editor

Python 3.11 or newer. SQLite is included with Python.

```powershell
python -m briefing_web
```

Open [the local editor](http://127.0.0.1:8765/). Change the activity window from seven days to two, then choose **Preview**. The NED activity drops out while the older AWS commitment stays visible. Open the AWS item to see its inclusion rule and source. Choose **Save and run** to persist the workflow. Reloading or restarting the editor loads that saved version. **Reset draft** reopens the saved settings.

The editor uses a local SQLite file, `ad-rem-briefing.sqlite`, with a fictionalized November 30 fixture and versioned workflow definitions. A new database starts with the bundled `project-briefing.json` definition. Use `--db` to choose a different briefing database and `--port` to change the loopback port. The replay date stays fixed so edits can be compared against the same evidence. The editor is intended for local, single-user use. The activity window can be edited through a form beside the workflow steps. Connectors, model-based routing, and drag-and-drop editing are future slices.

## Stateboard reconciliation replay

```powershell
python -m ad_rem replay
python -m unittest -v
```

The default replay uses an in-memory database and prints the Boardy context before and after the batch, the result of a retry, and the older open AWS commitment. Source references identify fixture records. To inspect a persisted replay, choose a separate new SQLite filename.

```powershell
python -m ad_rem replay --db ad-rem-replay.sqlite
python -m ad_rem context --db ad-rem-replay.sqlite --front Boardy
```

- A source stream has a queue per front. Evidence is unique within that queue by source ID and has a contiguous local position for checkpointing.
- Reconciliation accepts reviewed decisions, checks that they cover the full batch, and writes the events, checkpoint, and retry receipt together.
- The read-only context workflow returns checkpoints, open commitments, pending evidence, and a count for each step.

See [LICENSE](LICENSE) for the repository's current license.
