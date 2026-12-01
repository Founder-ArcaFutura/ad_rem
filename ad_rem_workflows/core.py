"""Manifest registry and a local typed DAG runner."""
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from graphlib import CycleError, TopologicalSorter
import re
from typing import Callable


class ValidationError(ValueError):
    pass


@dataclass(frozen=True)
class Port:
    type: str
    coverage: str = "any"
    optional: bool = False

    def __post_init__(self):
        if self.coverage not in {"any", "exhaustive", "ranked"}:
            raise ValidationError("Unknown coverage contract")


@dataclass(frozen=True)
class Manifest:
    id: str
    version: int
    label: str
    icon: str
    description: str
    intended_use: str
    preconditions: tuple[str, ...]
    guarantees: tuple[str, ...]
    limitations: tuple[str, ...]
    examples: tuple[dict, ...]
    inputs: dict[str, Port] = field(default_factory=dict)
    outputs: dict[str, Port] = field(default_factory=dict)
    configuration: dict[str, dict] = field(default_factory=dict)
    permissions: tuple[str, ...] = ()
    effect: str = "read_only"
    retry: str = "manual"


@dataclass(frozen=True)
class Module:
    manifest: Manifest
    execute: Callable | None = None
    graph: dict | None = None


class Registry:
    def __init__(self):
        self._modules = {}
        self._types = {}
        self._schemas = {}

    def register_type(self, name, validator, schema=None):
        if name in self._types:
            raise ValidationError(f"Type already registered: {name}")
        self._types[name] = validator
        self._schemas[name] = deepcopy(schema or {})

    def check(self, port, value):
        if not self._types[port.type](value):
            raise ValidationError(f"Expected {port.type} payload")
        if port.coverage != "any" and (
            not isinstance(value, dict) or value.get("coverage") != port.coverage
        ):
            raise ValidationError(f"Expected {port.coverage} coverage")

    def register(self, module):
        manifest = module.manifest
        key = (manifest.id, manifest.version)
        if key in self._modules or (module.execute is None) == (module.graph is None):
            raise ValidationError("Register one implementation per module and version")
        for port in (*manifest.inputs.values(), *manifest.outputs.values()):
            if port.type not in self._types:
                raise ValidationError(f"Unknown port type: {port.type}")
        if module.graph is not None:
            if manifest.configuration or any(port.optional for port in manifest.inputs.values()):
                raise ValidationError("Supply composite settings through required input ports")
            validate(self, module.graph, manifest.inputs, manifest.outputs)
            if not capabilities(self, module.graph).issubset(manifest.permissions):
                raise ValidationError("The composite must declare its child permissions")
        self._modules[key] = deepcopy(module)

    def get(self, key):
        if not isinstance(key, list) or len(key) != 2 or not isinstance(key[0], str) or type(key[1]) is not int:
            raise ValidationError("A module reference requires an ID and integer version")
        try:
            return deepcopy(self._modules[tuple(key)])
        except KeyError as exc:
            raise ValidationError(f"Unknown module: {key}") from exc

    def catalog(self):
        return [
            {**asdict(module.manifest), "kind": "composite" if module.graph else "atomic",
             "graph": deepcopy(module.graph),
             "payload_schemas": {port.type: deepcopy(self._schemas[port.type]) for port in
                                 (*module.manifest.inputs.values(), *module.manifest.outputs.values())}}
            for module in self._modules.values()
        ]


def configuration(manifest, supplied):
    if not isinstance(supplied, dict) or supplied.keys() - manifest.configuration.keys():
        raise ValidationError(f"Unknown configuration for {manifest.id}")
    values = {}
    types = {"string": str, "integer": int, "boolean": bool}
    for name, schema in manifest.configuration.items():
        value = supplied.get(name, schema.get("default"))
        if type(value) is not types[schema["type"]]:
            raise ValidationError(f"Invalid configuration: {name}")
        if "minimum" in schema and value < schema["minimum"]:
            raise ValidationError(f"{name} is below its minimum")
        if "enum" in schema and value not in schema["enum"]:
            raise ValidationError(f"Invalid choice for {name}")
        values[name] = value
    return values


def compatible(source, target):
    return source.type == target.type and (target.coverage == "any" or source.coverage == target.coverage)


