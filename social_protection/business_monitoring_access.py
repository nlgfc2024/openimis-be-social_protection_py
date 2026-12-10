"""Access checks shared by the Business Monitoring API."""

from django.apps import apps
from django.core.exceptions import PermissionDenied

from social_protection.apps import DEFAULT_CONFIG
from social_protection.benefit_plan_access import filter_queryset_by_benefit_plan
from social_protection.models import Beneficiary, GroupBeneficiary


def monitoring_configuration():
    from core.models import ModuleConfiguration

    return ModuleConfiguration.get_or_default("social_protection", {
        key: DEFAULT_CONFIG[key] for key in (
            "business_monitoring",
            "gql_business_monitoring_view_perms",
            "gql_business_monitoring_submit_perms",
            "gql_business_monitoring_edit_perms",
            "gql_business_monitoring_delete_perms",
        )
    })


def monitoring_enabled():
    return (
        apps.is_installed("project_social_protection")
        and apps.get_app_config("project_social_protection").project_type == "TRAINING"
    )


def can_monitor(user, permissions):
    return bool(
        user and not user.is_anonymous
        and (getattr(user, "is_superuser", False) or (permissions and user.has_perms(permissions)))
    )


def monitoring_enrolment(user, enrolment_id, enrolment_type, permission):
    if not monitoring_enabled():
        raise PermissionDenied("Business Monitoring is available only in TRAINING deployments.")

    if not can_monitor(user, permission):
        raise PermissionDenied("Business Monitoring permission is required.")

    enrolment_model = {"INDIVIDUAL": Beneficiary, "GROUP": GroupBeneficiary}[enrolment_type]
    queryset = enrolment_model.objects.filter(
        pk=enrolment_id, is_deleted=False, benefit_plan__is_deleted=False,
    )
    queryset = filter_queryset_by_benefit_plan(queryset, user)
    enrolment = enrolment_model.get_queryset(queryset, user).select_related("benefit_plan").first()
    if enrolment is None:
        raise PermissionDenied("The Benefit Plan enrolment is unavailable.")
    return enrolment
