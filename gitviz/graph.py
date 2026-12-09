"""Lane assignment for the commit graph (pure Python, no Qt)."""
from __future__ import annotations

from dataclasses import dataclass, field

from .gitcore import Commit

# (lane_from, y_from, lane_to, y_to, color_index); y: 0 = row top, 0.5 = dot, 1 = row bottom
Edge = tuple[int, float, int, float, int]


@dataclass
class GraphRow:
    col: int
    color: int
    edges: list[Edge] = field(default_factory=list)


def layout(commits: list[Commit]) -> tuple[list[GraphRow], int]:
    """Return one GraphRow per commit and the maximum number of lanes used."""
    lanes: list[tuple[str, int] | None] = []
    next_color = 0
    rows: list[GraphRow] = []
    max_lanes = 1

    def free_slot() -> int:
        for i, lane in enumerate(lanes):
            if lane is None:
                return i
        lanes.append(None)
        return len(lanes) - 1

    for c in commits:
        matches = [i for i, lane in enumerate(lanes) if lane and lane[0] == c.hash]
        if matches:
            col = matches[0]
            color = lanes[col][1]  # type: ignore[index]
        else:
            col = free_slot()
            color = next_color
            next_color += 1

        edges: list[Edge] = []
        for i, lane in enumerate(lanes):
            if lane is None:
                continue
            if lane[0] == c.hash:
                edges.append((i, 0, col, 0.5, lane[1]))
            else:
                edges.append((i, 0, i, 1, lane[1]))

        for i in matches:
            lanes[i] = None
        lanes[col] = None

        for k, p in enumerate(c.parents):
            existing = next((i for i, lane in enumerate(lanes) if lane and lane[0] == p), None)
            if existing is not None:
                edges.append((col, 0.5, existing, 1, lanes[existing][1]))  # type: ignore[index]
                continue
            if k == 0:
                slot, pcolor = col, color
            else:
                slot, pcolor = free_slot(), next_color
                next_color += 1
            lanes[slot] = (p, pcolor)
            edges.append((col, 0.5, slot, 1, pcolor))

        while lanes and lanes[-1] is None:
            lanes.pop()

        used = max([col + 1] + [max(e[0], e[2]) + 1 for e in edges])
        max_lanes = max(max_lanes, used)
        rows.append(GraphRow(col=col, color=color, edges=edges))

    return rows, max_lanes
