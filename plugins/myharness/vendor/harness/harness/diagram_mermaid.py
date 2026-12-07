"""Mermaid text for a diagram version (#294), so a host can render the design inline.

It draws the same records the dashboard scenes draw (harness.diagram_scenes), one block per
relevant diagram type. Mermaid node ids are positional (n1, n2, ...) because record ids are not
Mermaid-safe; comments name the record ids that `elements` lists, never the Mermaid ids.
"""

from typing import Any

from harness.diagram_model import TITLES, relevant_types

# Mermaid ends a statement at ';', starts a comment or an entity (#name;) at '#', and reads
# quotes, brackets and pipes as syntax, so labels carry look-alikes instead (#294 review).
_SAFE = (
    ('"', "'"),
    ("|", "/"),
    ("[", "("),
    ("]", ")"),
    ("{", "("),
    ("}", ")"),
    (";", ","),
    ("#", "\uff03"),
)


def _quote(text: str) -> str:
    """A label Mermaid shows literally: no statement ends, comments, quotes or line breaks."""
    cleaned = " ".join(str(text).split())
    for char, repl in _SAFE:
        cleaned = cleaned.replace(char, repl)
    return cleaned


class _Ids:
    def __init__(self) -> None:
        self.names: dict[str, str] = {}

    def __call__(self, record_id: str) -> str:
        return self.names.setdefault(record_id, f"n{len(self.names) + 1}")


def _edge(ids: _Ids, edge: dict[str, Any], labels: list[str]) -> str:
    text = ", ".join(_quote(label) for label in labels if label)
    arrow = f' -->|"{text}"| ' if text else " --> "
    return f"    {ids(edge['from'])}{arrow}{ids(edge['to'])}"


def _graph(components: list[dict[str, Any]], edges: list[dict[str, Any]]) -> list[str]:
    ids, lines = _Ids(), ["flowchart LR"]
    for component in components:
        lines.append(f'    {ids(component["id"])}["{_quote(component["name"])}"]')
    lines += [_edge(ids, edge, edge["labels"]) for edge in edges]
    return lines


def _component(data: dict[str, Any]) -> list[str]:
    ends = {end for c in data["connections"] for end in (c["from"], c["to"])}
    shown = [c for c in data["components"] if c["declared"] or c["id"] in ends]
    return _graph(shown, data["connections"])


def _data_flow(data: dict[str, Any]) -> list[str]:
    ends = {end for f in data["flows"] for end in (f["from"], f["to"])}
    return _graph([c for c in data["components"] if c["id"] in ends], data["flows"])


def _sequence(data: dict[str, Any]) -> list[str]:
    names = {c["id"]: c["name"] for c in data["components"]}
    order = list(dict.fromkeys(end for m in data["messages"] for end in (m["from"], m["to"])))
    ids, lines = _Ids(), ["sequenceDiagram"]
    lines += [f"    participant {ids(cid)} as {_quote(names[cid])}" for cid in order]
    for message in data["messages"]:
        text = _quote(message["text"]).replace(":", " -") or " "
        lines.append(f"    {ids(message['from'])}->>{ids(message['to'])}: {text}")
    return lines


def _state(data: dict[str, Any]) -> list[str]:
    ids, lines = _Ids(), ["stateDiagram-v2"]
    for machine in data["machines"]:
        lines.append(f'    state "{_quote(machine["name"])}" as {ids(machine["id"])} {{')
        for state in machine["states"]:
            lines.append(f'        state "{_quote(state["name"])}" as {ids(state["id"])}')
        for transition in machine["transitions"]:
            events = ", ".join(_quote(event) for event in transition["events"] if event)
            text = f": {events.replace(':', ' -')}" if events else ""
            lines.append(f"        {ids(transition['from'])} --> {ids(transition['to'])}{text}")
        lines.append("    }")
    return lines


def _deployment(data: dict[str, Any]) -> list[str]:
    names = {c["id"]: c["name"] for c in data["components"]}
    ids, lines = _Ids(), ["flowchart LR"]
    for node in data["nodes"]:
        lines.append(f'    subgraph {ids(node["id"])}["{_quote(node["name"])}"]')
        for deployment in (d for d in data["deployments"] if d["node"] == node["id"]):
            name = _quote(names[deployment["component"]])
            lines.append(f'        {ids(deployment["id"])}["{name}"]')
        lines.append("    end")
    return lines


RENDERERS = {
    "component": _component,
    "sequence": _sequence,
    "data_flow": _data_flow,
    "state": _state,
    "deployment": _deployment,
}


def mermaid(data: dict[str, Any]) -> list[tuple[str, str]]:
    """(title, Mermaid source) for each diagram type the model has, in the dashboard's order."""
    return [(TITLES[kind], "\n".join(RENDERERS[kind](data))) for kind in relevant_types(data)]
