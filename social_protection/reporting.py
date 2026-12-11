"""Report fields of a household enrolment (GroupBeneficiary), indexed for the OpenSearch dashboards.

Kept apart from documents.py so the rules can be tested: the OpenSearch documents only load outside unit tests.
Location and micro-catchment rules follow the enrolment export (export_mixin), so dashboards and exports agree.
"""
from datetime import date

from django.apps import apps

from individual.primary_recipients import authoritative_primary_worker_memberships

# Age groups of the PWP reports requirements
AGE_GROUPS = ((18, 35, "Youth (18-35)"), (36, 60, "Middle aged (36-60)"), (61, None, "Elderly (above 60)"))
UNDER_AGE_GROUP = "Under 18"
LOCATION_LEVELS = {"R": "district", "D": "ta", "W": "gvh", "V": "village"}


def completed_years(born, on):
    if not born or not on or born > on:
        return None
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def age_group(age):
    if age is None:
        return None
    for minimum, maximum, label in AGE_GROUPS:
        if age >= minimum and (maximum is None or age <= maximum):
            return label
    return UNDER_AGE_GROUP


def _named(location):
    return {"code": location.code, "name": location.name} if location else None


def location_levels(location):
    """{district, ta, gvh, village}: code and name of each level above (and including) ``location``."""
    levels = dict.fromkeys(LOCATION_LEVELS.values())
    seen = set()
    while location is not None and location.pk not in seen:
        seen.add(location.pk)
        if location.type in LOCATION_LEVELS:
            levels[LOCATION_LEVELS[location.type]] = _named(location)
        location = location.parent
    return levels


def micro_catchments(location):
    """Active micro-catchments linked to the location's GVH, else its TA (as in the enrolment export), by name."""
    MicroCatchmentGVH = apps.get_model("location", "MicroCatchmentGVH")
    MicroCatchmentTA = apps.get_model("location", "MicroCatchmentTA")
    ids = {}
    current, seen = location, set()
    while current is not None and current.pk not in seen:
        seen.add(current.pk)
        ids[current.type] = current.pk
        current = current.parent
    found = []
    for model, level in ((MicroCatchmentGVH, "W"), (MicroCatchmentTA, "D")):
        if ids.get(level):
            found += [link.micro_catchment for link in model.objects.filter(
                location_id=ids[level], validity_to__isnull=True, micro_catchment__validity_to__isnull=True,
            ).select_related("micro_catchment")]
    return sorted({item.pk: item for item in found}.values(), key=lambda item: item.name)


def catchments(micro_catchment_list):
    """Active catchments the micro-catchments belong to, by name."""
    MicroCatchmentCatchment = apps.get_model("location", "MicroCatchmentCatchment")
    links = MicroCatchmentCatchment.objects.filter(
        micro_catchment__in=micro_catchment_list, validity_to__isnull=True, catchment__validity_to__isnull=True,
    ).select_related("catchment")
    return sorted({link.catchment.pk: link.catchment for link in links}.values(), key=lambda item: item.name)


def primary_worker(group):
    """The household's authoritative primary worker (the member enrolment and KYC use), or None."""
    membership = (authoritative_primary_worker_memberships().filter(group=group)
                  .select_related("individual").order_by("id").first())
    return membership.individual if membership else None


def worker_fields(individual, on=None):
    """Who the household's primary worker is, for gender and age breakdowns and KYC coverage.

    KYC is reported as present or not (account number and bank given) with the payment provider; the account
    number, account name and bank stay out of the index, which dashboard users read without KYC rights.
    """
    if individual is None:
        return None
    json_ext = individual.json_ext or {}
    age = completed_years(individual.dob, on or date.today())
    return {
        "first_name": individual.first_name,
        "last_name": individual.last_name,
        "gender": json_ext.get("gender") or json_ext.get("sex"),
        "dob": individual.dob,
        "age": age,
        "age_group": age_group(age),
        "national_id": json_ext.get("national_id") or json_ext.get("nid"),
        "has_kyc": bool(json_ext.get("account_number") and json_ext.get("bank")),
        "payment_provider_code": json_ext.get("payment_provider_code"),
    }


def household_enrolment_fields(group_beneficiary, on=None):
    """Everything the household enrolment document indexes besides its own columns."""
    group = group_beneficiary.group
    location = group.location
    micro = micro_catchments(location) if location else []
    worker = primary_worker(group)
    form_number = None
    if apps.is_installed("household_validation"):
        from household_validation.identity import get_household_form_number

        form_number = get_household_form_number(group, worker)
    return {
        "household": {"code": group.code, "form_number": form_number or group.code},
        "location": {
            **location_levels(location),
            "micro_catchments": [item.name for item in micro],
            "catchments": [item.name for item in catchments(micro)],
        },
        "primary_worker": worker_fields(worker, on),
    }
