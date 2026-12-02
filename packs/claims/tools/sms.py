"""Insert the incident-number SMS. The engine supplies the message body."""

from __future__ import annotations

import hashlib
from typing import Any


def send_sms(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Write one COLLECT_INCIDENT_REPORT_NUMBER row. Does not create a PD task."""
    message = str(params.get("message") or "").strip()
    if not message:
        return {"status": "error", "error": "message is required"}
    from core.tools import run_named_write

    entity_id = str(context.get("entity_id") or "").strip()
    run_id = str(context.get("run_id") or "").strip()
    result = run_named_write(
        "write_collect_incident_sms",
        {
            "claim_id": entity_id,
            "run_id": run_id,
            "message_id": _message_id(run_id, entity_id),
            "body_text": message,
        },
    )
    if not isinstance(result, dict) or result.get("ok") is False:
        detail = result.get("error") if isinstance(result, dict) else "write failed"
        return {
            "status": "error",
            "error": str(detail or "write failed"),
            "tool": "send_sms",
            "entity_id": entity_id,
            "lane": context.get("lane"),
            "run_id": run_id,
            "message": message,
        }
    return {
        "status": "sent",
        "tool": "send_sms",
        "entity_id": entity_id,
        "lane": context.get("lane"),
        "run_id": run_id,
        "message": message,
        "confirmation": "Sent to the policyholder.",
        "state_mutated": True,
    }


def _message_id(run_id: str, entity_id: str) -> str:
    digest = hashlib.sha256(f"{run_id}:{entity_id}".encode()).hexdigest()
    return str(int(digest[:12], 16))
