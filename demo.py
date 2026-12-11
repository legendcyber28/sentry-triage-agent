"""Two-minute demo: run three tickets through the fixed agent and print what it did.

    python demo.py            # three tickets
    python demo.py --mode naive   # the slow, expensive version, for comparison

Needs .env with GROQ_API_KEY and SENTRY_DSN (see README).
"""
import argparse, json, os, statistics
import sentry_sdk
import llm as model
import triage as run

ap = argparse.ArgumentParser()
ap.add_argument("--mode", choices=["naive", "fixed"], default="fixed")
ap.add_argument("--tickets", type=int, default=3)
args = ap.parse_args()

env = dict(l.split("=", 1) for l in open(".env").read().strip().splitlines())
os.environ["GROQ_API_KEY"] = env["GROQ_API_KEY"]
sentry_sdk.init(dsn=env["SENTRY_DSN"], traces_sample_rate=1.0, environment=f"demo-{args.mode}",
                release="triage-agent@0.1.0", data_collection={"gen_ai": {"inputs": True, "outputs": True}})

rows = []
for t in run.TICKETS[: args.tickets]:
    r = run.handle(t, args.mode)
    rows.append(r)
    print(f"\n{r['id']}  priority={r['priority']}  owner={r['sla_owner']}  {r['ms']:.0f} ms  "
          f"in={r['tokens_in']} out={r['tokens_out']}  ${r['cost_usd']:.5f}  retries={r['retries']}")
    print("  " + r["reply"].strip().replace("\n", "\n  ")[:500])
sentry_sdk.flush(timeout=20)
print(f"\n{len(rows)} tickets: p50 {statistics.median([r['ms'] for r in rows]):.0f} ms, "
      f"mean {statistics.mean([r['tokens_in'] for r in rows]):.0f} input tokens, "
      f"total ${sum(r['cost_usd'] for r in rows):.5f}")
