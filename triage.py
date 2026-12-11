"""Support-ticket triage agent, replayed in two versions.

  naive  the first version: whole knowledge base in every prompt, leading-wildcard customer
         lookup, model output trusted to match the schema.
  fixed  retrieve three articles first, indexed lookup, schema check with one repair call.

Each ticket is one Sentry trace: a root span named after the ticket, child spans for the two
model calls and three tool calls. Sentry's OpenAI integration adds model name and token usage
to the model spans; the root span carries the per-ticket totals.
"""
import argparse, json, os, statistics, sys, time
import sentry_sdk

import llm as model
import tools

TICKETS = json.load(open("data/tickets.json"))
KB = tools.kb_articles()

CATEGORIES = {"account", "sso", "sync", "api", "billing", "data", "security", "performance",
              "mobile", "notifications", "permissions"}
PRIORITIES = {"p1", "p2", "p3", "p4"}

CLASSIFY_SYSTEM = (
    "You are a support triage assistant for a B2B SaaS product. Read the ticket and return ONLY a JSON object "
    'with keys: "category" (one of account, sso, sync, api, billing, data, security, performance, mobile, '
    'notifications, permissions), "priority" (one of p1, p2, p3, p4), "needs_human" (true or false), '
    '"reason" (one sentence).')
REPLY_SYSTEM = (
    "You are a support agent for a B2B SaaS product. Using only the knowledge base excerpts provided, write a short "
    "reply: what is likely happening, the next step, and what to send if it does not work. Three short paragraphs "
    "at most. Do not invent product features.")

def kb_block(articles):
    return "\n\n".join(f"[{a['id']}] {a['title']}\n{a['body']}" for a in articles)

def classify(ticket, articles, mode):
    user = (f"Knowledge base:\n{kb_block(KB)}\n\n" if mode == "naive" else f"Relevant articles:\n{kb_block(articles)}\n\n")
    user += f"Ticket {ticket['id']}:\nSubject: {ticket['subject']}\n{ticket['body']}"
    text, u, ms, thr = model.chat(model.MODEL_SMALL, CLASSIFY_SYSTEM, user, max_tokens=400)
    usage = {"in": u.prompt_tokens, "out": u.completion_tokens, "ms": ms, "throttle_ms": thr, "calls": 1}
    parse = model.parse_strict if mode == "naive" else model.parse_tolerant
    try:
        data = parse(text)
    except Exception as e:
        sentry_sdk.capture_exception(e)          # a parse failure is a real error, keep the event
        data = None
    ok = isinstance(data, dict) and data.get("category") in CATEGORIES and data.get("priority") in PRIORITIES
    if ok:
        return data, usage, 0
    if mode == "naive":
        # the original retry: same prompt, same model, no instruction about what was wrong
        text2, u2, ms2, thr2 = model.chat(model.MODEL_SMALL, CLASSIFY_SYSTEM, user, max_tokens=400)
        usage["in"] += u2.prompt_tokens; usage["out"] += u2.completion_tokens
        usage["ms"] += ms2; usage["throttle_ms"] += thr2; usage["calls"] += 1
        try:
            data = model.parse_strict(text2)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            data = None
        if isinstance(data, dict) and data.get("category") in CATEGORIES and data.get("priority") in PRIORITIES:
            return data, usage, 1
        sentry_sdk.capture_message(f"triage fell back to defaults for {ticket['id']}", level="warning")
        return {"category": "account", "priority": "p3", "needs_human": True,
                "reason": "classification failed, routed to a human"}, usage, 2
    # fixed: one repair call that says exactly what was wrong
    bad = json.dumps(data)[:300] if isinstance(data, dict) else str(text)[:300]
    text2, u2, ms2, thr2 = model.chat(model.MODEL_SMALL, CLASSIFY_SYSTEM,
        user + f"\n\nYour previous answer was rejected: {bad}\n"
               f"category must be one of {sorted(CATEGORIES)}; priority must be one of p1, p2, p3, p4. "
               "Return only the JSON object.", max_tokens=400)
    usage["in"] += u2.prompt_tokens; usage["out"] += u2.completion_tokens
    usage["ms"] += ms2; usage["throttle_ms"] += thr2; usage["calls"] += 1
    try:
        data = model.parse_tolerant(text2)
    except Exception as e:
        sentry_sdk.capture_exception(e)
        data = None
    if isinstance(data, dict) and data.get("category") in CATEGORIES and data.get("priority") in PRIORITIES:
        return data, usage, 1
    sentry_sdk.capture_message(f"triage still invalid after repair for {ticket['id']}", level="error")
    return {"category": "account", "priority": "p3", "needs_human": True,
            "reason": "classification failed after repair, routed to a human"}, usage, 2

def draft_reply(ticket, articles, customer, triage):
    user = (f"Customer: {customer}\nTriage: {json.dumps(triage)}\n\nKnowledge base:\n{kb_block(articles)}\n\n"
            f"Ticket: {ticket['subject']}\n{ticket['body']}")
    text, u, ms, thr = model.chat(model.MODEL_LARGE, REPLY_SYSTEM, user, max_tokens=350)
    return text, {"in": u.prompt_tokens, "out": u.completion_tokens, "ms": ms, "throttle_ms": thr, "calls": 1}

