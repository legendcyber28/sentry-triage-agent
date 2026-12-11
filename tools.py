"""Local tools: customer lookup, knowledge base search, SLA policy."""
import json, sqlite3, time
import sentry_sdk

DB = "data/support.sqlite"
_KB = None
def kb_articles():
    global _KB
    if _KB is None:
        _KB = json.load(open("data/kb.json"))
    return _KB
SLA = {
    "p1": {"first_response_minutes": 15, "owner": "on-call"},
    "p2": {"first_response_minutes": 60, "owner": "support-pod"},
    "p3": {"first_response_minutes": 480, "owner": "support-queue"},
    "p4": {"first_response_minutes": 1440, "owner": "support-queue"},
}

def lookup_customer(email, naive):
    """naive: leading-wildcard LIKE, SELECT * (cannot use the email index).
    fixed: exact match on the indexed column, only the three columns the prompt needs."""
    with sentry_sdk.start_span(name="lookup_customer",
        attributes={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup_customer",
                    "db.query_style": "leading_wildcard_like" if naive else "indexed_exact"}) as span:
        con = sqlite3.connect(DB)
        t0 = time.perf_counter()
        if naive:
            row = con.execute("SELECT * FROM customers WHERE email LIKE '%' || ? || '%'", (email,)).fetchone()
            out = {"found": bool(row), "name": row[1] if row else None, "plan": row[2] if row else "unknown",
                   "region": row[4] if row else "unknown", "columns": len(row) if row else 0}
        else:
            row = con.execute("SELECT name, plan, region FROM customers WHERE email = ?", (email,)).fetchone()
            out = {"found": bool(row), "name": row[0] if row else None, "plan": row[1] if row else "unknown",
                   "region": row[2] if row else "unknown", "columns": 3 if row else 0}
        con.close()
        span.set_attribute("db.duration_ms", round((time.perf_counter() - t0) * 1000, 2))
        span.set_attribute("db.rows_scanned_estimate", 200040 if naive else 1)
        return out

def _score(query, article):
    words = {w for w in query.lower().split() if len(w) > 3}
    text = (article["title"] + " " + article["body"] + " " + article["tag"]).lower()
    return sum(1 for w in words if w in text)

def search_kb(query, limit):
    """Keyword search over the KB. limit=None returns every match."""
    with sentry_sdk.start_span(name="search_kb",
        attributes={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "search_kb",
                    "kb.limit": limit or -1}) as span:
        scored = sorted(((_score(query, a), a) for a in kb_articles()), key=lambda x: -x[0])
        hits = [a for s, a in scored if s > 0]
        span.set_attribute("kb.matches", len(hits))
        if limit is not None:
            hits = hits[:limit]
        span.set_attribute("kb.returned", len(hits))
        return hits

def sla_for(priority):
    with sentry_sdk.start_span(name="sla_lookup",
        attributes={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "sla_lookup"}) as span:
        row = SLA.get(priority, SLA["p3"])
        span.set_attribute("sla.owner", row["owner"])
        span.set_attribute("sla.priority_resolved", priority if priority in SLA else "p3 (defaulted)")
        return row
