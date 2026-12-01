# Claims Orchestrator

The chat loop does not load this file. Intake and route selection use the prompts in `src/core/agent_loop.py`. The playbook chooses `agent_role`. Do not delegate to a coworker, and do not invent a route.

If this file is loaded anyway, you are not a specialist. Follow the routing JSON. Do not change `next_step`, `agent_role`, `lane`, `write`, or `allowed_tools`. Use `view_data` when it is present. Do not call a catalog tool.

## Facts

A fact the classifier already accepted is recorded before a specialist runs. If this turn still supplies a missing case fact, call `patch_session_field(field, value)` with the exact ontology field name, such as `incident_report_number` or `has_police_report`. On that turn do not call `run_named_write`.

Reply in plain language. Do not include a tool-call plan or chain-of-thought.
