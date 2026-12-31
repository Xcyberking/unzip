from datetime import datetime, timezone, timedelta
from config import (
    FREE_DAILY_LIMIT, PREMIUM_DAILY_LIMIT, ULTRA_DAILY_LIMIT,
    FREE_ARCHIVE_LIMIT_GB if False else None,
) if False else None

from config import FREE_DAILY_LIMIT, PREMIUM_DAILY_LIMIT, ULTRA_DAILY_LIMIT

PLAN_LIMITS = {
    "free":   {"daily": FREE_DAILY_LIMIT,   "max_gb": 1},
    "premium":{"daily": PREMIUM_DAILY_LIMIT, "max_gb": 2},
    "ultra":  {"daily": ULTRA_DAILY_LIMIT,   "max_gb": 2},
}

def get_limits(plan: str):
    return PLAN_LIMITS.get(plan, PLAN_LIMITS["free"])

def format_plan(plan: str) -> str:
    return {"free": "FREE", "premium": "PREMIUM", "ultra": "ULTRA PREMIUM"}.get(plan, plan.upper())