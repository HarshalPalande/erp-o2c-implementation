"""Structured JSON logging (one JSON object per line)."""
import json
import logging
import os
import sys
import time


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        doc = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + "Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        doc.update(getattr(record, "fields", {}) or {})
        return json.dumps(doc, default=str)


def get_logger(name: str) -> logging.Logger:
    lg = logging.getLogger(name)
    if not lg.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(JsonFormatter())
        lg.addHandler(h)
        log_file = os.environ.get("ERP_LOG_FILE")
        if log_file:
            fh = logging.FileHandler(log_file)
            fh.setFormatter(JsonFormatter())
            lg.addHandler(fh)
        lg.setLevel(logging.INFO)
        lg.propagate = False
    return lg


def log(lg: logging.Logger, msg: str, level: int = logging.INFO, **fields) -> None:
    lg.log(level, msg, extra={"fields": fields})
