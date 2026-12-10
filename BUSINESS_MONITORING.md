# Business Monitoring configuration

Business Monitoring is available in TRAINING deployments for individual and household Benefit Plan enrolments. It uses the code from the enrolment's Benefit Plan to select the form.

## Django admin setup

In **Module configurations**, edit the existing backend entry for `social_protection`. Add `business_monitoring.programmes` to its JSON. Use the exact code of an active Benefit Plan in this deployment. The following is an illustration. Replace the code and use the approved questions and requirements before saving.

```json
{
  "business_monitoring": {
    "programmes": {
      "123456789": {
        "fields": [
          {"key": "active_business", "label": "Active business", "type": "boolean", "required": true},
          {
            "key": "monthly_earnings",
            "label": "Monthly business earnings",
            "type": "decimal",
            "unit": "MK",
            "min": 0,
            "visible_if": {"field": "active_business", "equals": true}
          }
        ]
      }
    }
  }
}
```

- Field order is the order in the array. Supported types are `boolean`, `integer`, `decimal`, `text`, `choice`, and `multichoice`. Choice fields use a `choices` array of unique strings. Numeric fields accept `min`, `max`, and a display `unit`.
- A visibility condition refers to an earlier Boolean or single-choice question. A calculated numeric field with `"difference": ["enterprise_income", "enterprise_expenses"]` displays a computed value in saved records. Use `"sum": ["owners", "paid_workers", "unpaid_workers"]` for a total. Put all operands earlier in the same form.
- Assign view (`171007`), submit (`171008`), edit (`171009`), and delete (`171010`) rights to the appropriate roles. The backend configuration can override the corresponding `gql_business_monitoring_*_perms` lists. Normal Benefit Plan and beneficiary access still apply.
- Run the Social Protection backend migration and deploy the matching frontend. A programme without a configured form cannot accept submissions. Its saved records, if any, remain readable by authorized staff.

Submissions use a single reporting date and store answer values, the form version and definitions, submitter, and submission time. Existing records retain their stored end date. The form version changes when its definitions change. A stale form must be reloaded before submitting. A retried submission with the same submission ID and contents returns the existing record. Users with edit or delete rights can perform the corresponding action on their own records. MIS administrators can manage records within their authorised scope. An edit uses the original saved form to validate answers and recalculate totals. A confirmed deletion removes the record from history and retains it in storage.

## RMEP and UPG configurations

[`business-monitoring-config.example.json`](business-monitoring-config.example.json) contains both workbook-based forms for the verified local Jobs Now plan codes. Use free text for fields whose category options are still open. Questions are optional until required fields are confirmed.

| Programme | Workbook indicators and proposed fields | Decisions pending |
| --- | --- | --- |
| RMEP | Enterprise income, sales, operating expenses and savings in MK. Calculate profit as income minus expenses. Record where savings are held and capture owner, paid-worker, and unpaid-worker counts. Exclude owners from both worker counts. | Local Jobs Now code: `202646268`. Verify the target deployment uses this code. Total workers sums all three worker categories once all counts are provided. Confirm how savings locations should be recorded and which fields are required. |
| UPG | Household income in MK. Sanitation access and type. Active business and monthly earnings. Food availability from 0 to 7 days. Counts and types of service linkages. Productive assets. Roof, wall, floor and overall housing condition. Microcredit access, highest loan in MK, and repayment category or percentage. | Local Jobs Now code: `202666961`. Verify the target deployment uses this code. Confirm choice lists, applicable follow-up questions, and required fields. |

For both programmes, confirm the reporting frequency and rules for multiple submissions on the same date before enabling production forms.