def handle(ticket, mode):
    with sentry_sdk.start_span(name=f"triage {ticket['id']}",
        attributes={"agent.mode": mode, "ticket.id": ticket["id"],
                    "ticket.subject": ticket["subject"][:80]}) as span:
        sentry_sdk.set_tag("agent.mode", mode)
        sentry_sdk.ai.set_conversation_id(ticket["id"])
        t0 = time.perf_counter()
        limit = None if mode == "naive" else 3
        hits = tools.search_kb(ticket["subject"] + " " + ticket["body"], limit)
        articles = KB if mode == "naive" else hits
        cust = tools.lookup_customer(ticket["customer_email"], naive=(mode == "naive"))
        cust_txt = (f"row={cust}" if mode == "naive"
                    else f"{cust['name']}, {cust['plan']} plan, region {cust['region']}")
        triage, u1, retries = classify(ticket, articles, mode)
        sla = tools.sla_for(triage.get("priority", "p3"))
        reply, u2 = draft_reply(ticket, articles, cust_txt, triage)
        ms = (time.perf_counter() - t0) * 1000
        tin, tout = u1["in"] + u2["in"], u1["out"] + u2["out"]
        model_ms = u1["ms"] + u2["ms"]
        throttle_ms = u1["throttle_ms"] + u2["throttle_ms"]
        cost = (u1["in"] * model.PRICES[model.MODEL_SMALL][0] + u1["out"] * model.PRICES[model.MODEL_SMALL][1]
                + u2["in"] * model.PRICES[model.MODEL_LARGE][0] + u2["out"] * model.PRICES[model.MODEL_LARGE][1]) / 1e6
        for k, v in [("agent.ticket_ms", round(ms, 1)), ("agent.model_ms", round(model_ms, 1)),
                     ("agent.throttle_ms", round(throttle_ms, 1)), ("agent.tokens_in", tin),
                     ("agent.tokens_out", tout), ("agent.cost_usd", round(cost, 6)),
                     ("agent.retries", retries), ("agent.kb_articles", len(articles)),
                     ("agent.priority", triage.get("priority"))]:
            span.set_attribute(k, v)
        return {"id": ticket["id"], "category": triage.get("category"), "priority": triage.get("priority"),
                "needs_human": triage.get("needs_human"), "retries": retries, "valid": triage.get("priority") in PRIORITIES,
                "ms": round(ms, 1), "model_ms": round(model_ms, 1), "throttle_ms": round(throttle_ms, 1),
                "tokens_in": tin, "tokens_out": tout, "cost_usd": round(cost, 6),
                "sla_owner": sla["owner"], "kb_articles": len(articles),
                "reply_chars": len(reply), "reply": reply}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["naive", "fixed"], required=True)
    ap.add_argument("--limit", type=int, default=len(TICKETS))
    ap.add_argument("--out", default=None)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--jsonl", default=None, help="append one JSON line per finished ticket")
    args = ap.parse_args()

    env = dict(l.split("=", 1) for l in open(".env").read().strip().splitlines())
    os.environ["GROQ_API_KEY"] = env["GROQ_API_KEY"]
    sentry_sdk.init(dsn=env["SENTRY_DSN"], traces_sample_rate=1.0, environment=args.mode,
                    release="triage-agent@0.1.0",
                    data_collection={"gen_ai": {"inputs": True, "outputs": True}})
    sentry_sdk.set_tag("agent.mode", args.mode)

    results = []
    for t in TICKETS[args.offset: args.offset + args.limit]:
        try:
            r = handle(t, args.mode)
            results.append(r)
            if args.jsonl:
                with open(args.jsonl, "a") as fh:
                    fh.write(json.dumps(r) + "\n")
            print(f"{t['id']} {r['priority']} valid={r['valid']} {r['ms']}ms model={r['model_ms']}ms "
                  f"in={r['tokens_in']} retries={r['retries']}", flush=True)
        except Exception as e:
            sentry_sdk.capture_exception(e)
            print(f"{t['id']} ERROR {e}", flush=True)
    sentry_sdk.flush(timeout=20)
    if not results:
        print("no results"); return
    ms = sorted(r["ms"] for r in results)
    summary = {"mode": args.mode, "tickets": len(results),
               "p50_ticket_ms": round(statistics.median(ms), 1),
               "p95_ticket_ms": round(ms[min(len(ms) - 1, int(len(ms) * 0.95))], 1),
               "p50_model_ms": round(statistics.median([r["model_ms"] for r in results]), 1),
               "mean_tokens_in": round(statistics.mean([r["tokens_in"] for r in results])),
               "mean_tokens_out": round(statistics.mean([r["tokens_out"] for r in results])),
               "total_tokens": sum(r["tokens_in"] + r["tokens_out"] for r in results),
               "total_cost_usd": round(sum(r["cost_usd"] for r in results), 6),
               "retry_tickets": sum(1 for r in results if r["retries"] > 0),
               "invalid_priority_tickets": sum(1 for r in results if r["priority"] not in PRIORITIES),
               "results": results}
    path = args.out or f"runs/{args.mode}.json"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(summary, open(path, "w"), indent=1)
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=1))

if __name__ == "__main__":
    main()
