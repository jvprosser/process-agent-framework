"""Git-bundled specialist skills. The engine fills the template and calls the tool."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from core.pack_manager import PackManager

_ID = re.compile(r"[A-Za-z0-9_.-]+\Z")
_BARE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_VIEW = re.compile(r"view\.[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*\Z")
_MISSING = object()

ToolHandler = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class Skill:
    id: str
    lanes: tuple[str, ...]
    directives: tuple[str, ...]
    triggers: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    template: str
    body: str


def load_pack_tools(root: Path, pack_name: str) -> dict[str, ToolHandler]:
    """Import packs/<domain>/tools/TOOLS. An absent directory is an empty registry."""
    directory = root / "tools"
    if not directory.is_dir():
        return {}
    init = directory / "__init__.py"
    if not init.is_file():
        raise RuntimeError(f"Pack '{pack_name}' tools/ is missing __init__.py")
    module_name = f"pack_tools_{pack_name}"
    spec = importlib.util.spec_from_file_location(
        module_name,
        init,
        submodule_search_locations=[str(directory)],
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Pack '{pack_name}' tools/ could not be loaded")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = module_name
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise RuntimeError(f"Pack '{pack_name}' tools/ failed to import: {exc}") from exc
    registry = getattr(module, "TOOLS", None)
    if not isinstance(registry, dict) or not registry:
        raise RuntimeError(f"Pack '{pack_name}' tools/TOOLS must be a non-empty mapping")
    loaded: dict[str, ToolHandler] = {}
    for name, handler in registry.items():
        if not isinstance(name, str) or not name.strip() or not callable(handler):
            raise RuntimeError(
                f"Pack '{pack_name}' tools/TOOLS has an invalid entry: {name}"
            )
        loaded[name] = handler
    return loaded


def load_pack_skills(
    root: Path,
    pack_name: str,
    playbook: dict[str, Any],
    tools: dict[str, ToolHandler],
    known_fields: set[str],
) -> dict[str, Skill]:
    """Parse skills/*.md and fail closed. An absent directory is an empty map."""
    directory = root / "skills"
    if not directory.is_dir():
        return {}
    lanes = _declared_lanes(playbook)
    targets = _declared_targets(playbook)
    loaded: dict[str, Skill] = {}
    for path in sorted(directory.glob("*.md")):
        skill = _parse_skill(path, pack_name, lanes, targets, tools, known_fields)
        if skill.id in loaded:
            raise RuntimeError(
                f"Pack '{pack_name}' skill id '{skill.id}' is duplicated"
            )
        loaded[skill.id] = skill
    return loaded


def known_template_fields(pack: PackManager) -> set[str]:
    """Ontology fields, the entry id parameter, and pack.yaml graph keys."""
    names = set(pack.ontology_field_names())
    entry_param = str(pack.manifest.get("entry_id_param") or "").strip()
    if entry_param:
        names.add(entry_param)
    graph = pack.manifest.get("graph") or {}
    if isinstance(graph, dict):
        for key in ("strings", "numbers", "booleans", "lists"):
            for name in graph.get(key) or []:
                names.add(str(name))
    return names


def match_skill(
    skills: dict[str, Skill],
    user_text: str,
    directive: dict[str, Any],
) -> Skill | None:
    """Longest trigger on the active directive. A tie between skills matches nothing."""
    lane = str(directive.get("lane") or "")
    directive_id = str(directive.get("directive_id") or "")
    next_step = str(directive.get("next_step") or "")
    best_len = -1
    best: list[Skill] = []
    for skill in skills.values():
        if skill.lanes and lane not in skill.lanes:
            continue
        if skill.directives and directive_id not in skill.directives and next_step not in skill.directives:
            continue
        length = _longest_trigger(skill, user_text)
        if length < 0:
            continue
        if length > best_len:
            best = [skill]
            best_len = length
        elif length == best_len:
            best.append(skill)
    if len(best) == 1:
        return best[0]
    return None


def render_template(
    template: str,
    session: dict[str, Any],
    view_data: dict[str, Any],
) -> tuple[str | None, list[str]]:
    """Fill {field} and {view.path}. Missing or blank values are listed and not sent."""
    parts: list[str] = []
    missing: list[str] = []
    index = 0
    while index < len(template):
        start = template.find("{", index)
        if start < 0:
            parts.append(template[index:])
            break
        if template.find("}", start) < 0:
            raise RuntimeError("malformed template placeholder")
        parts.append(template[index:start])
        end = template.find("}", start)
        token = template[start + 1 : end].strip()
        value = _lookup(token, session, view_data)
        if value is _MISSING or value is None or value == "":
            missing.append(token)
        else:
            parts.append(str(value))
        index = end + 1
    if missing:
        return None, missing
    return "".join(parts), []


def run_named_tool(
    pack: PackManager,
    tool_name: str,
    params: dict[str, Any] | None,
    context: dict[str, Any],
    allowed: tuple[str, ...] | list[str],
) -> dict[str, Any]:
    """Call one pack handler. The message is the engine-filled template."""
    name = str(tool_name or "").strip()
    if name not in set(allowed) or name not in pack.tools:
        return {"status": "error", "error": "Tool not allowed for active skill"}
    merged = dict(params or {})
    try:
        result = pack.tools[name](merged, context)
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
    if not isinstance(result, dict):
        return {"status": "error", "error": "tool did not return an object"}
    return result


def tool_trace(tool_name: str, params: dict[str, Any]) -> str:
    return f"run_named_tool {tool_name} {json.dumps(params, sort_keys=True)}"


def _parse_skill(
    path: Path,
    pack_name: str,
    lanes: set[str],
    targets: set[str],
    tools: dict[str, ToolHandler],
    known_fields: set[str],
) -> Skill:
    text = path.read_text(encoding="utf-8")
    front, body = _frontmatter(text, path)
    skill_id = str(front.get("id") or "").strip()
    if not _ID.fullmatch(skill_id):
        raise RuntimeError(f"Skill id is missing or invalid: {path}")
    triggers = _string_list(front.get("triggers"), path, "triggers")
    allowed = _string_list(front.get("allowed_tools"), path, "allowed_tools")
    template = front.get("template")
    if not isinstance(template, str) or not template.strip():
        raise RuntimeError(f"Skill template is missing: {path}")
    skill_lanes = _optional_strings(front, "lanes", path)
    skill_directives = _optional_strings(front, "directives", path)
    for lane in skill_lanes:
        if lane not in lanes:
            raise RuntimeError(f"Skill lane is not in the playbook: {lane} ({path.name})")
    for directive in skill_directives:
        if directive not in targets:
            raise RuntimeError(
                f"Skill directive is not in the playbook: {directive} ({path.name})"
            )
    for name in allowed:
        if name not in tools:
            raise RuntimeError(
                f"Skill tool is not registered: {name} ({path.name})"
            )
    _validate_placeholders(template.strip(), known_fields, path)
    return Skill(
        id=skill_id,
        lanes=tuple(skill_lanes),
        directives=tuple(skill_directives),
        triggers=tuple(triggers),
        allowed_tools=tuple(allowed),
        template=template.strip(),
        body=body.strip(),
    )


def _frontmatter(text: str, path: Path) -> tuple[dict[str, Any], str]:
    stripped = text.lstrip("\ufeff")
    if not stripped.startswith("---"):
        raise RuntimeError(f"Skill is missing frontmatter: {path}")
    end = stripped.find("\n---", 3)
    if end < 0:
        raise RuntimeError(f"Skill frontmatter is not closed: {path}")
    try:
        document = yaml.safe_load(stripped[3:end])
    except yaml.YAMLError as exc:
        raise RuntimeError(f"Invalid skill frontmatter: {path}") from exc
    if not isinstance(document, dict):
        raise RuntimeError(f"Skill frontmatter must be a mapping: {path}")
    return document, stripped[end + 4 :]


def _string_list(value: Any, path: Path, key: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise RuntimeError(f"Skill {key} must be a non-empty list: {path}")
    found: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if not isinstance(item, str) or not text:
            raise RuntimeError(f"Skill {key} must be strings: {path}")
        found.append(text)
    return found


def _optional_strings(front: dict[str, Any], key: str, path: Path) -> list[str]:
    if key not in front or front.get(key) is None:
        return []
    return _string_list(front.get(key), path, key)


def _validate_placeholders(template: str, known_fields: set[str], path: Path) -> None:
    for token in _tokens(template, path):
        if token.startswith("view.") or token == "view":
            if not _VIEW.fullmatch(token):
                raise RuntimeError(f"Malformed view placeholder: {{{token}}} ({path.name})")
            continue
        if not _BARE.fullmatch(token):
            raise RuntimeError(f"Malformed template placeholder: {{{token}}} ({path.name})")
        if token not in known_fields:
            raise RuntimeError(
                f"Template field is not in the ontology: {token} ({path.name})"
            )


def _tokens(template: str, path: Path) -> list[str]:
    tokens: list[str] = []
    index = 0
    while index < len(template):
        if template[index] == "}":
            raise RuntimeError(f"Malformed template placeholder: {path}")
        if template[index] != "{":
            index += 1
            continue
        end = template.find("}", index + 1)
        if end < 0 or "{" in template[index + 1 : end]:
            raise RuntimeError(f"Malformed template placeholder: {path}")
        token = template[index + 1 : end].strip()
        if not token:
            raise RuntimeError(f"Malformed template placeholder: {path}")
        tokens.append(token)
        index = end + 1
    return tokens


def _lookup(token: str, session: dict[str, Any], view_data: dict[str, Any]) -> Any:
    if token.startswith("view."):
        current: Any = view_data
        for segment in token[5:].split("."):
            if isinstance(current, dict):
                if segment not in current:
                    return _MISSING
                current = current[segment]
            elif isinstance(current, list):
                if not segment.isdigit():
                    return _MISSING
                index = int(segment)
                if index >= len(current):
                    return _MISSING
                current = current[index]
            else:
                return _MISSING
        return current
    if token not in session:
        return _MISSING
    return session[token]


def _longest_trigger(skill: Skill, user_text: str) -> int:
    best = -1
    for trigger in skill.triggers:
        pattern = rf"(?<!\w){re.escape(trigger)}(?!\w)"
        if re.search(pattern, user_text, flags=re.IGNORECASE):
            best = max(best, len(trigger))
    return best


def _declared_lanes(playbook: dict[str, Any]) -> set[str]:
    from core.turn_classifier import declared_lanes

    return declared_lanes(playbook)


def _declared_targets(playbook: dict[str, Any]) -> set[str]:
    found: set[str] = set()
    for item in playbook.get("priorities") or []:
        found.add(str(item))
    probes = playbook.get("probes") or {}
    if isinstance(probes, dict):
        found.update(str(key) for key in probes)
    actions = playbook.get("actions") or {}
    if isinstance(actions, dict):
        for key, entries in actions.items():
            found.add(str(key))
            if not isinstance(entries, list):
                continue
            for action in entries:
                if isinstance(action, dict) and action.get("step"):
                    found.add(str(action["step"]))
    for key in ("default_action", "exception_review"):
        action = playbook.get(key)
        if isinstance(action, dict) and action.get("step"):
            found.add(str(action["step"]))
    return found
