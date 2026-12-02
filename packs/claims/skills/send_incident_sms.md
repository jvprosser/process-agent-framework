---
id: send_incident_sms
lanes: ["PD"]
directives: ["R2.0"]
triggers:
  - "send the sms"
  - "send sms"
allowed_tools:
  - send_sms
template: "{policyholder_name}, please reply with the police incident report number for claim {claim_id}."
---

The engine fills the template and calls `send_sms`. Do not compose a different message.
