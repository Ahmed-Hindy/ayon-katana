"""Node-backed AYON publish instance persistence for Katana."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Optional

from ayon_core.pipeline import AYON_INSTANCE_ID

from . import compat, containers, lib

_INSTANCE_PARAMETER = "user.ayon.instance.data"
_SOURCE_ID_PARAMETER = "user.ayon.nodegraphSourceId"


def get_source_id(node) -> Optional[str]:
    """Read the persistent identity of a node graph source Group."""
    return lib.get_string_parameter(node, _SOURCE_ID_PARAMETER)


def set_source_id(node, source_id: str) -> None:
    """Bind a new source Group without using its mutable Katana name."""
    lib.set_string_parameter(node, _SOURCE_ID_PARAMETER, source_id)
    if get_source_id(node) != source_id:
        raise RuntimeError(f"Could not mark Katana source {node.getName()!r}.")


def resolve_nodegraph_source(data):
    """Resolve exactly one artist-owned Group, even after a rename or reload."""
    source_id = data.get("nodegraph_source_id")
    name = data.get("nodegraph_node")
    if not source_id:
        raise ValueError(
            f"Node graph {name!r} has no persistent source ID. "
            "Select the intended Group and recreate the publish instance."
        )
    matches = [
        node
        for node in compat.get_groups()
        if get_source_id(node) == source_id and not containers.is_managed(node)
    ]
    if not matches:
        raise ValueError(f"Node graph source no longer exists: {name!r}.")
    if len(matches) > 1:
        names = ", ".join(node.getName() for node in matches)
        raise ValueError(
            f"Multiple Groups share a node graph source ID: {names}. "
            "Undo the copy or clear user.ayon.nodegraphSourceId on the copy."
        )
    return matches[0]


def imprint(node, data: dict[str, Any]) -> None:
    """Store AYON creator instance data on a Katana node.

    Args:
        node (NodegraphAPI.Node): Katana node representing a publish instance.
        data: Serialized ``CreatedInstance`` data.
    """
    instance_data = dict(data)
    instance_data.setdefault("id", AYON_INSTANCE_ID)
    lib.write_json_parameter(node, _INSTANCE_PARAMETER, instance_data)


def read(node) -> Optional[dict[str, Any]]:
    """Read AYON creator instance data from a Katana node.

    Args:
        node (NodegraphAPI.Node): Katana node to inspect.

    Returns:
        Parsed instance data, or ``None`` when the node is not an instance.
    """
    data = lib.read_json_parameter(node, _INSTANCE_PARAMETER)
    if not isinstance(data, dict) or data.get("id") != AYON_INSTANCE_ID:
        return None
    return data


def iter_nodes(parent_node=None) -> Iterator:
    """Yield every Katana node recursively below a parent.

    Args:
        parent_node (NodegraphAPI.Node | None): Parent node. Defaults to Katana's
            root node.

    Yields:
        Katana nodes in depth-first order.
    """
    yield from compat.iter_nodes(parent_node)


def iter_instances() -> Iterator[tuple[Any, dict[str, Any]]]:
    """Yield Katana nodes carrying AYON creator instance data."""
    for node in iter_nodes():
        data = read(node)
        if data is not None and not containers.is_managed(node):
            yield node, data
