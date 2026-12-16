"""Bounded traversal of the relation graph."""
from __future__ import annotations


def neighbourhood(svc, start: str, depth: int = 2, limit: int = 200) -> dict:
    depth, limit = max(1, min(depth, 4)), max(1, min(limit, 500))
    edges = svc.db.all(
        "WITH RECURSIVE walk(node,d,path) AS (SELECT ?,0,'|'||?||'|' UNION ALL "
        " SELECT CASE WHEN r.src=w.node THEN r.dst ELSE r.src END, w.d+1, "
        "        w.path||CASE WHEN r.src=w.node THEN r.dst ELSE r.src END||'|' "
        " FROM walk w JOIN relations r ON (r.src=w.node OR r.dst=w.node) "
        " WHERE w.d<? AND instr(w.path,'|'||CASE WHEN r.src=w.node THEN r.dst ELSE r.src END||'|')=0 LIMIT 2000) "
        "SELECT DISTINCT r.src,r.rel,r.dst,r.observed_at,r.valid_as_of FROM walk w JOIN relations r "
        "ON r.src=w.node OR r.dst=w.node WHERE w.d<? LIMIT ?", (start, start, depth, depth, limit))
    ids = {e["src"] for e in edges} | {e["dst"] for e in edges}
    nodes = []
    for node in sorted(ids):
        if node.startswith("clm_"):
            row = svc.db.one("SELECT proposition AS label,status FROM claims WHERE id=?", (node,))
            nodes.append({"id": node, "type": "claim", **(row or {"label": node})})
        elif node.startswith("src_"):
            row = svc.db.one("SELECT title AS label FROM sources WHERE id=?", (node,))
            nodes.append({"id": node, "type": "source", **(row or {"label": node})})
        else:
            nodes.append({"id": node, "type": "other", "label": node})
    return {"nodes": nodes, "edges": edges, "truncated": len(edges) >= limit}
