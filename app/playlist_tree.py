"""Shape rules of the playlist tree, shared by the live and the XML backend.

Works on the flat node list both keep (``ID``, ``ParentID``, ``Type``, ``Seq``) and
never writes to the library. Only a folder (Type "0") may hold nodes, and no folder may end up
below itself: such a ring hangs on no root, so everything in it left the tree.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

Node = dict[str, Any]

ROOT = "ROOT"


def is_root(parent_id: Any) -> bool:
    """True for the library root ("ROOT", rbox's "root", or no parent at all)."""
    return not parent_id or str(parent_id).upper() == ROOT


def is_folder(node: Node) -> bool:
    """True when ``node`` may hold other nodes. A node without a type counts as a folder."""
    return str(node.get("Type", "0")) == "0"


def _seq(node: Node) -> int:
    return node.get("Seq") or 0


def _top_of(node_id: str, parent_of: dict[str, str | None]) -> str:
    """The node to show at top level for ``node_id``, which no root reaches.

    That is the node whose parent does not exist, or the first member (in list order)
    of the ring the way up ends in: the same one for every node of the ring.
    """
    seen: set[str] = set()
    cur = node_id
    while cur not in seen:
        seen.add(cur)
        parent = parent_of[cur]
        if parent is None:
            return cur
        cur = parent
    ring = {cur}
    step = parent_of[cur]
    while step is not None and step not in ring:
        ring.add(step)
        step = parent_of[step]
    return next(nid for nid in parent_of if nid in ring)


def build_tree(playlists: Iterable[Node]) -> tuple[list[Node], list[Node]]:
    """Nest the flat list under ``Children``: ``(root nodes, stray nodes)``.

    A stray hangs on no root: its parent is missing or cannot hold nodes, or it is
    part of a ring. It is meant to be shown at top level, where it can be dragged to a
    proper place. Every node appears exactly once; the input is not changed.
    """
    nodes: dict[str, Node] = {str(r["ID"]): {**r, "Children": []} for r in playlists}
    parent_of: dict[str, str | None] = {}
    roots: list[Node] = []
    for nid, node in nodes.items():
        parent_id = node.get("ParentID")
        parent = None if is_root(parent_id) else nodes.get(str(parent_id))
        if parent is not None and is_folder(parent):
            parent["Children"].append(node)
            parent_of[nid] = str(parent_id)
        else:
            parent_of[nid] = None
            if is_root(parent_id):
                roots.append(node)

    reached: set[str] = set()

    def _reach(start: Node) -> None:
        stack = [start]
        while stack:
            node = stack.pop()
            reached.add(str(node["ID"]))
            stack.extend(node["Children"])

    for node in roots:
        _reach(node)
    strays: list[Node] = []
    for nid in nodes:
        if nid in reached:
            continue
        top = _top_of(nid, parent_of)
        above = parent_of[top]
        if above is not None:  # ring: cut it here, or the result would never end
            children = nodes[above]["Children"]
            nodes[above]["Children"] = [c for c in children if c is not nodes[top]]
        strays.append(nodes[top])
        _reach(nodes[top])

    for node in nodes.values():
        node["Children"].sort(key=_seq)
    roots.sort(key=_seq)
    strays.sort(key=_seq)
    return roots, strays


def shown_parent(playlists: Iterable[Node], node: Node) -> str:
    """The parent id ``node`` is shown under: ``ROOT`` for a stray, else its ParentID."""
    if is_root(node.get("ParentID")):
        return ROOT
    _, strays = build_tree(playlists)
    if any(str(s["ID"]) == str(node["ID"]) for s in strays):
        return ROOT
    return str(node["ParentID"])


def descendants(playlists: Iterable[Node], pid: str) -> set[str]:
    """``pid`` and every node shown below it, so a ring is cut where the tree cuts it."""
    roots, strays = build_tree(playlists)
    stack = roots + strays
    while stack:
        node = stack.pop()
        if str(node["ID"]) == str(pid):
            break
        stack.extend(node["Children"])
    else:
        return {str(pid)}
    found: set[str] = set()
    stack = [node]
    while stack:
        node = stack.pop()
        found.add(str(node["ID"]))
        stack.extend(node["Children"])
    return found


def hanging_on(playlists: Iterable[Node], doomed: set[str]) -> list[str]:
    """Nodes not in ``doomed`` whose stored parent is: shown elsewhere, lost by a cascade.

    In a ring that is the member shown on top when a folder below it is deleted.
    """
    return [
        str(p["ID"])
        for p in playlists
        if str(p["ID"]) not in doomed and str(p.get("ParentID")) in doomed
    ]


def place(siblings: Iterable[Node], node: Node, index: int | None = None) -> None:
    """Number ``siblings`` (without ``node``) from 0 with ``node`` at ``index``, None = last."""
    order = sorted(siblings, key=_seq)
    order.insert(len(order) if index is None else index, node)
    for seq, item in enumerate(order):
        item["Seq"] = seq


def move_refusal(playlists: Iterable[Node], pid: str, parent_id: Any) -> str | None:
    """Why ``pid`` cannot be moved into ``parent_id``, None when it can."""
    by_id = {str(p["ID"]): p for p in playlists}
    if str(pid) not in by_id:
        return f"playlist {pid} does not exist"
    if is_root(parent_id):
        return None
    parent = by_id.get(str(parent_id))
    if parent is None:
        return f"target folder {parent_id} does not exist"
    if not is_folder(parent):
        return f"target {parent_id} is not a folder"
    seen: set[str] = set()
    cur: Node | None = parent
    while cur is not None and str(cur["ID"]) not in seen:
        if str(cur["ID"]) == str(pid):
            return "a folder cannot be moved into itself or one of its subfolders"
        seen.add(str(cur["ID"]))
        cur = by_id.get(str(cur.get("ParentID")))
    return None
