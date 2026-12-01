"""Provider-backed assembly for local hosts and authenticated clients."""
from contextlib import contextmanager

from ad_rem_memory.application import local_memory
from ad_rem_memory.information import default_strategies
from ad_rem_memory.ontology import MemoryError
from .providers import ProviderSettings, registry


@contextmanager
def intelligence(db, memory_path, workspace, *, grants, provider_registry=None, secrets=None,
                 retention_days=None):
    profile = ProviderSettings(db,workspace,provider_registry or registry(),secrets)
    classifier_spec, classifier = profile.build("classifier") if "memory.form" in grants else (None, None)
    _, storage = profile.build("storage")
    strategies = default_strategies()

    def semantic(rows, request):
        _, embedder = profile.build("embedding")
        _, ranker = profile.build("retrieval")
        return ranker(embedder)(rows, request)

    strategies["semantic"] = semantic
    grants = set(grants)
    if classifier_spec is not None and classifier_spec.remote:
        grants.add("memory.remote_classify")
    if "memory.recall" in grants:
        grants.add("memory.semantic")
    with local_memory(memory_path,workspace,grants=grants,classifier=classifier,
                      strategies=strategies,storage=storage,retention_days=retention_days) as context:
        yield context


def bind_workspace(db, workspace):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS workflow_workspace (
            slot INTEGER PRIMARY KEY CHECK(slot = 1), workspace TEXT NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO workflow_workspace VALUES(1,?)", (workspace,))
        if db.execute("SELECT workspace FROM workflow_workspace WHERE slot=1").fetchone()[0] != workspace:
            raise MemoryError("This workflow database is bound to a different workspace")