def validate(registry, graph, input_ports=None, expected_outputs=None):
    """Return dependencies in execution order. Bindings are [node, port]."""
    external = input_ports or {}
    if not isinstance(graph, dict) or graph.get("schema_version") != 1:
        raise ValidationError("Unsupported workflow schema")
    nodes, outputs = graph.get("nodes"), graph.get("outputs")
    if not isinstance(nodes, dict) or not nodes or not isinstance(outputs, dict) or not outputs:
        raise ValidationError("A graph requires nodes and named outputs")
    modules = {}
    for name, node in nodes.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name) or not isinstance(node, dict):
            raise ValidationError(f"Invalid node: {name}")
        modules[name] = registry.get(node.get("module"))

    def source_port(binding):
        if not isinstance(binding, list) or len(binding) != 2 or any(not isinstance(x, str) for x in binding):
            raise ValidationError("Use [node, port] for each binding")
        source, port = binding
        available = external if source == "$input" else (
            modules[source].manifest.outputs if source in modules else {}
        )
        if port not in available:
            raise ValidationError(f"Unknown output: {source}.{port}")
        return available[port]

    sorter = TopologicalSorter()
    for name, node in nodes.items():
        manifest = modules[name].manifest
        configuration(manifest, node.get("config", {}))
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict) or inputs.keys() - manifest.inputs.keys():
            raise ValidationError(f"Unknown inputs at {name}")
        for port, expected in manifest.inputs.items():
            if port not in inputs:
                if not expected.optional:
                    raise ValidationError(f"Missing input: {name}.{port}")
            elif not compatible(source_port(inputs[port]), expected):
                raise ValidationError(f"Incompatible type or coverage: {name}.{port}")
        sorter.add(name, *(binding[0] for binding in inputs.values() if binding[0] != "$input"))

    if expected_outputs is not None and expected_outputs.keys() != outputs.keys():
        raise ValidationError("Composite output names must match the manifest")
    for name, binding in outputs.items():
        actual = source_port(binding)
        if expected_outputs is not None:
            expected = expected_outputs[name]
            if not compatible(actual, expected) or actual.optional and not expected.optional:
                raise ValidationError(f"Incompatible composite output: {name}")
    try:
        return tuple(sorter.static_order())
    except CycleError as exc:
        raise ValidationError("Workflow contains a cycle") from exc


def capabilities(registry, graph):
    return {
        permission for node in graph["nodes"].values()
        for permission in registry.get(node["module"]).manifest.permissions
    }


def run(registry, graph, *, grants=(), context=None, allowed_effects=(),
        external=None, input_ports=None, include_trace_values=True):
    bindings = external or {}
    ports = input_ports or {}
    if bindings.keys() - ports.keys() or any(port not in bindings and not contract.optional
                                            for port, contract in ports.items()):
        raise ValidationError("Workflow input bindings do not match the declared ports")
    for port,value in bindings.items():
        registry.check(ports[port],value)
    order = validate(registry, graph, ports)
    if capabilities(registry, graph) - set(grants):
        raise ValidationError("Execution requires additional permissions")
    trace = []

    def execute(graph, order, external, prefix):
        results = {"$input": external}
        statuses = {}
        for name in order:
            step = graph["nodes"][name]
            module = registry.get(step["module"])
            manifest = module.manifest
            inputs = {}
            status = "completed"
            entry = {"node": prefix + name, "module": step["module"], "inputs": {}, "outputs": []}
            for port, (source, output) in step.get("inputs", {}).items():
                entry["inputs"][port] = [prefix + source, output]
                if statuses.get(source) in {"failed", "blocked"}:
                    status = "blocked"
                elif output in results[source]:
                    inputs[port] = deepcopy(results[source][output])
                elif not manifest.inputs[port].optional and status != "blocked":
                    status = "skipped"
            result = {}
            if status == "completed":
                try:
                    if manifest.effect != "read_only" and manifest.effect not in allowed_effects:
                        raise ValidationError("This execution did not authorize the module effect")
                    for port, value in inputs.items():
                        registry.check(manifest.inputs[port], value)
                    if module.graph is not None:
                        nested_order = validate(registry, module.graph, manifest.inputs, manifest.outputs)
                        result, nested_status = execute(module.graph, nested_order, inputs, prefix + name + "/")
                        if nested_status == "failed":
                            raise ValidationError("A composite step failed")
                    else:
                        result = module.execute(inputs, configuration(manifest, step.get("config", {})), context)
                    if not isinstance(result, dict) or result.keys() - manifest.outputs.keys():
                        raise ValidationError("Module returned undeclared outputs")
                    for port, contract in manifest.outputs.items():
                        if port in result:
                            registry.check(contract, result[port])
                        elif not contract.optional:
                            raise ValidationError(f"Required output missing: {port}")
                except Exception as exc:
                    status, result = "failed", {}
                    entry["error"] = str(exc) if isinstance(exc, ValidationError) else type(exc).__name__
            statuses[name], results[name] = status, result
            entry.update(status=status, outputs=sorted(result))
            if include_trace_values:
                entry["result"] = deepcopy(result)
            trace.append(entry)

        emitted = {name: results[node][port] for name, (node, port) in graph["outputs"].items()
                   if port in results[node]}
        if any(state in {"failed", "blocked"} for state in statuses.values()):
            return emitted, "failed"
        return emitted, "completed" if len(emitted) == len(graph["outputs"]) else "incomplete"

    outputs, status = execute(graph, order, bindings, "")
    return {"status": status, "outputs": outputs, "trace": trace}
