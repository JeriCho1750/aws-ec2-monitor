#!/usr/bin/env python3
"""EC2 monitor: Telegram alerts and a daily AWS Free Tier credits report."""
import json
import logging
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import boto3
import psutil
from botocore.config import Config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("monitor")



def env_number(name, default, low, high, cast=float):
    """Read a numeric setting; exit with a clear message if it is invalid."""
    raw = os.getenv(name, "").strip()
    try:
        value = cast(raw) if raw else default
    except ValueError:
        sys.exit(f"{name} must be a number, got {raw!r}")
    if not low <= value <= high:
        sys.exit(f"{name} must be between {low} and {high}, got {value}")
    return value


TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
HOST = os.getenv("HOST_NAME", "").strip() or socket.gethostname()
MEM_LIMIT = env_number("MEM_THRESHOLD", 90, 1, 100)
DISK_LIMIT = env_number("DISK_THRESHOLD", 90, 1, 100)
CPU_LIMIT = env_number("CPU_THRESHOLD", 90, 1, 100)
MARGIN = env_number("RECOVERY_MARGIN", 5, 0, 50)
if MARGIN >= min(MEM_LIMIT, DISK_LIMIT, CPU_LIMIT):
    sys.exit("RECOVERY_MARGIN must be lower than all alert thresholds")
CPU_SAMPLES = env_number("CPU_SAMPLES", 5, 1, 1000, int)   # consecutive samples
INTERVAL = env_number("CHECK_INTERVAL", 60, 5, 3600, int)  # seconds
REPEAT = env_number("ALERT_REPEAT", 3600, 60, 604800, int)  # seconds
REPORT_HOUR = env_number("REPORT_HOUR_UTC", 7, 0, 23, int)
DISKS = [p.strip() for p in os.getenv("DISK_PATHS", "/").split(",") if p.strip()] or ["/"]
STATE_FILE = os.getenv("STATE_FILE", "").strip() or "/var/lib/aws-monitor/state.json"


def send(text):
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": f"[{HOST}]\n{text}"}).encode()
    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, timeout=15
        ) as response:
            result = json.load(response)
        if result.get("ok") is True:
            return True
        log.error(
            "Telegram API rejected the message: %s",
            result.get("description", "unknown error"),
        )
        return False
    except urllib.error.HTTPError as e:
        # Telegram explains the reason in the body, e.g. "chat not found"
        try:
            reason = json.load(e).get("description", e.reason)
        except (ValueError, AttributeError):
            reason = e.reason
        log.error("Telegram: HTTP %s: %s", e.code, reason)
        return False
    except Exception as e:  # never log the URL: it contains the token
        log.error("Telegram: %s", type(e).__name__)
        return False


def load_state():
    """Load persisted alert state and discard malformed data safely."""
    now = time.time()
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {"alerts": {}, "report": None}

    if not isinstance(state, dict):
        return {"alerts": {}, "report": None}

    alerts = state.get("alerts")
    if not isinstance(alerts, dict):
        alerts = {}

    # Keep only alert timestamps that can be used in cooldown calculations.
    clean_alerts = {}
    for key, timestamp in alerts.items():
        # Reject booleans, future times and other invalid values, including
        # NaN and Infinity, which would break alert cooldown calculations.
        if (
            isinstance(key, str)
            and isinstance(timestamp, (int, float))
            and not isinstance(timestamp, bool)
            and 0 <= timestamp <= now + 300  # 5 min of clock drift
        ):
            clean_alerts[key] = timestamp

    report = state.get("report")
    if not isinstance(report, str):
        report = None

    return {"alerts": clean_alerts, "report": report}


def save_state(state):
    """Save monitoring state atomically."""
    try:
        directory = os.path.dirname(os.path.abspath(STATE_FILE))
        os.makedirs(directory, exist_ok=True)

        temp_file = STATE_FILE + ".tmp"

        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())

        os.replace(temp_file, STATE_FILE)

    except OSError as e:
        log.error("Cannot save state: %s", e)


