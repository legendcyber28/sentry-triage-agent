"""Model calls.

Every call goes through the OpenAI SDK pointed at Groq's OpenAI-compatible endpoint, so
Sentry's OpenAI integration records it as a gen_ai span with model name and token usage
automatically. The only thing added by hand is the free-tier pacing: Groq gives this
account 8,000 tokens per minute per model, so the client waits when a prompt would go
over the budget. That wait is tracked separately from model time.
"""
import json, os, re, threading, time
from openai import OpenAI, RateLimitError

MODEL_SMALL = "openai/gpt-oss-20b"   # $0.17 in / $0.36 out per 1M tokens
MODEL_LARGE = "openai/gpt-oss-120b"  # $0.33 in / $0.71 out per 1M tokens
PRICES = {MODEL_SMALL: (0.17, 0.36), MODEL_LARGE: (0.33, 0.71)}

TPM_BUDGET = 7500          # stay just under the 8,000 TPM free-tier ceiling
_window = {}               # model -> [window_start_ts, tokens_used]
_lock = threading.Lock()

_client = None
def client():
    global _client
    if _client is None:
        _client = OpenAI(api_key=os.environ["GROQ_API_KEY"],
                         base_url="https://api.groq.com/openai/v1", max_retries=0)
    return _client

def _pace(model, approx_tokens):
    """Sleep until this call fits inside the per-model per-minute token budget."""
    waited = 0.0
    while True:
        with _lock:
            now = time.time()
            w = _window.setdefault(model, [now, 0])
            if now - w[0] >= 60:
                w[0], w[1] = now, 0
            if w[1] == 0 or w[1] + approx_tokens <= TPM_BUDGET:
                # an empty window lets one oversized prompt through; the next one waits
                w[1] += approx_tokens
                return waited
            sleep_for = 60 - (now - w[0]) + 0.5
        time.sleep(min(sleep_for, 5)); waited += min(sleep_for, 5)

def chat(model, system, user, max_tokens=400, temperature=0.0):
    """Returns (text, usage, model_ms, throttle_ms)."""
    approx = len(system.split()) + len(user.split()) + max_tokens
    throttle_ms = _pace(model, int(approx * 1.4)) * 1000
    t0 = time.perf_counter()
    try:
        r = client().chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens, temperature=temperature)
    except RateLimitError:
        time.sleep(12)
        t0 = time.perf_counter()
        r = client().chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens, temperature=temperature)
    ms = (time.perf_counter() - t0) * 1000
    return r.choices[0].message.content or "", r.usage, ms, throttle_ms

FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)

def parse_strict(text):
    """What the first version did: trust the model to return bare JSON."""
    return json.loads(text)

def parse_tolerant(text):
    """Strip code fences, take the outermost object, drop trailing commas."""
    m = FENCE.search(text)
    body = (m.group(1) if m else text).strip()
    s, e = body.find("{"), body.rfind("}")
    if s != -1 and e != -1:
        body = body[s:e + 1]
    return json.loads(re.sub(r",\s*([}\]])", r"\1", body))
