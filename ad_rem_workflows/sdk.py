"""Trusted module registration and future connector boundaries."""
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol
import json
import subprocess

from .core import Manifest, Module, ValidationError


class SourceAdapter(Protocol):
    def read_page(self, scope: str, checkpoint: str | None) -> "SourcePage": ...


class SourcePage(Protocol):
    records: Sequence[Mapping]
    next_checkpoint: str | None
    complete: bool


class MemoryReader(Protocol):
    def get_front_context(self, front: str) -> dict: ...


class Classifier(Protocol):
    def classify(self, evidence: Mapping, categories: Sequence[str]) -> Mapping: ...


def script_module(manifest: Manifest, executable: Path, args: tuple[str, ...] = (), *, timeout: float = 30):
    """Adapt a trusted, operator-installed program using JSON over standard streams."""
    executable = executable.resolve(strict=True)
    if manifest.effect != "read_only":
        raise ValidationError("The local studio executes read-only modules")

    def execute(inputs, config, context):
        try:
            result = subprocess.run(
                [str(executable), *args], input=json.dumps({"inputs": inputs, "config": config}),
                capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=True,
            )
            return json.loads(result.stdout)
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            raise ValidationError(f"Script failed: {type(exc).__name__}") from exc

    return Module(manifest, execute)
