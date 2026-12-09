"""Outbox worker: delivers pending webhook events to the customer's accounting system.

The API only *queues* events (same transaction as the business change). This worker sends them, so a slow or
down receiver never slows an approval. Run it as a second process / systemd unit / cron every minute.

  ERP_ACCOUNTING_URL=https://accounting.example.com/events python scripts/dispatcher.py --interval 5
  python scripts/dispatcher.py --once --url http://127.0.0.1:8000/mock/accounting/events
"""
import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.db import connect  # noqa: E402
from app.integrations import dispatch_pending, httpx_sender  # noqa: E402
from app.logging_util import get_logger, log  # noqa: E402

logger = get_logger("erp.dispatcher")


def run_once(conn, send, **kw) -> dict:
    result = dispatch_pending(conn, send, **kw)
    if result["delivered"] or result["dead"]:
        log(logger, "dispatch_run", **result)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("ERP_ACCOUNTING_URL"))
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    if not a.url:
        print("set ERP_ACCOUNTING_URL or pass --url", file=sys.stderr)
        return 2
    send = httpx_sender(a.url)
    while True:
        conn = connect()
        try:
            print(run_once(conn, send))
        finally:
            conn.close()
        if a.once:
            return 0
        time.sleep(a.interval)


if __name__ == "__main__":
    sys.exit(main())
