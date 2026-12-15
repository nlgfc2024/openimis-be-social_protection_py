"""Report fields of a household enrolment (GroupBeneficiary), indexed for the OpenSearch dashboards.

Kept apart from documents.py so the rules can be tested. Locations, micro-catchments and the primary worker come
from social_protection.locations, which the enrolment export also uses, so dashboards and exports agree.
"""
from datetime import date

from django.apps import apps

from individual.primary_recipients import authoritative_primary_worker_memberships
from social_protection.locations import (
    LEVEL_TYPES, household_micro_catchments, location_chain, micro_catchments_by_location, single_primary_worker,
)

# Age groups of the PWP reports requirements
AGE_GROUPS = ((18, 35, "Youth (18-35)"), (36, 60, "Middle aged (36-60)"), (61, None, "Elderly (above 60)"))
UNDER_AGE_GROUP = "Under 18"
LEVEL_NAMES = dict(zip(LEVEL_TYPES, ("district", "ta", "gvh", "village")))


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
    chain = location_chain(location)
    return {name: _named(chain.get(level)) for level, name in LEVEL_NAMES.items()}


def micro_catchments(location):
    """Active micro-catchments of both the location's GVH and its TA, as in the enrolment export, by name."""
    chain = location_chain(location)
    linked = micro_catchments_by_location([chain["W"].id] if "W" in chain else [],
                                          [chain["D"].id] if "D" in chain else [])
    return household_micro_catchments(location, linked)


def catchments(micro_catchment_list):
    """Active catchments the micro-catchments belong to, by name."""
    MicroCatchmentCatchment = apps.get_model("location", "MicroCatchmentCatchment")
    links = MicroCatchmentCatchment.objects.filter(
        micro_catchment__in=micro_catchment_list, validity_to__isnull=True, catchment__validity_to__isnull=True,
    ).select_related("catchment")
    return sorted({link.catchment.pk: link.catchment for link in links}.values(), key=lambda item: item.name)


def primary_worker(group):
    """The household's authoritative primary worker (the member enrolment and KYC use); None when there is none
    or several, as in the enrolment export."""
    memberships = list(authoritative_primary_worker_memberships().filter(group=group).select_related("individual"))
    membership = single_primary_worker(memberships, group.id)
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


def household_form_number(group, individual=None):
    """The household's form number, as the household validation module reads it for this member, else the
    household code; None without a household. Shared by the report indexes, so they show the same number."""
    if group is None:
        return None
    form_number = None
    if apps.is_installed("household_validation"):
        from household_validation.identity import get_household_form_number

        form_number = get_household_form_number(group, individual)
    return form_number or group.code


def household_enrolment_fields(group_beneficiary, on=None):
    """Everything the household enrolment document indexes besides its own columns. Ages are taken on ``on``,
    by default the enrolment date, so they don't change between reindexes."""
    on = on or (group_beneficiary.date_created.date() if group_beneficiary.date_created else None)
    group = group_beneficiary.group
    location = group.location
    micro = micro_catchments(location) if location else []
    worker = primary_worker(group)
    return {
        "household": {"code": group.code, "form_number": household_form_number(group, worker)},
        "location": {
            **location_levels(location),
            "micro_catchments": [item.name for item in micro],
            "catchments": [item.name for item in catchments(micro)],
        },
        "primary_worker": worker_fields(worker, on),
    }
