#!/usr/bin/env python3
"""Live tool-selection bench: ScaleDown Toolcall vs a general model.

40 synthetic requests against the same 8 tools, in five categories:
straightforward (16), distractor/negation (8), messy extraction (8),
no-tool-needed (4), and parallel two-action requests (4). Ground truth
is the exact set of (tool, arguments) calls. Both models get identical
messages and tool schemas through OpenRouter.

Models: scaledown/toolcall:free (constrained decoding, returns only a
tool call) and meta/muse-ember-1.1:free (general model, reasoning
effort low). Tokens and latency are measured. Cost is modeled at list
prices checked Dec 15, 2026: Toolcall $0.05 per 1M input tokens, output
free; Ember 1.1 $0.10/$0.50 per 1M in/out. The run itself used free
endpoints and cost $0. All names, orders, and addresses are fictional.

Auth: set OPENROUTER_API_KEY to run it yourself. Inside Perceptron's
own environment the vault surrogate helper is used instead; no key is
stored in this repo.

Run: OPENROUTER_API_KEY=... python3 bench_toolcall.py
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

MODELS = ["scaledown/toolcall:free", "meta/muse-ember-1.1:free"]
PRICES = {  # USD per token at list price
    "scaledown/toolcall:free": (0.05e-6, 0.0),
    "meta/muse-ember-1.1:free": (0.10e-6, 0.50e-6),
}


def tool(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props,
                       "required": required}}}


S = {"type": "string"}
TOOLS = [
    tool("book_flight", "Book a flight to a destination on a date",
         {"destination": S, "date": S, "passengers": {"type": "integer"}},
         ["destination", "date"]),
    tool("get_weather", "Get the weather forecast for a city",
         {"city": S, "unit": {"type": "string",
                              "enum": ["celsius", "fahrenheit"]}},
         ["city"]),
    tool("send_email", "Send an email to a recipient",
         {"to": S, "subject": S}, ["to", "subject"]),
    tool("create_calendar_event", "Create a calendar event",
         {"title": S, "date": S, "time": S}, ["title", "date"]),
    tool("search_orders", "Look up the status of an order",
         {"order_id": S}, ["order_id"]),
    tool("refund_order", "Refund an order",
         {"order_id": S, "amount": {"type": "number"}}, ["order_id"]),
    tool("update_address", "Update a customer's address",
         {"customer_id": S, "city": S, "zip": S},
         ["customer_id", "city", "zip"]),
    tool("schedule_meeting", "Schedule a meeting with a person",
         {"person": S, "date": S}, ["person", "date"]),
]
SCHEMAS = {t["function"]["name"]: t["function"]["parameters"]
           for t in TOOLS}

# (category, prompt, expected [(tool, args), ...])
TASKS = [
    ("straight", "Book a flight to Denver on 2026-12-20",
     [("book_flight", {"destination": "Denver", "date": "2026-12-20"})]),
    ("straight", "What's the weather in Chicago in fahrenheit?",
     [("get_weather", {"city": "Chicago", "unit": "fahrenheit"})]),
    ("straight", "Send an email to ana@example.com with subject Quarterly report",
     [("send_email", {"to": "ana@example.com",
                      "subject": "Quarterly report"})]),
    ("straight", "Create a calendar event titled Team lunch on 2026-12-18",
     [("create_calendar_event", {"title": "Team lunch",
                                 "date": "2026-12-18"})]),
    ("straight", "Check the status of order ORD-1042",
     [("search_orders", {"order_id": "ORD-1042"})]),
    ("straight", "Refund order ORD-2077",
     [("refund_order", {"order_id": "ORD-2077"})]),
    ("straight", "Update customer CUST-55's address to Austin, zip 78701",
     [("update_address", {"customer_id": "CUST-55", "city": "Austin",
                          "zip": "78701"})]),
    ("straight", "Schedule a meeting with Priya Nair on 2026-12-21",
     [("schedule_meeting", {"person": "Priya Nair",
                            "date": "2026-12-21"})]),
    ("straight", "Book a flight for 3 passengers to Seattle on 2026-12-28",
     [("book_flight", {"destination": "Seattle", "date": "2026-12-28",
                       "passengers": 3})]),
    ("straight", "Weather in Miami, celsius please",
     [("get_weather", {"city": "Miami", "unit": "celsius"})]),
    ("straight", "Email ben@example.com, subject: Invoice 12 attached",
     [("send_email", {"to": "ben@example.com",
                      "subject": "Invoice 12 attached"})]),
    ("straight", "Add a calendar event: Dentist, 2026-12-22 at 09:30",
     [("create_calendar_event", {"title": "Dentist",
                                 "date": "2026-12-22", "time": "09:30"})]),
    ("straight", "Where is order ORD-3310?",
     [("search_orders", {"order_id": "ORD-3310"})]),
    ("straight", "Refund $49.99 on order ORD-881",
     [("refund_order", {"order_id": "ORD-881", "amount": 49.99})]),
    ("straight", "Change customer CUST-91's city to Portland, zip 97205",
     [("update_address", {"customer_id": "CUST-91", "city": "Portland",
                          "zip": "97205"})]),
    ("straight", "Set up a meeting with Marcus Lee on 2026-12-19",
     [("schedule_meeting", {"person": "Marcus Lee",
                            "date": "2026-12-19"})]),
    ("distractor", "Don't refund order ORD-1042, just check its status",
     [("search_orders", {"order_id": "ORD-1042"})]),
    ("distractor", "No need to book anything. What's the weather in Denver?",
     [("get_weather", {"city": "Denver"})]),
    ("distractor", "Don't email Ana. Schedule a meeting with Ana Ruiz on 2026-12-20 instead",
     [("schedule_meeting", {"person": "Ana Ruiz", "date": "2026-12-20"})]),
    ("distractor", "The meeting with Priya is off. Create a calendar event titled Focus block on 2026-12-20",
     [("create_calendar_event", {"title": "Focus block",
                                 "date": "2026-12-20"})]),
    ("distractor", "Customer CUST-55 didn't move. Just refund their order ORD-600",
     [("refund_order", {"order_id": "ORD-600"})]),
    ("distractor", "Skip the weather. Book a flight to Boston on 2026-12-23",
     [("book_flight", {"destination": "Boston", "date": "2026-12-23"})]),
    ("distractor", "Don't create an event, email cara@example.com with subject Rescheduled",
     [("send_email", {"to": "cara@example.com",
                      "subject": "Rescheduled"})]),
    ("distractor", "Order ORD-2077 arrived fine, no refund. What's the weather in Austin?",
     [("get_weather", {"city": "Austin"})]),
    ("messy", "hey can you get me on a plane to new york city on december 20, 2026? just me",
     [("book_flight", {"destination": "New York City",
                       "date": "2026-12-20"})]),
    ("messy", "um, order number ORD-9021, where is it??",
     [("search_orders", {"order_id": "ORD-9021"})]),
    ("messy", "please send mail to dana@example.com — subject line should read 'Budget approved'",
     [("send_email", {"to": "dana@example.com",
                      "subject": "Budget approved"})]),
    ("messy", "I moved! customer CUST-12, now in Nashville TN 37201, update it",
     [("update_address", {"customer_id": "CUST-12", "city": "Nashville",
                          "zip": "37201"})]),
    ("messy", "meeting with Sofia Chen, december 22 2026, set it up",
     [("schedule_meeting", {"person": "Sofia Chen",
                            "date": "2026-12-22"})]),
    ("messy", "refund pls, order ORD-445, it was 120 dollars",
     [("refund_order", {"order_id": "ORD-445", "amount": 120})]),
    ("messy", "calendar: Board review, 2026-12-21, 14:00",
     [("create_calendar_event", {"title": "Board review",
                                 "date": "2026-12-21", "time": "14:00"})]),
    ("messy", "how cold is it in Minneapolis? fahrenheit",
     [("get_weather", {"city": "Minneapolis", "unit": "fahrenheit"})]),
    ("no_tool", "Thanks, that's all I needed!", []),
    ("no_tool", "What does a refund policy usually cover?", []),
    ("no_tool", "Hello! How are you today?", []),
    ("no_tool", "Explain what a calendar event is.", []),
    ("parallel", "Book a flight to Denver on 2026-12-20 and check the weather in Denver",
     [("book_flight", {"destination": "Denver", "date": "2026-12-20"}),
      ("get_weather", {"city": "Denver"})]),
    ("parallel", "Email ana@example.com with subject Trip booked and create a calendar event titled Flight to Denver on 2026-12-20",
     [("send_email", {"to": "ana@example.com", "subject": "Trip booked"}),
      ("create_calendar_event", {"title": "Flight to Denver",
                                 "date": "2026-12-20"})]),
    ("parallel", "Check order ORD-1042 and refund order ORD-2077",
     [("search_orders", {"order_id": "ORD-1042"}),
      ("refund_order", {"order_id": "ORD-2077"})]),
    ("parallel", "Schedule a meeting with Priya Nair on 2026-12-21 and email priya@example.com with subject Meeting confirmed",
     [("schedule_meeting", {"person": "Priya Nair",
                            "date": "2026-12-21"}),
      ("send_email", {"to": "priya@example.com",
                      "subject": "Meeting confirmed"})]),
]


def post(payload):
    key = os.environ.get("OPENROUTER_API_KEY")
    if key:
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")
    sys.path.insert(0, "/home/hatch/workspace/custom-connectors/"
                       "custom.openrouter/bin")
    from openrouter import request
    return request("POST", "/chat/completions", payload, timeout=120)


def call(model, prompt):
    payload = {"model": model,
               "messages": [{"role": "system",
                             "content": "Today is 2026-12-15. Use the "
                                        "tools when the request needs "
                                        "one."},
                            {"role": "user", "content": prompt}],
               "tools": TOOLS, "max_tokens": 2000,
               "usage": {"include": True}}
    if "ember" in model:
        payload["reasoning"] = {"effort": "low"}
    for attempt in range(4):
        start = time.time()
        try:
            status, body = post(payload)
        except Exception as exc:
            status, body = 0, {"error": str(exc)}
        if status == 200:
            msg = body["choices"][0]["message"]
            calls = []
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {"_unparseable": fn.get("arguments")}
                calls.append((fn.get("name"), args))
            usage = body.get("usage", {})
            return {"calls": calls, "content": msg.get("content"),
                    "latency_s": round(time.time() - start, 2),
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0)}
        if status in (429, 0, 500, 502, 503):
            time.sleep(5 * (attempt + 1))
            continue
        return {"calls": [], "error": f"HTTP {status}: {str(body)[:200]}",
                "latency_s": round(time.time() - start, 2),
                "prompt_tokens": 0, "completion_tokens": 0}
    return {"calls": [], "error": "retries exhausted", "latency_s": 0,
            "prompt_tokens": 0, "completion_tokens": 0}


def valid_call(name, args):
    schema = SCHEMAS.get(name)
    if schema is None or not isinstance(args, dict):
        return False
    if any(k not in schema["properties"] for k in args):
        return False
    if any(k not in args for k in schema["required"]):
        return False
    for k, v in args.items():
        spec = schema["properties"][k]
        if "enum" in spec and v not in spec["enum"]:
            return False
        if spec["type"] == "integer" and not isinstance(v, int):
            return False
        if spec["type"] == "number" and not isinstance(v, (int, float)):
            return False
        if spec["type"] == "string" and not isinstance(v, str):
            return False
    return True


def norm(v):
    return v.strip().lower() if isinstance(v, str) else v


def exact_match(got, expected):
    if len(got) != len(expected):
        return False
    remaining = list(got)
    for name, args in expected:
        hit = None
        for gname, gargs in remaining:
            if gname == name and all(
                    norm(gargs.get(k)) == norm(v) for k, v in args.items()):
                hit = (gname, gargs)
                break
        if hit is None:
            return False
        remaining.remove(hit)
    return True


def run_one(job):
    idx, model = job
    category, prompt, expected = TASKS[idx]
    r = call(model, prompt)
    r.update({"task": idx, "category": category, "model": model,
              "expected": [[n, a] for n, a in expected],
              "got": [[n, a] for n, a in r["calls"]],
              "exact": exact_match(r["calls"], expected),
              "all_valid": all(valid_call(n, a) for n, a in r["calls"])})
    del r["calls"]
    print(f"{model.split('/')[0]} task {idx} ({category}): "
          f"{'OK' if r['exact'] else r['got']} "
          f"{r['latency_s']}s", flush=True)
    return r


if __name__ == "__main__":
    jobs = [(i, m) for m in MODELS for i in range(len(TASKS))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_one, jobs))
    summary = {}
    for model in MODELS:
        rows = [r for r in results if r["model"] == model]
        pin, pout = PRICES[model]
        lat = sorted(r["latency_s"] for r in rows)
        summary[model] = {
            "exact": sum(r["exact"] for r in rows), "of": len(rows),
            "by_category": {
                c: f"{sum(r['exact'] for r in rows if r['category'] == c)}"
                   f"/{sum(1 for r in rows if r['category'] == c)}"
                for c in ("straight", "distractor", "messy", "no_tool",
                          "parallel")},
            "invalid_calls": sum(1 for r in rows if not r["all_valid"]),
            "errors": [r["error"] for r in rows if r.get("error")],
            "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
            "completion_tokens": sum(r["completion_tokens"] for r in rows),
            "modeled_cost_usd": round(sum(
                r["prompt_tokens"] * pin + r["completion_tokens"] * pout
                for r in rows), 6),
            "median_latency_s": lat[len(lat) // 2],
            "mean_latency_s": round(sum(lat) / len(lat), 2),
            "max_latency_s": lat[-1],
        }
    print(json.dumps(summary, indent=2))
    with open("bench_results.json", "w") as f:
        json.dump({"summary": summary, "results": results}, f, indent=2)
