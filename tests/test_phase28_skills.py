"""Phase 28: engine-filled skill templates and direct tool execution."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from api import chat as chat_api
from core import tools
from core.pack_manager import PackManager
from core.skills import Skill, match_skill, render_template
from main import app

PACKS = REPO / "packs"
SMS = "Jane Doe, please reply with the police incident report number for claim 401."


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

    def parse(self, response_format, **kwargs):
        parsed = response_format(entity_id="401")
        return _Response(_Message(content=parsed.model_dump_json()))

    def complete(self, **kwargs):
        self.complete_calls += 1
        system = kwargs["messages"][0]["content"]
        text = "INTAKE_TEXT" if "build_session_graph" in system else "SPECIALIST_TEXT"
        return _Response(_Message(content=text))


class _Client:
    def __init__(self):
        self.chat = _Chat()


def _skill(**overrides) -> Skill:
    payload = {
        "id": "send_incident_sms",
        "lanes": ("PD",),
        "directives": ("R2.0",),
        "triggers": ("send the sms", "send sms"),
        "allowed_tools": ("send_sms",),
        "template": "Please reply with the police incident report number for claim {claim_id}.",
        "body": "",
    }
    payload.update(overrides)
    return Skill(**payload)


def _directive(directive_id: str, step: str) -> dict:
    return {"lane": "PD", "directive_id": directive_id, "next_step": step}


def _copy_claims(tmp_path: Path) -> Path:
    root = tmp_path / "packs"
    shutil.copytree(PACKS / "claims", root / "claims")
    return root


def _rewrite_skill(root: Path, text: str) -> None:
    path = root / "claims" / "skills" / "send_incident_sms.md"
    path.write_text(text, encoding="utf-8")


def test_claims_loads_the_sms_skill_and_other_packs_do_not():
    claims = PackManager("claims", str(PACKS))
    skill = claims.skills["send_incident_sms"]
    assert skill.directives == ("R2.0",)
    assert skill.allowed_tools == ("send_sms",)
    assert "{claim_id}" in skill.template
    assert "send_sms" in claims.tools
    for name in ("underwriting", "retirement_distributions", "retirement_rollovers"):
        pack = PackManager(name, str(PACKS))
        assert pack.skills == {}
        assert pack.tools == {}


def test_pack_load_rejects_a_bad_skill(tmp_path):
    samples = (
        (
            '---\nid: send_incident_sms\ntriggers: ["send the sms"]\n'
            'allowed_tools: ["send_sms"]\ntemplate: ""\n---\n',
            "template is missing",
        ),
        (
            '---\nid: send_incident_sms\nlanes: ["NOPE"]\ntriggers: ["send the sms"]\n'
            'allowed_tools: ["send_sms"]\ntemplate: "Hello"\n---\n',
            "lane is not in the playbook",
        ),
        (
            '---\nid: send_incident_sms\ndirectives: ["NOPE"]\ntriggers: ["send the sms"]\n'
            'allowed_tools: ["send_sms"]\ntemplate: "Hello"\n---\n',
            "directive is not in the playbook",
        ),
        (
            '---\nid: send_incident_sms\ntriggers: ["send the sms"]\n'
            'allowed_tools: ["missing_tool"]\ntemplate: "Hello"\n---\n',
            "tool is not registered",
        ),
        (
            '---\nid: send_incident_sms\ntriggers: ["send the sms"]\n'
            'allowed_tools: ["send_sms"]\ntemplate: "Hello {not_a_field}"\n---\n',
            "not in the ontology",
        ),
        (
            '---\nid: send_incident_sms\ntriggers: ["send the sms"]\n'
            'allowed_tools: ["send_sms"]\ntemplate: "Hello {view.}"\n---\n',
            "Malformed view placeholder",
        ),
    )
    for text, message in samples:
        root = _copy_claims(tmp_path / message.replace(" ", "_"))
        _rewrite_skill(root, text)
        with pytest.raises(RuntimeError, match=message):
            PackManager("claims", str(root))


def test_pack_load_rejects_a_duplicate_skill_id(tmp_path):
    root = _copy_claims(tmp_path)
    source = (root / "claims" / "skills" / "send_incident_sms.md").read_text(encoding="utf-8")
    (root / "claims" / "skills" / "again.md").write_text(source, encoding="utf-8")
    with pytest.raises(RuntimeError, match="duplicated"):
        PackManager("claims", str(root))


def test_trigger_match_uses_the_longest_span_and_obeys_the_directive():
    skills = {"send_incident_sms": _skill()}
    assert match_skill(skills, "please send the sms now", _directive("R2.0", "CollectIncidentReportNumber"))
    assert match_skill(skills, "send sms", _directive("R2.0", "CollectIncidentReportNumber"))
    assert match_skill(skills, "write the police-report letter", _directive("R2.0", "x")) is None
    assert match_skill(skills, "send the sms", _directive("R2.0b", "WaitForIncidentNumber")) is None
    assert match_skill(skills, "send the sms", _directive("R2.2", "DetermineFault")) is None
    other = _skill(id="text_sms", triggers=("text the sms",))
    tied = {"send_incident_sms": _skill(), "text_sms": other}
    assert match_skill(
        tied,
        "send the sms and text the sms",
        _directive("R2.0", "CollectIncidentReportNumber"),
    ) is None


def test_template_resolution_reads_the_session_and_the_view():
    filled, missing = render_template(
        "claim {claim_id} phone {view.last_sms.0.to_phone}",
        {"claim_id": 401},
        {"last_sms": [{"to_phone": "+1-555-0101"}]},
    )
    assert missing == []
    assert filled == "claim 401 phone +1-555-0101"
    _blank, missing = render_template("n {incident_report_number}", {"incident_report_number": ""}, {})
    assert missing == ["incident_report_number"]
    _absent, missing = render_template("n {claim_id}", {}, {})
    assert missing == ["claim_id"]


def _post(monkeypatch, tmp_path, payload: dict, *, fail_write: bool = False):
    monkeypatch.setenv("SESSION_DIRECTORY", str(tmp_path))
    writes: list[tuple[str, dict]] = []
    signal = {
        "has_police_report": False,
        "has_collect_incident_sms": False,
        "incident_report_number": "",
        "has_fault_determination": False,
    }
    signal.update(payload.pop("_signals", {}))
    spine = payload.pop("_spine", None)
    row = spine if spine is not None else {
        "claim_id": 401,
        "policyholder_name": "Jane Doe",
        "claim_status_code": "OPEN",
        "policy_id": 1001,
        "insurable_object_id": 201,
        "policy_covers_vehicle": True,
        "has_adjuster": True,
    }
    sent = {"body": ""}

    def fake_execute(op, label, params, manager):
        if op == "write":
            writes.append((label, dict(params)))
            if label == "write_collect_incident_sms" and not fail_write:
                sent["body"] = params.get("body_text")
                signal["has_collect_incident_sms"] = True
                return {"ok": True, "named_op": label}
            if label == "write_collect_incident_sms" and fail_write:
                return {"ok": False, "error": "lake down"}
            return {"ok": True, "named_op": label}
        if label == "get_claim_spine":
            return {"ok": True, "spine": [row] if row else []}
        if label == "get_claim_routing_signals":
            return {"ok": True, "signals": [dict(signal)]}
        if label == "get_pd_view" and sent["body"]:
            return {"ok": True, "last_sms": [{"body_text": sent["body"]}]}
        if op == "query":
            return {"ok": True}
        raise AssertionError(label)

    monkeypatch.setattr(tools, "_call_mcp", fake_execute)
    client = _Client()
    monkeypatch.setattr(chat_api, "local_client", lambda: client)
    response = TestClient(app).post("/api/v1/chat", json=payload)
    assert response.status_code == 200
    return response.json(), writes, client


def test_send_the_sms_fills_the_template_and_advances_the_playbook(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {"user_text": "send the sms", "pack_id": "claims", "entity_id": "401", "lane": "PD"},
    )
    labels = [label for label, _params in writes]
    assert client.chat.complete_calls == 1
    assert labels == ["write_collect_incident_sms"]
    assert writes[0][1]["body_text"] == SMS
    assert "create_pd_task" not in labels
    assert body["content"]["chat_text"] == f"{SMS}\n\nSent to the policyholder."
    assert body["content"]["lane_messages"][-1]["text"] == body["content"]["chat_text"]
    assert body["content"]["lane_messages"][-1]["agent_role"] == "PdClaimsAgent"
    assert body["content"]["routing_summary"]["next_step"] == "WaitForIncidentNumber"
    assert body["content"]["session_graph"]["has_collect_incident_sms"] is True
    assert body["content"]["view_data"]["last_sms"][0]["body_text"] == SMS
    assert f"run_named_tool send_sms {json.dumps({'message': SMS}, sort_keys=True)}" in body["meta"]["debug_cot"]
    sql = (PACKS / "claims" / "catalog" / "sql" / "trino" / "write_collect_incident_sms.sql").read_text()
    assert "COLLECT_INCIDENT_REPORT_NUMBER" in sql
    assert "create_pd_task" not in sql


def test_a_failed_sms_write_does_not_advance_or_claim_success(monkeypatch, tmp_path):
    body, writes, client = _post(
        monkeypatch,
        tmp_path,
        {"user_text": "send the sms", "pack_id": "claims", "entity_id": "401", "lane": "PD"},
        fail_write=True,
    )
    assert client.chat.complete_calls == 1
    assert [label for label, _params in writes] == ["write_collect_incident_sms"]
    assert body["content"]["chat_text"] == "The message was not sent. lake down"
    assert body["content"]["lane_messages"][-1]["text"] == body["content"]["chat_text"]
    assert body["content"]["routing_summary"]["next_step"] == "CollectIncidentReportNumber"
    assert "Skill execution completed." not in body["content"]["chat_text"]


def test_a_blank_placeholder_does_not_call_the_tool(monkeypatch, tmp_path):
    root = _copy_claims(tmp_path / "pack")
    text = (root / "claims" / "skills" / "send_incident_sms.md").read_text(encoding="utf-8")
    text = text.replace(
        'template: "{policyholder_name}, please reply with the police incident report number for claim {claim_id}."',
        'template: "Number {incident_report_number}"',
    )
    _rewrite_skill(root, text)
    monkeypatch.setattr(chat_api, "_PACKS", root)
    body, writes, client = _post(
        monkeypatch,
        tmp_path / "session",
        {"user_text": "send the sms", "pack_id": "claims", "entity_id": "401", "lane": "PD"},
    )
    assert client.chat.complete_calls == 1
    assert writes == []
    assert body["content"]["chat_text"] == (
        "The message was not sent: missing required field(s): incident_report_number."
    )
    assert body["content"]["routing_summary"]["next_step"] == "CollectIncidentReportNumber"


def test_fact_context_and_other_directives_are_not_the_sms_skill(monkeypatch, tmp_path):
    fact, fact_writes, fact_client = _post(
        monkeypatch,
        tmp_path / "fact",
        {
            "user_text": "the incident report number is INC-2025-9999",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
        },
    )
    assert fact_client.chat.complete_calls == 1
    assert "write_collect_incident_sms" not in [label for label, _params in fact_writes]
    assert "Sent to the policyholder." not in fact["content"]["chat_text"]

    context, _writes, context_client = _post(
        monkeypatch,
        tmp_path / "context",
        {
            "user_text": "what happened when you send the sms",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
        },
    )
    assert context_client.chat.complete_calls == 2
    assert "Sent to the policyholder." not in context["content"]["chat_text"]

    waiting, waiting_writes, waiting_client = _post(
        monkeypatch,
        tmp_path / "wait",
        {
            "user_text": "send the sms",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
            "_signals": {"has_collect_incident_sms": True},
        },
    )
    assert waiting_client.chat.complete_calls == 2
    assert "write_collect_incident_sms" not in [label for label, _params in waiting_writes]
    assert waiting["content"]["routing_summary"]["next_step"] == "WaitForIncidentNumber"

    fault, fault_writes, _client = _post(
        monkeypatch,
        tmp_path / "fault",
        {
            "user_text": "send the sms",
            "pack_id": "claims",
            "entity_id": "401",
            "lane": "PD",
            "_signals": {"has_police_report": True, "has_fault_determination": False},
        },
    )
    assert "write_collect_incident_sms" not in [label for label, _params in fault_writes]
    assert fault["content"]["routing_summary"]["next_step"] == "DetermineFault"
    assert "Sent to the policyholder." not in fault["content"]["chat_text"]