def check(state, key, value, limit, title):
    """Alert at the limit, repeat every REPEAT seconds, report recovery.

    Recovery requires the value to drop MARGIN points below the limit, so a
    value hovering around the limit does not flood the chat.
    """
    alerts = state.setdefault("alerts", {})
    last = alerts.get(key)
    if value >= limit:
        if last is None or time.time() - last >= REPEAT:
            if send(f"🔴 {title}: {value:.0f}%"):
                alerts[key] = time.time()
                save_state(state)
    elif last is not None and value < limit - MARGIN:
        if send(f"🟢 {title}: back to normal, {value:.0f}%"):
            del alerts[key]
            save_state(state)


def credits_report():
    try:
        # The Free Tier API is served from us-east-1
        config = Config(connect_timeout=10, read_timeout=15, retries={"max_attempts": 2})
        client = boto3.client("freetier", region_name="us-east-1", config=config)
        r = client.get_account_plan_state()
        money = r.get("accountPlanRemainingCredits")
        lines = [f"Plan: {r.get('accountPlanType')} ({r.get('accountPlanStatus')})"]
        if money:
            lines.append(f"Credits left: {money['amount']:.2f} {money['unit']}")
        else:
            lines.append("Credits left: not returned by AWS")
        expires = r.get("accountPlanExpirationDate")
        if expires:
            days = (expires - datetime.now(timezone.utc)).days
            lines.append(f"Plan expires on {expires:%Y-%m-%d} (days left: {days})")
        return "\n".join(lines)
    except Exception as e:
        # The AWS error message goes to the log only, never to Telegram.
        response = getattr(e, "response", None) or {}
        details = response.get("Error", {}).get("Message", "no details")
        log.error("Free Tier API request failed: %s: %s", type(e).__name__, details)
        return f"Could not get the remaining credits: {type(e).__name__}"


def disk_usage(path):
    try:
        return psutil.disk_usage(path).percent
    except OSError as e:
        log.error("Disk %s: %s", path, e)
        return None


def daily_report():
    lines = ["📊 Daily report", credits_report()]

    try:
        lines.append(f"Memory: {psutil.virtual_memory().percent:.0f}%")
    except Exception as e:
        log.error("Cannot read memory usage: %s", type(e).__name__)
        lines.append("Memory: unavailable")

    try:
        lines.append(f"CPU now: {psutil.cpu_percent(interval=1):.0f}%")
    except Exception as e:
        log.error("Cannot read CPU usage: %s", type(e).__name__)
        lines.append("CPU: unavailable")

    for path in DISKS:
        used = disk_usage(path)
        if used is not None:
            lines.append(f"Disk {path}: {used:.0f}%")
    return "\n".join(lines)


def main():
    if not TOKEN or not CHAT_ID:
        sys.exit("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
    if "--report" in sys.argv:  # send one report to test the settings
        sys.exit(0 if send(daily_report()) else 1)

    state = load_state()
    high_cpu = 0
    low_cpu = 0
    psutil.cpu_percent()  # the first call always returns 0
    if not send("✅ Monitoring started"):
        log.warning("Startup notification was not delivered")

    while True:
        time.sleep(INTERVAL)

        mem = psutil.virtual_memory().percent
        check(state, "mem", mem, MEM_LIMIT, "Memory")

        for path in DISKS:
            used = disk_usage(path)
            if used is not None:
                check(state, f"disk:{path}", used, DISK_LIMIT, f"Disk {path}")

        cpu = psutil.cpu_percent()  # average over the last interval
        high_cpu = high_cpu + 1 if cpu >= CPU_LIMIT else 0
        low_cpu = low_cpu + 1 if cpu < CPU_LIMIT - MARGIN else 0
        # Both a peak and a recovery must last CPU_SAMPLES samples in a row
        if high_cpu >= CPU_SAMPLES or low_cpu >= CPU_SAMPLES:
            check(state, "cpu", cpu, CPU_LIMIT, "CPU peak load")

        now = datetime.now(timezone.utc)
        today = now.date().isoformat()
        if now.hour >= REPORT_HOUR and state.get("report") != today:
            if send(daily_report()):
                state["report"] = today
                save_state(state)

        save_state(state)


if __name__ == "__main__":
    main()
