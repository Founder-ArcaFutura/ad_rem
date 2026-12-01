"""Assemblies for the local CLI and Studio. Authentication belongs at the host boundary."""
from contextlib import closing, contextmanager
import sqlite3

from ad_rem import Store, replay
from .information import InformationService, LocalClassifier, default_strategies
from .modules import WorkflowContext
from .ontology import Authority, SourcePolicy
from .storage import SQLiteMemory, connect


READ_GRANTS = frozenset({"memory.form", "memory.recall"})
RUN_GRANTS = READ_GRANTS | {"memory.persist"}
OPERATOR_GRANTS = RUN_GRANTS | {"memory.stage", "memory.review"}


@contextmanager
def sqlite_repository(database, policies):
    with closing(connect(database)) as db:
        yield SQLiteMemory(db, policies)


@contextmanager
def local_memory(database, workspace="local", *, grants=RUN_GRANTS, classifier=None, strategies=None,
                 retention_days=None, storage=sqlite_repository):
    authority = Authority(workspace, "local-operator", frozenset({"manual", "imports", "assistant"}), frozenset(grants))
    policies = {source: SourcePolicy(retention_days) for source in authority.sources}
    with storage(database, policies) as repository, closing(sqlite3.connect(":memory:")) as fixture:
        store = Store(fixture)
        replay(store)
        memory = InformationService(
            repository, authority,
            classifier or LocalClassifier(), strategies if strategies is not None else default_strategies(),
        )
        yield WorkflowContext(store, memory)
