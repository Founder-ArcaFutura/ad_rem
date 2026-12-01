"""Optional plugin that installs a separate executable module."""
from pathlib import Path
import sys

from .core import Manifest, Port
from .sdk import script_module


def install(registry):
    ports = {"front": Port("Front")}
    manifest = Manifest(
        id="example.script", version=1, label="Normalize front with script", icon="⌘",
        description="Normalize spaces in a front name.",
        intended_use="Demonstrate an independently executable JSON script.",
        preconditions=("Supply a front name.",),
        guarantees=("Collapses whitespace and preserves words.",),
        limitations=("Does not resolve project aliases.",),
        examples=({},), inputs=ports, outputs=ports,
    )
    registry.register(script_module(
        manifest, Path(sys.executable), (str(Path(__file__).with_name("script_example.py")),),
    ))
