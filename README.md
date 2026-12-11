# Support-ticket triage agent, measured with Sentry Agent Tracing

A small tool-calling agent that triages support tickets: it retrieves knowledge base articles,
looks the customer up, classifies priority, and drafts a reply. Two model calls and three tool
calls per ticket, against Groq's `gpt-oss-20b` and `gpt-oss-120b` on the free tier.

The point of the repo is not the agent. It is what Sentry's traces showed when I ran the first
version and then the fixed one on the same tickets.

## What the traces found

**1. Every prompt carried the whole knowledge base.** The first version pasted all 40 KB
articles into both model calls "so the model has all the context". Sentry's `gen_ai` spans
showed the input token count per call, and the root span's per-ticket totals made it obvious:
a mean of **6,070 input tokens per ticket**. Retrieving the top 3 articles first brought that to
**882 input tokens per ticket** - 6.1x fewer - with no drop in answer quality.

| per ticket | first version | fixed version |
| --- | --- | --- |
| mean input tokens | 6,070 | 882 |
| mean output tokens | 654 | 488 |
| mean cost at Groq's published rates | $0.00181 | $0.00049 |
| p50 model time | 1,534 ms | 1,220 ms |

Cost is what Groq charges per million tokens ($0.17/$0.36 for 20b, $0.33/$0.71 for 120b); this
account runs on the free tier, so nothing was actually billed.

**2. The free tier turned that into wall-clock time.** Groq's free tier allows 8,000 tokens per
minute per model. A single whole-KB prompt is 8,254 tokens, so one ticket could not fit inside a
minute of quota. Ticket T-1002 spent **59.9 seconds waiting on the rate limiter** for 2.4 seconds
of model time. The trace makes the split obvious: `agent.throttle_ms` against `agent.model_ms`.
That is the cost of the prompt showing up as latency, not just as tokens.

**3. A parse failure silently mis-triaged a ticket.** The first version asked for JSON, called
`json.loads` on whatever came back, and retried once with the identical prompt if it failed.
On T-1002 - an SSO loop that locked a whole team out - both answers were unparseable, so the
fallback assigned `p3` and the `support-queue` SLA: a 480-minute first response for what the
fixed version classifies as `p1`, owner `on-call`, 15 minutes. Nothing logged a warning; the
ticket just quietly sat in the wrong queue. The fix validates the category and priority against
the allowed values and, when they do not match, sends one repair call that names the allowed
values. The failure rate went to zero on the same tickets.

## Run it

```bash
git clone https://github.com/legendcyber28/sentry-triage-agent
cd sentry-triage-agent
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python gen_data.py                    # builds data/: 40 KB articles, 40 tickets, 200k customers
cp .env.example .env                  # add a free Groq key and your Sentry DSN
python demo.py                        # three tickets through the fixed agent, about 15 seconds
```

`demo.py` prints per-ticket priority, SLA owner, latency, tokens, cost and retries, and sends
real traces to whatever DSN is in `.env`. `python demo.py --mode naive` runs the first version
if you want to see the difference yourself.

To replay the full measurement:

```bash
python triage.py --mode naive --limit 5 --jsonl runs/naive.jsonl
python triage.py --mode fixed --limit 5 --jsonl runs/fixed.jsonl
```

## How the tracing works

- `sentry_sdk.init(..., traces_sample_rate=1.0, data_collection={"gen_ai": {"inputs": True, "outputs": True}})`
- Each ticket opens a root span (`triage T-1002`) that carries the per-ticket totals as attributes:
  `agent.ticket_ms`, `agent.model_ms`, `agent.throttle_ms`, `agent.tokens_in`, `agent.tokens_out`,
  `agent.cost_usd`, `agent.retries`, `agent.kb_articles`, `agent.priority`.
- Each tool call is its own child span with `gen_ai.operation.name=execute_tool` and
  `gen_ai.tool.name`, plus tool-specific attributes (`kb.returned`, `db.query_style`,
  `db.duration_ms`, `sla.owner`).
- The two model calls are instrumented automatically by Sentry's OpenAI integration, since both
  go through the OpenAI SDK pointed at Groq's OpenAI-compatible endpoint.
- `sentry_sdk.ai.set_conversation_id(ticket_id)` groups a ticket's spans.
- Parse failures are captured as real Sentry error events, not swallowed.

## Tests

```bash
python -m unittest test_agent -v
```

19 tests, no network: the model is replaced with a scripted fake. They cover the SLA mapping, the JSON
parsers and the repair path, the three tools, the token/cost accounting, the prompt size difference,
and the T-1002 regression in both directions - one test reproduces the old silent misroute, another
proves the fixed version lands on p1 / on-call / 15 minutes.

## Files

- `triage.py` - the agent loop, both versions, `--mode naive|fixed`
- `llm.py` - model calls, free-tier token pacing, JSON parsing
- `tools.py` - `search_kb`, `lookup_customer`, `sla_lookup`
- `gen_data.py` - deterministic synthetic data (seed 7): 40 KB articles, 40 tickets, 200,000 customers
- `demo.py` - three-ticket demo for the two-minute check
- `test_agent.py` - the test suite

The data is synthetic. No customer data was used.
