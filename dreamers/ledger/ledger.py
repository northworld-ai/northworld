# SPDX-License-Identifier: AGPL-3.0-only
"""Ledger: what each issue cost in the window: model calls, tokens, dollars, active minutes, tool calls and
PRs. One item per issue. Rules only: no model, no network. My metric is tokens and cost per issue.
"""
import json
import os
import re
from collections import defaultdict

import dreamlib as d

IDLE_GAP = int(os.environ.get("LEDGER_IDLE_GAP", "300"))  # seconds between calls past which I stop the clock
PRICES = {  # USD per million tokens, in and out. A model not here has an unknown cost.
    "praxis-claude-opus": (15.0, 75.0),
    "praxis-claude-sonnet": (3.0, 15.0),
    "praxis-small": (0.8, 4.0),
}
ISSUE = re.compile(r"\b[A-Z][A-Z0-9]{0,15}-\d{1,9}\b")


def tokens(call):
    """Tokens in and out: MLflow's count for the trace, else the largest `usage` in a response."""
    usage = (call.get("metadata") or {}).get("mlflow.trace.tokenUsage")
    if isinstance(usage, str) and usage.startswith("{"):
        usage = json.loads(usage)
    if isinstance(usage, dict):
        return usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    seen = [u for s in call.get("spans") or [] for x in d.walk(s.get("outputs")) if isinstance(u := x.get("usage"), dict)]
    return (max((u.get("input_tokens") or u.get("prompt_tokens") or 0 for u in seen), default=0),
            max((u.get("output_tokens") or u.get("completion_tokens") or 0 for u in seen), default=0))


def model_of(call):
    for s in call.get("spans") or []:
        for side in ("inputs", "outputs"):
            if isinstance(s.get(side), dict) and isinstance(m := s[side].get("model"), str):
                return m.removeprefix("gateway/")
    return None


def main():
    calls = d.calls()
    if not calls:
        return
    rows = defaultdict(lambda: {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "minutes": 0.0,
                                "tool_calls": 0, "prs": [], "traces": [], "last": None})
    for c in calls:
        r = rows[d.issue_of(c) or "(no issue)"]
        tin, tout = tokens(c)
        price = PRICES.get(model_of(c))
        r["calls"] += 1
        r["tokens_in"] += tin
        r["tokens_out"] += tout
        r["cost_usd"] = None if price is None or r["cost_usd"] is None else r["cost_usd"] + (tin * price[0] + tout * price[1]) / 1e6
        if (t := d.at(c.get("request_time"))) and r["last"] and 0 <= (t - r["last"]).total_seconds() <= IDLE_GAP:
            r["minutes"] += (t - r["last"]).total_seconds() / 60
        r["last"] = t or r["last"]
        r["traces"].append(c.get("trace_id"))
    for t in d.tools(calls):
        rows[t.issue or "(no issue)"]["tool_calls"] += 1
    for pr in d.pulls():
        text = " ".join([pr.get("title") or "", *(c.get("message") or "" for c in pr.get("commits") or [])])
        for issue in set(ISSUE.findall(text)) & set(rows):
            rows[issue]["prs"].append(f"{pr.get('repository')}#{pr.get('number')}")
    order = sorted(rows.items(), key=lambda kv: -(kv[1]["cost_usd"] or 0))
    items, table = [], ["| Issue | Calls | Tokens in | Tokens out | Cost (USD) | Active minutes | Tool calls | PRs |",
                        "|---|---|---|---|---|---|---|---|"]
    for issue, r in order:
        cost = "an unknown cost" if r["cost_usd"] is None else f"${r['cost_usd']:.2f}"
        where = f"on {issue}" if issue != "(no issue)" else "with no issue tag"
        numbers = {k: round(v, 4) if isinstance(v, float) else v for k, v in r.items() if k not in ("traces", "last")}
        items.append(d.item(f"I made {r['calls']} model calls {where}, which came to {cost} over "
                            f"{r['minutes']:.0f} active minutes.", "ledger/issue",
                            ([f"issue:{issue}"] if issue != "(no issue)" else []) + [f"trace:{t}" for t in r["traces"][:5]]
                            + [f"pr:{p}" for p in r["prs"]], [f"issue:{issue}"] if issue != "(no issue)" else [], **numbers))
        table.append(f"| {issue} | {r['calls']} | {r['tokens_in']} | {r['tokens_out']} | {cost.removeprefix('an ')} | "
                     f"{r['minutes']:.1f} | {r['tool_calls']} | {', '.join(r['prs']) or '-'} |")
    story = (f"I added up my {len(calls)} model calls from {d.FROM} to {d.TO}, issue by issue. The clock stops when "
             f"I was away for more than {IDLE_GAP} seconds.\n\n" + "\n".join(table))
    d.write("ledger", items, story)


if __name__ == "__main__":
    main()
