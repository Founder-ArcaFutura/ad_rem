"""Example separately registered module used by the research template."""
from .builtins import register
from .core import Port


def add_source_index(inputs, settings, context):
    batch = inputs["batch"]
    return {"batch": {
        **batch, "source_index": list(dict.fromkeys(row["source_ref"] for row in batch["records"])),
    }}


def install(registry):
    port = Port("EvidenceBatch", "ranked")
    register(registry, "research.sources", "Index research sources", "sources", add_source_index,
             inputs={"batch": port}, outputs={"batch": port},
             intended_use="Identify the distinct sources behind a set of research matches.",
             guarantees="Preserves the batch and adds distinct source references.",
             limitations="The index is limited to the matched records.")
