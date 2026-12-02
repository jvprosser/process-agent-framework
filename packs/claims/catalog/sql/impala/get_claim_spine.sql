-- result: spine
SELECT
  c.claim_id,
  c.claim_number,
  c.claim_status_code,
  c.litigation_indicator,
  c.subrogation_indicator,
  c.fraudulent_claim_indicator,
  c.total_loss_indicator,
  c.loss_event_id,
  le.loss_cause_code,
  le.loss_date,
  c.policy_id,
  p.policy_number,
  p.policy_status_code,
  p.effective_date,
  p.expiration_date,
  p.cancellation_date,
  c.insurable_object_id,
  v.vin,
  CASE WHEN pio.policy_id IS NOT NULL THEN TRUE ELSE FALSE END AS policy_covers_vehicle,
  CASE
    WHEN c.policy_id IS NOT NULL
     AND c.insurable_object_id IS NOT NULL
     AND pio.policy_id IS NOT NULL
    THEN TRUE
    ELSE FALSE
  END AS triangle,
  CASE
    WHEN EXISTS (
      SELECT 1
      FROM ${var:database}.claim_party_role adj
      WHERE adj.claim_id = c.claim_id
        AND adj.is_current_assignment = TRUE
        AND UPPER(adj.role_type_code) = 'ADJUSTER'
    ) THEN TRUE
    ELSE FALSE
  END AS has_adjuster,
  c.policy_coverage_id,
  cov.coverage_type_code,
  cl.claim_lifecycle_id,
  (
    SELECT TRIM(CONCAT(pe.first_name, ' ', pe.last_name))
    FROM ${var:database}.policy_party_role pr
    JOIN ${var:database}.person pe ON pe.party_id = pr.party_id
    WHERE pr.policy_id = c.policy_id
      AND UPPER(pr.role_type_code) = 'POLICYHOLDER'
      AND pr.is_primary_role = TRUE
    LIMIT 1
  ) AS policyholder_name
FROM ${var:database}.claim c
LEFT JOIN ${var:database}.loss_event le ON c.loss_event_id = le.loss_event_id
LEFT JOIN ${var:database}.insurance_policy p ON c.policy_id = p.policy_id
LEFT JOIN ${var:database}.vehicle v ON c.insurable_object_id = v.insurable_object_id
LEFT JOIN ${var:database}.policy_insurable_object pio
  ON pio.policy_id = c.policy_id
 AND pio.insurable_object_id = c.insurable_object_id
 AND pio.expiration_date IS NULL
LEFT JOIN ${var:database}.policy_coverage pc ON c.policy_coverage_id = pc.policy_coverage_id
LEFT JOIN ${var:database}.coverage cov ON pc.coverage_id = cov.coverage_id
LEFT JOIN ${var:database}.claim_lifecycle cl ON cl.claim_id = c.claim_id
WHERE c.claim_id = ${var:claim_id}
LIMIT 1;

-- result: roles
SELECT claim_party_role_id, party_id, role_type_code, is_current_assignment
FROM ${var:database}.claim_party_role
WHERE claim_id = ${var:claim_id}
  AND is_current_assignment = TRUE;
