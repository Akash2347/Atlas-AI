"""Detect redundant graph generation without accepting incomplete model output."""
from collections import Counter
import hashlib
import json


class ModelOutputRepetition(ValueError):
    def __init__(self, partial_output, reason=None):
        self.partial_output = partial_output
        super().__init__(reason or "Structured generation repeated an equivalent analytical operation; reuse existing graph nodes and finish the output contract")


def check_json_nesting(piece, state=(0, False, False), *, content=None):
    """Bound unfinished expressions before node-based repetition can inspect them.

    This is a wire safety bound, above the typed expression recursion capacity,
    not semantic acceptance of any complete or incomplete expression.
    """
    depth, quoted, escaped = state
    for character in piece:
        if quoted:
            if escaped: escaped = False
            elif character == '\\': escaped = True
            elif character == '"': quoted = False
        elif character == '"': quoted = True
        elif character in '{[':
            depth += 1
            if depth > 256:
                raise ModelOutputRepetition(content if content is not None else piece,
                    "Structured generation exceeded analytical expression nesting capacity; use a finite expression with inspected operands, not an unfinished recursive operator chain")
        elif character in '}]': depth -= 1
    return depth, quoted, escaped


def completed_nodes(content):
    """Read complete nodes from a possibly incomplete top-level JSON envelope."""
    decoder = json.JSONDecoder()
    text = content.lstrip()
    if not text.startswith("{"):
        return []
    position = 1
    try:
        while True:
            while position < len(text) and text[position] in " \r\n\t,":
                position += 1
            key, position = decoder.raw_decode(text, position)
            while position < len(text) and text[position].isspace():
                position += 1
            if text[position] != ":":
                return []
            position += 1
            while position < len(text) and text[position].isspace():
                position += 1
            if key != "nodes":
                _, position = decoder.raw_decode(text, position)
                continue
            if text[position] != "[":
                return []
            position += 1
            nodes = []
            while True:
                while position < len(text) and text[position] in " \r\n\t,":
                    position += 1
                try:
                    node, position = decoder.raw_decode(text, position)
                except (ValueError, IndexError):
                    return nodes
                if not isinstance(node, dict):
                    return nodes
                nodes.append(node)
    except (ValueError, IndexError):
        return []


def check_graph_repetition(content, maximum=3):
    """Alpha-normalize completed dependencies; repeated sources alone are legal.

    This is a generation-loop safeguard, not plan verification. Nothing parsed
    here can execute. Self-joins/filters with different dependencies or predicates
    retain distinct fingerprints. Equal computations should share graph nodes.
    """
    identities, outputs, counts, empty_join_depth = {}, {}, Counter(), {}
    def normalize(value):
        if isinstance(value, list):
            return [normalize(v) for v in value]
        if not isinstance(value, dict):
            return value
        if value.get("kind") == "column":
            ref, name = value.get("ref"), value.get("name")
            return {"kind": "column", "ref": identities.get(ref, ref),
                    "name": outputs.get(ref, {}).get(name, name)}
        result = {}
        for key, item in value.items():
            if key == "requirements":
                continue
            if key == "ref":
                result[key] = identities.get(item, item)
            elif key == "inputs" and isinstance(item, list):
                result[key] = [identities.get(v, v) for v in item]
            else:
                result[key] = normalize(item)
        return result
    for node in completed_nodes(content):
        if isinstance(node.get("expressions"), dict) or isinstance(node.get("predicate"), list):
            from agent.reasoning.planning_wire import expand_node, CompactPlanError
            try:
                node = expand_node(node)
            except (CompactPlanError, TypeError, KeyError):
                continue  # Streaming safeguards never accept/execute partial IR.
        # Normalize explicit defaults and aliases as well as node IDs. Renaming
        # an unchanged AVG output does not turn a generation loop into new work.
        try:
            from agent.reasoning.analytical_ir import Node
            node = Node.model_validate(node).model_dump(mode="json", exclude_defaults=True)
        except ValueError:
            pass  # Invalid nodes are still never executable or accepted here.
        identifier = node.get("id")
        if node.get("kind") == "join" and node.get("join_type", "inner") not in {"semi", "anti"} and not node.get("expressions"):
            # In the canonical IR these joins expose no fields. A following
            # join cannot read a prior join's key without projections. Detect
            # this non-executable growing chain as well as exact duplicate DAGs.
            depth = 1 + max((empty_join_depth.get(dep, 0) for dep in node.get("inputs", [])), default=0)
            empty_join_depth[identifier] = depth
            if depth >= maximum:
                raise ModelOutputRepetition(content)
        fields = {e["name"]: hashlib.sha256(json.dumps(normalize(e["expression"]), sort_keys=True).encode()).hexdigest()
                  for e in node.get("expressions", []) if isinstance(e, dict) and "name" in e and "expression" in e}
        value = normalize({k: v for k, v in node.items() if k not in {"id", "expressions", "grain", "group_by"}})
        if node.get("expressions"):
            value["expressions"] = [normalize(e["expression"]) for e in node["expressions"]]
        for key in ("grain", "group_by"):
            if node.get(key):
                value[key] = [fields.get(name, name) for name in node[key]]
        signature = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if isinstance(node.get("id"), str):
            identities[node["id"]] = signature
            outputs[node["id"]] = fields
        if node.get("kind") != "source":
            counts[signature] += 1
            if counts[signature] >= maximum:
                raise ModelOutputRepetition(content)
