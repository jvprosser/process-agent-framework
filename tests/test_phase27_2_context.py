"""Phase 27.2: read-only specialist answers for open lane questions."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from api import chat as chat_api
from core import tools
from main import app

VIEW = {
    "ok": True,
    "police_reports": [{"narrative_summary": "Rear-end on Main Street."}],
}
ANSWER = "The other driver rear-ended the insured."
EMPTY = "Unable to answer from the current view data."


class _Message:
    def __init__(self, content=""):
        self.content = content
        self.tool_calls = None
        self.parsed = None


class _Response:
    def __init__(self, message):
        self.choices = [type("Choice", (), {"message": message})()]


class _Chat:
    def __init__(self):
        self.complete_calls = 0
        self.specialist_messages: list[dict] = []
        self.specialist_tools: list[str] = []

    def parse(self, response_format, **kwargs):
        parsed = response_format(entity_id="401")
        return _Response(_Message(content=parsed.model_dump_json()))

    def complete(self, **kwargs):
        self.complete_calls += 1
        system = kwargs["messages"][0]["content"]
        if "build_session_graph" in system:
            return _Response(_Message(content="INTAKE_TEXT"))
        self.specialist_messages = list(kwargs["messages"])
        self.specialist_tools = [
            spec["function"]["name"] for spec in (kwargs.get("tools") or [])
        ]
        user = kwargs["messages"][-1]["content"]
        if "summarize" in user:
            return _Response(_Message(content="<think>no narrative</think>"))
        return _Response(
            _Message(
                content=(
                    "<think>Read the police narrative.</think>\n"
                    f"{ANSWER}\n"
                    '<tool_call>{"name": "run_named_write", "arguments": {"label": "create_pd_task"}}</tool_call>'
                )
            )
        )


class _Client:
    def __init__(self):
        self.chat = _Chat()


def _post(monkeypatch, tmp_path, payload: dict):
    monkeypatch.setenv("SESSION_DIRECTORY", str(tmp_path))
    writes: list[str] = []
    spine = payload.pop("_spine", None)
    signals = payload.pop("_signals", None)
    row = spine if spine is not None else {
        "claim_id": 401,
        "claim_status_code": "OPEN",
        "policy_id": 1001,
        "insurable_object_id": 201,
        "policy_covers_vehicle": True,
        "has_adjuster": True,
    }
    signal = signals if signals is not None else {
        "has_police_report": True,
        "has_fault_determination": False,
        "incident_report_number": "INC-1",
    }

    def fake_execute(op, label, params, manager):
        if op == "write":
            writes.append(label)
            return {"ok": True, "named_op": label}
        if label == "get_claim_spine":
            return {"ok": True, "spine": [row] if row else []}
        if label == "get_claim_routing_signals":
            return {"ok": True, "signals": [signal]}
        if label == "get_pd_view":
            return VIEW
        if op == "query":
            return {"ok": True}
        raise AssertionError(label)

    monkeypatch.setattr(tools, "_call_mcp", fake_execute)
    client = _Client()
    monkeypatch.setattr(chat_api, "local_client", lambda: client)
    response = TestClient(app).post("/api/v1/chat", json=payload)
    assert response.status_code == 200
    return response.json(), writes, client


def test_context_question_answers_from_the_view_without_a_write(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "what happened in the accident",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
        },
    )
    assert body["content"]["routing_summary"]["next_step"] == "DetermineFault"
    assert body["content"]["chat_text"] == ANSWER
    assert "PdClaimsAgent is on" not in body["content"]["chat_text"]
    assert body["content"]["view_data"]["police_reports"][0]["narrative_summary"] == (
        "Rear-end on Main Street."
    )
    assert writes == []
    assert client.chat.specialist_tools == ["run_named_query"]
    brief = "\n".join(item["content"] for item in client.chat.specialist_messages)
    assert "Rear-end on Main Street." in brief
    assert "session_entry" in brief
    assert "INC-1" in brief
    assert "Do not perform a playbook write." in brief
    cot = "\n".join(body["meta"]["debug_cot"])
    assert "<think>" in cot
    assert "run_named_query get_pd_view" in cot
    assert "specialist xml tool run_named_write create_pd_task ignored" in cot
    assert "run_named_write create_pd_task" not in cot.replace(
        "specialist xml tool run_named_write create_pd_task ignored", ""
    )
    transcript = json.loads((tmp_path / "entry_401_chat_PD.json").read_text(encoding="utf-8"))
    assert [item["role"] for item in transcript] == ["user", "assistant"]
    assert transcript[-1]["text"] == ANSWER
    assert transcript[-1]["agent_role"] == "PdClaimsAgent"
    assert body["content"]["lane_messages"][-1]["text"] == ANSWER


def test_empty_context_answer_does_not_claim_a_write(monkeypatch, tmp_path):
    body, writes, _client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "summarize the accident",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
        },
    )
    assert writes == []
    assert body["content"]["chat_text"] == EMPTY
    assert "completed" not in body["content"]["chat_text"]
    assert "was executed" not in body["content"]["chat_text"]


def test_context_question_during_a_gate_stays_on_the_lane(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "what happened in the accident",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
            "_spine": {},
            "_signals": {"incident_report_number": ""},
        },
    )
    assert client.chat.complete_calls == 2
    assert body["meta"]["active_lane"] == "PD"
    assert body["content"]["routing_summary"]["lane"] == "DATA_QUALITY"
    assert body["content"]["routing_directives"][0]["blocking"] is True
    assert body["content"]["chat_text"] == ANSWER
    assert writes == []
    assert client.chat.specialist_tools == ["run_named_query"]
    transcript = json.loads((tmp_path / "entry_401_chat_PD.json").read_text(encoding="utf-8"))
    assert transcript[-1]["agent_role"] is None
    assert transcript[-1]["lane"] == "PD"


_WAITING = {
    "has_police_report": False,
    "has_collect_incident_sms": True,
    "incident_report_number": "",
    "has_fault_determination": False,
    "has_injury": True,
}
_PD_HEADER = (
    "WaitForIncidentNumber\n\n"
    "An SMS requesting the incident report number was already sent → WaitForIncidentNumber."
)
_BI_HEADER = (
    "BiClaimsReview\n\n"
    "Injury or BI liability coverage is present → BiClaimsReview."
)


def test_status_question_returns_the_lane_header(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "what is the current status of 401",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
            "_signals": dict(_WAITING),
        },
    )
    assert writes == []
    assert client.chat.complete_calls == 1
    assert client.chat.specialist_tools == []
    assert body["content"]["chat_text"] == _PD_HEADER
    assert body["content"]["lane_messages"][-1]["text"] == _PD_HEADER
    assert body["content"]["lane_messages"][-1]["agent_role"] == "PdClaimsAgent"
    assert body["content"]["routing_summary"]["next_step"] == "WaitForIncidentNumber"
    assert "status: lane header" in body["meta"]["debug_cot"]


def test_status_question_uses_the_lane_that_was_asked(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "tell me the status",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "BI",
            "_signals": dict(_WAITING),
        },
    )
    assert writes == []
    assert client.chat.complete_calls == 1
    assert body["content"]["chat_text"] == _BI_HEADER
    assert body["content"]["routing_summary"]["lane"] == "BI"
    assert body["content"]["routing_summary"]["next_step"] == "BiClaimsReview"
    assert any(item["lane"] == "PD" for item in body["content"]["routing_directives"])


def test_bare_status_returns_the_lane_header(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "status",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
            "_signals": dict(_WAITING),
        },
    )
    assert writes == []
    assert client.chat.complete_calls == 1
    assert body["content"]["chat_text"] == _PD_HEADER


def test_named_status_field_stays_a_field_question(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {
            "user_text": "what is the policy status code?",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
        },
    )
    assert writes == []
    assert client.chat.complete_calls == 1
    assert body["content"]["chat_text"] == "policy_status_code is not on file yet."
