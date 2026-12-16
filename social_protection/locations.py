"""Household location and primary worker rules shared by the enrolment export and the report index, so both
show the same places, micro-catchments and recipient for a household."""
import logging

from django.apps import apps

logger = logging.getLogger(__name__)

# Malawi hierarchy, top-down: District, TA, GVH, Village
LEVEL_TYPES = ("R", "D", "W", "V")


def location_chain(location):
    """{location type: location} for the location and every parent above it."""
    chain = {}
    while location is not None and location.type not in chain:
        chain[location.type] = location
        location = getattr(location, "parent", None)
    return chain


def location_names(location):
    """District, TA, GVH and village names, whatever level the location is stored at ("" when missing)."""
    chain = location_chain(location)
    return tuple(chain[level].name if level in chain else "" for level in LEVEL_TYPES)


def micro_catchments_by_location(gvh_ids, ta_ids):
    """{location id: [active micro-catchments]} for GVHs and TAs, two queries for any number of locations."""
    found = {}
    for model, ids in (("MicroCatchmentGVH", gvh_ids), ("MicroCatchmentTA", ta_ids)):
        if not ids:
            continue
        links = apps.get_model("location", model).objects.filter(
            location_id__in=ids, validity_to__isnull=True, micro_catchment__validity_to__isnull=True,
        ).select_related("micro_catchment")
        for link in links:
            found.setdefault(link.location_id, []).append(link.micro_catchment)
    return found


def household_micro_catchments(location, by_location):
    """The micro-catchments of both the household's GVH and its TA, by name, without repeats."""
    chain = location_chain(location)
    linked = [item for level in ("W", "D") if level in chain for item in by_location.get(chain[level].id, [])]
    return sorted({item.pk: item for item in linked}.values(), key=lambda item: item.name)


def single_primary_worker(memberships, group_id):
    """The household's only authoritative primary worker membership; None, with a warning, when there are
    several, so no report picks one of them."""
    if len(memberships) == 1:
        return memberships[0]
    if len(memberships) > 1:
        logger.warning("Group %s has %s authoritative primary workers; reporting it without a recipient",
                       group_id, len(memberships))
    return None
