INSERT INTO ${var:database}.claim_outbound_message (
  message_id, claim_id, channel_code, to_phone, body_text,
  purpose_code, run_id, created_at
) VALUES (
  ${var:message_id},
  ${var:claim_id},
  'SMS',
  '{to_phone}',
  '{body_text}',
  'COLLECT_INCIDENT_REPORT_NUMBER',
  '{run_id}',
  CURRENT_TIMESTAMP()
);
