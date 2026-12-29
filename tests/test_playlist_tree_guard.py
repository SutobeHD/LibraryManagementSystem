"""Moving a node in the playlist tree must never make it disappear.

rbox (and the old code) wrote a folder into its own subfolder without an error: the ring
hangs on no root, so the folder and everything in it left the tree, and listing its tracks
never ended. Live half on a fake rbox handle, XML half on the real class in memory.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from app import playlist_tree
from app.database import RekordboxXMLDB

Node = dict[str, Any]


def _node(nid: str, parent: str = "ROOT", kind: str = "0", seq: int = 0) -> Node:
    return {"ID": nid, "Name": nid, "ParentID": parent, "Type": kind, "Seq": seq}


# ZA > ZB > ZC > P2; F (empty folder); P1, S (smart) at the root
def _nodes() -> list[Node]:
    return [
        _node("ZA", seq=1),
        _node("ZB", "ZA", seq=1),
        _node("ZC", "ZB", seq=1),
        _node("P2", "ZC", "1", seq=1),
        _node("F", seq=2),
        _node("P1", kind="1", seq=3),
        _node("S", kind="4", seq=4),
    ]


def _shown(tree: list[Node]) -> list[str]:
    """Every id in the tree, one entry per appearance (pre-order)."""
    out: list[str] = []
    for n in tree:
        out.append(n["ID"])
        out.extend(_shown(n["Children"]))
    return out


def _in_time(fn: Callable[[], Any], seconds: float = 5.0) -> Any:
    """Result of ``fn``; fails instead of hanging the run when it never returns."""
    box: list[Any] = []
    t = threading.Thread(target=lambda: box.append(fn()), daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "still running: endless loop"
    return box[0]


# --- the shared rules --------------------------------------------------------------


def test_healthy_tree_is_nested_and_sorted() -> None:
    nodes = [*_nodes(), _node("P0", kind="1", seq=0)]
    roots, strays = playlist_tree.build_tree(nodes)
    assert strays == []
    assert _shown(roots) == ["P0", "ZA", "ZB", "ZC", "P2", "F", "P1", "S"]
    assert all("Children" not in n for n in nodes)  # input untouched


@pytest.mark.parametrize("start", range(7))
def test_ring_is_shown_once_at_top_level_whatever_the_list_order(start: int) -> None:
    nodes = _nodes()
    nodes[0]["ParentID"] = "ZB"  # ZA <-> ZB, with ZC > P2 hanging off the ring
    nodes = nodes[start:] + nodes[:start]
    roots, strays = playlist_tree.build_tree(nodes)
    assert _shown(roots) == ["F", "P1", "S"]
    assert len(strays) == 1 and strays[0]["ID"] in ("ZA", "ZB")
    assert sorted(_shown(strays)) == ["P2", "ZA", "ZB", "ZC"]


def test_folder_that_is_its_own_parent_and_missing_parent() -> None:
    nodes = [_node("A", "A"), _node("B", "gone"), _node("C", "B")]
    roots, strays = playlist_tree.build_tree(nodes)
    assert roots == []
    assert sorted(_shown(strays)) == ["A", "B", "C"]
    assert {s["ID"] for s in strays} == {"A", "B"}


def test_node_below_a_playlist_is_shown_at_top_level() -> None:
    nodes = [*_nodes(), _node("P3", "P1", "1")]
    roots, strays = playlist_tree.build_tree(nodes)
    assert [s["ID"] for s in strays] == ["P3"]
    assert "P3" not in _shown(roots)


def test_deep_tree_and_long_ring_do_not_recurse() -> None:
    n = 3000
    chain = [_node("0")] + [_node(str(i), str(i - 1)) for i in range(1, n)]
    roots, strays = playlist_tree.build_tree(chain)
    assert (len(roots), strays) == (1, [])
    assert len(playlist_tree.descendants(chain, "0")) == n
    chain[0]["ParentID"] = str(n - 1)
    roots, strays = _in_time(lambda: playlist_tree.build_tree(chain))
    assert roots == [] and [s["ID"] for s in strays] == ["0"]
    assert len(playlist_tree.descendants(chain, "7")) == n - 7  # 0..6 are shown above it


# --- both backends -----------------------------------------------------------------


class _FakeRbox:
    """The part of rbox the tree code uses. Like the real one it accepts a ring."""

    def __init__(self, nodes: list[Node]) -> None:
        attr = {"0": 1, "1": 0, "4": 4}
        self.writes = 0
        self.rows = {
            n["ID"]: SimpleNamespace(
                id=n["ID"],
                name=n["Name"],
                parent_id="root" if n["ParentID"] == "ROOT" else n["ParentID"],
                attribute=attr[n["Type"]],
                seq=n["Seq"],
            )
            for n in nodes
        }

    def get_playlists(self) -> list[SimpleNamespace]:
        return list(self.rows.values())

    def get_playlist_children(self, parent: str) -> list[SimpleNamespace]:
        return [r for r in self.rows.values() if r.parent_id == parent]

    def move_playlist(self, pid: str, seq: int | None = None, parent_id: str | None = None) -> None:
        """Appends under a new parent; a seq shifts the rows between old and new by one."""
        assert pid in self.rows, "the real rbox panics here and ends the process"
        self.writes += 1
        row = self.rows[pid]
        if parent_id is not None:
            row.parent_id = parent_id
            others = [r for r in self.get_playlist_children(parent_id) if r is not row]
            row.seq = max((r.seq for r in others), default=0) + 1
        if seq is not None:
            for r in self.get_playlist_children(row.parent_id):
                if row.seq < r.seq <= seq:
                    r.seq -= 1
                elif seq <= r.seq < row.seq:
                    r.seq += 1
            row.seq = seq

    def delete_playlist(self, pid: str) -> None:
        self.writes += 1
        todo = [pid]
        while todo:
            cur = todo.pop()
            if self.rows.pop(cur, None) is not None:
                todo += [r.id for r in self.get_playlist_children(cur)]


def _live(nodes: list[Node], monkeypatch: pytest.MonkeyPatch) -> Any:
    pytest.importorskip("rbox", reason="rbox not installed on this platform")
    from app.live_database import LiveRekordboxDB

    handle = _FakeRbox(nodes)
    monkeypatch.setattr(LiveRekordboxDB, "db", property(lambda self: handle))
    db = LiveRekordboxDB("does-not-exist.db")
    db._refresh_playlist_nodes()
    db.tracks = {"t1": {"ID": "t1"}, "t2": {"ID": "t2"}}
    db.playlists_tracks["P2"] = ["t1", "t2"]
    db.playlists_tracks["P1"] = ["t1"]
    return db


def _xml(nodes: list[Node], monkeypatch: pytest.MonkeyPatch) -> RekordboxXMLDB:
    db = RekordboxXMLDB.__new__(RekordboxXMLDB)
    db.playlists = [dict(n) for n in nodes]
    db.playlists_tracks = {"P2": [{"id": "t1"}, {"id": "t2"}], "P1": [{"id": "t1"}]}
    monkeypatch.setattr(RekordboxXMLDB, "_mark_dirty", lambda self: None)
    return db


Backend = Callable[[list[Node]], Any]


@pytest.fixture(params=[_live, _xml], ids=["live", "xml"])
def backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Backend:
    return lambda nodes: request.param(nodes, monkeypatch)


def _parents(db: Any) -> dict[str, str]:
    return {p["ID"]: p["ParentID"] for p in db.playlists}


@pytest.mark.parametrize(
    ("pid", "target", "position"),
    [
        ("ZA", "ZA", "inside"),
        ("ZA", "ZB", "inside"),  # direct
        ("ZA", "ZC", "inside"),  # over two levels
        ("ZA", "ZB", "before"),  # next to its own child = inside itself
        ("ZA", "ZB", "after"),
        ("ZA", "P2", "after"),
        ("F", "P1", "inside"),  # parent is a playlist
        ("P2", "P1", "inside"),
        ("P1", "S", "inside"),  # parent is a smart list
        ("P1", "gone", "inside"),
        ("gone", "F", "inside"),  # deleted elsewhere: the real rbox panics on it
        ("gone", "F", "after"),
        ("gone", "ROOT", "inside"),
    ],
)
def test_bad_move_is_refused_and_writes_nothing(
    backend: Backend, pid: str, target: str, position: str
) -> None:
    db = backend(_nodes())
    before = _parents(db)
    assert db.move_playlist(pid, target, target_id=target, position=position) is False
    assert _parents(db) == before
    assert getattr(getattr(db, "db", None), "writes", 0) == 0
    assert len(_shown(db.get_playlist_tree())) == 7


def test_bad_move_by_parent_id_alone_is_refused(backend: Backend) -> None:
    db = backend(_nodes())
    assert db.move_playlist("ZA", "ZC") is False
    assert db.move_playlist("F", "P1") is False


@pytest.mark.parametrize(
    ("pid", "target", "position", "parent", "siblings"),
    [
        ("ZA", "F", "inside", "F", ["ZA"]),
        ("ZC", "ZA", "inside", "ZA", ["ZB", "ZC"]),  # up to the grandparent, at its end
        ("ZB", "ZA", "after", "ROOT", ["ZA", "ZB", "F", "P1", "S"]),
        ("P1", "P2", "after", "ZC", ["P2", "P1"]),
        ("P1", "P2", "before", "ZC", ["P1", "P2"]),
        ("P2", "ROOT", "inside", "ROOT", ["ZA", "F", "P1", "S", "P2"]),
        ("S", "F", "inside", "F", ["S"]),
        ("S", "ZA", "after", "ROOT", ["ZA", "S", "F", "P1"]),  # same parent, up
        ("S", "ZA", "before", "ROOT", ["S", "ZA", "F", "P1"]),
        ("ZA", "P1", "after", "ROOT", ["F", "P1", "ZA", "S"]),  # same parent, down
        ("ZA", "P1", "before", "ROOT", ["F", "ZA", "P1", "S"]),
        ("P1", "ROOT", "inside", "ROOT", ["ZA", "F", "P1", "S"]),  # is there already
    ],
)
def test_good_move_still_works(
    backend: Backend, pid: str, target: str, position: str, parent: str, siblings: list[str]
) -> None:
    db = backend(_nodes())
    assert db.move_playlist(pid, None, target_id=target, position=position) is True
    assert _parents(db)[pid] == parent
    tree = db.get_playlist_tree()
    assert sorted(_shown(tree)) == sorted(n["ID"] for n in _nodes())
    assert _children(tree, parent) == siblings


def _children(tree: list[Node], parent: str) -> list[str]:
    """Ids directly below ``parent``, in the order shown."""
    stack = [{"ID": "ROOT", "Children": tree}]
    while stack:
        node = stack.pop()
        if node["ID"] == parent:
            return [c["ID"] for c in node["Children"]]
        stack.extend(node["Children"])
    raise AssertionError(f"{parent} is not in the tree")


def _ring() -> list[Node]:
    nodes = _nodes()
    nodes[0]["ParentID"] = "ZC"  # ZA > ZB > ZC > ZA
    return nodes


def test_broken_library_shows_every_node_once_and_can_be_repaired(backend: Backend) -> None:
    db = backend(_ring())
    tree = _in_time(db.get_playlist_tree)
    assert sorted(_shown(tree)) == sorted(n["ID"] for n in _nodes())
    assert "ZA" in [n["ID"] for n in tree]  # top level, so it can be dragged

    assert db.move_playlist("ZA", "ROOT", target_id="ROOT", position="inside") is True
    assert playlist_tree.build_tree(db.playlists)[1] == []


def test_drop_next_to_a_stray_goes_to_the_level_it_is_shown_on(backend: Backend) -> None:
    db = backend(_ring())
    assert db.move_playlist("P1", "ROOT", target_id="ZA", position="after") is True
    assert _parents(db)["P1"] == "ROOT"


def test_deleting_a_folder_clears_everything_below_it(backend: Backend) -> None:
    db = backend(_nodes())
    assert db.delete_playlist("ZA") is True
    assert sorted(_parents(db)) == ["F", "P1", "S"]
    assert "P2" not in db.playlists_tracks
    assert "P1" in db.playlists_tracks


def test_deleting_in_a_ring_takes_only_what_is_shown_below(backend: Backend) -> None:
    db = backend([*_ring(), _node("P9", "ZA", "1", seq=2)])
    assert _children(db.get_playlist_tree(), "ZA") == ["ZB", "P9"]  # ZB is shown below ZA
    assert _in_time(lambda: db.delete_playlist("ZB")) is True
    assert sorted(_parents(db)) == ["F", "P1", "P9", "S", "ZA"]
    assert _parents(db)["ZA"] == "ROOT"  # the ring is gone, not only hidden


def test_deleting_the_top_of_a_ring_ends(backend: Backend) -> None:
    db = backend(_ring())
    assert _in_time(lambda: db.delete_playlist("ZA")) is True
    assert sorted(_parents(db)) == ["F", "P1", "S"]


def test_live_move_sees_a_playlist_deleted_outside_the_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _live(_nodes(), monkeypatch)
    del db.db.rows["P1"]  # still in db.playlists
    assert db.move_playlist("P1", "F", target_id="F", position="inside") is False
    assert "P1" not in _shown(db.get_playlist_tree())


def test_live_tracks_of_a_folder_in_a_ring_return(monkeypatch: pytest.MonkeyPatch) -> None:
    db = _live(_ring(), monkeypatch)
    for pid in ("ZA", "ZB", "ZC"):
        assert [t["ID"] for t in _in_time(lambda p=pid: db.get_playlist_tracks(p))] == ["t1", "t2"]


def test_live_generic_root_is_still_unwrapped_next_to_strays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nodes = [_node("root1"), _node("A", "root1"), _node("X", "Y"), _node("Y", "X")]
    nodes[0]["Name"] = "Playlists"
    db = _live(nodes, monkeypatch)
    assert [n["ID"] for n in db.get_playlist_tree()] == ["A", "X"]
