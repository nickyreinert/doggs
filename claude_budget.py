"""Night window and local daily budget for automatic Claude (Haiku) calls.

The Claude CLI does not expose the remaining quota or the real cost of a call. The budget kept here is therefore a
LOCAL ESTIMATE: tokens come from the CLI's usage report when present, otherwise from the text length, and are
multiplied with the configured price variables. It limits what DOGGS itself starts; it does not read, reflect or
protect your actual Anthropic account balance.

Everything takes the time as an argument, so the logic is testable without a clock.
"""
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("Europe/Berlin")
DEFAULT_START, DEFAULT_END = "01:00", "06:00"
DEFAULT_BUDGET_EUR = 1.00
DEFAULT_USD_PER_EUR = 0.92  # USD -> EUR, approximate; override with CLAUDE_USD_TO_EUR
_LOCK = threading.Lock()


def now_berlin():
    return datetime.now(TIMEZONE)


def parse_hhmm(value, default):
    match = re.fullmatch(r"\s*([01]?\d|2[0-3]):([0-5]\d)\s*", str(value or ""))
    if not match: match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", default)
    return int(match.group(1)) * 60 + int(match.group(2))


def window_from_env(env=None):
    env = os.environ if env is None else env
    return env.get("CLAUDE_NIGHT_START", DEFAULT_START), env.get("CLAUDE_NIGHT_END", DEFAULT_END)


def in_night_window(now, start=DEFAULT_START, end=DEFAULT_END):
    """True when `now` (converted to Europe/Berlin; naive values are taken as Berlin time) is in [start, end).

    A window that wraps midnight (start later than end) is supported; start == end means the window is always closed.
    """
    if now.tzinfo is not None: now = now.astimezone(TIMEZONE)
    minute = now.hour * 60 + now.minute
    low, high = parse_hhmm(start, DEFAULT_START), parse_hhmm(end, DEFAULT_END)
    if low == high: return False
    return low <= minute < high if low < high else (minute >= low or minute < high)


def budget_from_env(env=None):
    env = os.environ if env is None else env
    try: return max(0.0, float(env.get("CLAUDE_DAILY_BUDGET_EUR", DEFAULT_BUDGET_EUR)))
    except ValueError: return DEFAULT_BUDGET_EUR


def call_cost_usd(tokens_in, tokens_out, env=None):
    """Estimated cost of one call in USD from the price variables (USD per million tokens)."""
    env = os.environ if env is None else env
    return (tokens_in * _number(env, "CLAUDE_PRICE_IN_PER_MTOK", 1.0) + tokens_out * _number(env, "CLAUDE_PRICE_OUT_PER_MTOK", 5.0)) / 1_000_000


def _number(env, name, default):
    try: return float(env.get(name, default))
    except ValueError: return default


def call_cost_eur(tokens_in, tokens_out, env=None):
    """Estimated cost of one call in EUR from the price variables (USD per million tokens)."""
    env = os.environ if env is None else env
    return call_cost_usd(tokens_in, tokens_out, env) * _number(env, "CLAUDE_USD_TO_EUR", DEFAULT_USD_PER_EUR)


class DailyBudget:
    """Small JSON file: {"date", "calls", "cost_eur", "last_call"}. A new Berlin calendar day starts at zero."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self, today):
        try: data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError): data = {}
        if not isinstance(data, dict) or data.get("date") != today: return {"date": today, "calls": 0, "cost_eur": 0.0}
        return {"date": today, "calls": int(data.get("calls", 0) or 0), "cost_eur": float(data.get("cost_eur", 0) or 0), **({"last_call": data["last_call"]} if isinstance(data.get("last_call"), dict) else {})}

    def state(self, now=None):
        now = now or now_berlin()
        with _LOCK: return self._load(now.astimezone(TIMEZONE).date().isoformat() if now.tzinfo else now.date().isoformat())

    def spent(self, now=None): return self.state(now)["cost_eur"]

    def remaining(self, limit, now=None): return max(0.0, limit - self.spent(now))

    def exhausted(self, limit, now=None): return self.spent(now) >= limit

    def record(self, tokens_in, tokens_out, now=None, env=None):
        """Add one call (estimated from token counts) and return the new state."""
        now = now or now_berlin()
        today = now.astimezone(TIMEZONE).date().isoformat() if now.tzinfo else now.date().isoformat()
        cost = call_cost_eur(tokens_in, tokens_out, env)
        with _LOCK:
            data = self._load(today)
            data.update(calls=data["calls"] + 1, cost_eur=round(data["cost_eur"] + cost, 6),
                        last_call={"tokens_in": int(tokens_in), "tokens_out": int(tokens_out), "cost_eur": round(cost, 6), "estimated": True})
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.path.with_name(self.path.name + ".tmp")
                temporary.write_text(json.dumps(data, indent=1), encoding="utf-8"); os.replace(temporary, self.path)
            except OSError: pass  # a read-only cache directory must not break classification
        return data
