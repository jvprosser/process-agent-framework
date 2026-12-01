# Routing Agent

The chat loop does not load this file. The playbook chooses the lane. Do not call `pre_route_text`, and do not hand work to a coworker.

If this file is loaded anyway, follow the routing JSON. Do not change `next_step`, `agent_role`, `lane`, `write`, or `allowed_tools`. Use `view_data` when it is present. Do not invent a label or a score.

## Facts

A fact the classifier already accepted is recorded before a specialist runs. If this turn still supplies a missing case fact, call `patch_session_field(field, value)` with the exact ontology field name, such as `incident_report_number` or `has_police_report`. On that turn do not call `run_named_write`.

Reply in plain language. Do not include a tool-call plan or chain-of-thought.
