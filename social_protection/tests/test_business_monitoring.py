from copy import deepcopy
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import graphene
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from individual.models import Group, Individual

from core.test_helpers import create_test_technical_user
from social_protection.apps import SocialProtectionConfig

from social_protection.business_monitoring_access import monitoring_enrolment
from social_protection.business_monitoring_answers import validate_monitoring_answers
from social_protection.business_monitoring_config import (
    effective_monitoring_form,
    validate_monitoring_configuration,
)
from social_protection.business_monitoring_schema import BusinessMonitoringQuery, SubmitBusinessMonitoringRecord
from social_protection.models import Beneficiary, BenefitPlan, BusinessMonitoringRecord, GroupBeneficiary


FIELDS = [
    {"key": "active", "label": "Active business", "type": "boolean", "required": True},
    {"key": "income", "label": "Income", "type": "decimal", "unit": "MK", "min": 0},
    {"key": "expenses", "label": "Expenses", "type": "decimal", "unit": "MK", "min": 0},
    {"key": "profit", "label": "Profit", "type": "decimal", "difference": ["income", "expenses"]},
    {
        "key": "employees", "label": "Employees", "type": "integer", "min": 0,
        "required": True, "visible_if": {"field": "active", "equals": True},
    },
]
CONFIG = {"programmes": {"123456789": {"fields": FIELDS}}}


class BusinessMonitoringConfigTest(SimpleTestCase):
    def test_configuration_and_stable_version(self):
        validate_monitoring_configuration(CONFIG, {"123456789"})
        form = effective_monitoring_form(CONFIG, "123456789")
        reordered = deepcopy(CONFIG)
        reordered["programmes"]["123456789"]["fields"][0] = dict(reversed(list(FIELDS[0].items())))
        self.assertEqual(form["version"], effective_monitoring_form(reordered, "123456789")["version"])
        reordered["programmes"]["123456789"]["fields"][0]["label"] = "New label"
        self.assertNotEqual(form["version"], effective_monitoring_form(reordered, "123456789")["version"])
        self.assertIsNone(effective_monitoring_form(CONFIG, "987654321"))

    def test_rejects_unknown_code(self):
        with self.assertRaisesMessage(ValidationError, "No active Benefit Plan"):
            validate_monitoring_configuration(CONFIG, set())

    def test_rejects_invalid_field_definitions(self):
        for field, error in (
            ({**FIELDS[4], "key": "active"}, "Duplicate field key"),
            ({**FIELDS[4], "min": 3, "max": 1}, "Minimum cannot exceed maximum"),
            ({**FIELDS[4], "visible_if": {"field": "active", "equals": 1}}, "earlier Boolean"),
            ({**FIELDS[4], "visible_if": {"field": "unknown", "equals": True}}, "reference an earlier field"),
            ({"key": "choice", "label": "Choice", "type": "choice", "choices": ["A", "A"]}, "Choices must be unique"),
        ):
            with self.subTest(field=field), self.assertRaisesMessage(ValidationError, error):
                validate_monitoring_configuration({"programmes": {"RM": {"fields": [*FIELDS[:4], field]}}})


class BusinessMonitoringAnswersTest(SimpleTestCase):
    def test_required_conditional_counts_and_exact_decimal_difference(self):
        self.assertEqual(
            validate_monitoring_answers(FIELDS, {
                "active": True, "employees": "9007199254740993", "income": "20.10", "expenses": "40.17",
            }),
            {
                "active": True, "employees": 9007199254740993, "income": "20.10",
                "expenses": "40.17", "profit": "-20.07",
            },
        )
        self.assertEqual(validate_monitoring_answers(FIELDS, {"active": False}), {"active": False})

    def test_invalid_answers_are_keyed_by_field(self):
        for submitted, error_field in (
            ({"active": 1}, "active"),
            ({"active": True}, "employees"),
            ({"active": False, "employees": 0}, "employees"),
            ({"active": True, "employees": -1}, "employees"),
            ({"active": False, "income": "NaN"}, "income"),
            ({"active": False, "profit": "10"}, "profit"),
            ({"active": False, "other": ""}, "answers"),
        ):
            with self.subTest(submitted=submitted), self.assertRaises(ValidationError) as error:
                validate_monitoring_answers(FIELDS, submitted)
            self.assertIn(error_field, error.exception.message_dict)


class BusinessMonitoringAccessTest(SimpleTestCase):
    def setUp(self):
        self.user = SimpleNamespace(is_anonymous=False, is_superuser=False, has_perms=Mock(return_value=True))

    def test_work_mode_denied_before_enrolment_lookup(self):
        with patch("social_protection.business_monitoring_access.monitoring_enabled", return_value=False):
            with self.assertRaisesMessage(PermissionDenied, "TRAINING"):
                monitoring_enrolment(self.user, uuid4(), "GROUP", ["171007"])

    def test_enrolment_uses_plan_and_beneficiary_scope(self):
        access = "social_protection.business_monitoring_access"
        enrolment_id = uuid4()
        with (
            patch(f"{access}.monitoring_enabled", return_value=True),
            patch.object(GroupBeneficiary.objects, "filter") as lookup,
            patch(f"{access}.filter_queryset_by_benefit_plan") as scope,
            patch.object(GroupBeneficiary, "get_queryset") as locations,
        ):
            locations.return_value.select_related.return_value.first.return_value = None
            with self.assertRaisesMessage(PermissionDenied, "enrolment is unavailable"):
                monitoring_enrolment(self.user, enrolment_id, "GROUP", ["171007"])
        lookup.assert_called_once_with(pk=enrolment_id, is_deleted=False, benefit_plan__is_deleted=False)
        scope.assert_called_once_with(lookup.return_value, self.user)
        locations.assert_called_once_with(scope.return_value, self.user)

    def test_graphql_uses_the_enrolment_code_and_separate_submit_permission(self):
        path = "social_protection.business_monitoring_schema"
        enrolment_id = uuid4()
        self.user.has_perms.side_effect = lambda permissions: permissions == ["171007"]
        config = {
            "business_monitoring": CONFIG,
            "gql_business_monitoring_view_perms": ["171007"],
            "gql_business_monitoring_submit_perms": ["171008"],
            "gql_business_monitoring_edit_perms": ["171009"],
            "gql_business_monitoring_delete_perms": ["171010"],
        }
        with patch(f"{path}.monitoring_configuration", return_value=config), patch(
            f"{path}.monitoring_enrolment", return_value=SimpleNamespace(
                benefit_plan=SimpleNamespace(code="123456789"),
            ),
        ) as enrolment:
            result = graphene.Schema(query=BusinessMonitoringQuery).execute(
                """
                query Form($id: UUID!) {
                  businessMonitoringForm(enrolmentId: $id, enrolmentType: GROUP) {
                    programmeCode version fields canSubmit
                  }
                }
                """,
                variable_values={"id": str(enrolment_id)},
                context_value=SimpleNamespace(user=self.user),
            )
        self.assertIsNone(result.errors)
        self.assertEqual(result.data["businessMonitoringForm"]["programmeCode"], "123456789")
        self.assertFalse(result.data["businessMonitoringForm"]["canSubmit"])
        enrolment.assert_called_once_with(self.user, enrolment_id, "GROUP", ["171007"])

@override_settings(ROW_SECURITY=False)
class BusinessMonitoringSubmissionTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_test_technical_user(username="monitoring-test-user")
        plan = BenefitPlan(code="123456789", name="Test programme", type="GROUP")
        plan.save(user=cls.user)
        group = Group(code="MONITOR1")
        group.save(user=cls.user)
        cls.enrolment = GroupBeneficiary(group=group, benefit_plan=plan, status="ACTIVE")
        cls.enrolment.save(user=cls.user)
        individual = Individual(first_name="Monitoring", last_name="Test", dob=date(1990, 1, 1))
        individual.save(user=cls.user)
        individual_plan = BenefitPlan(code="987654321", name="Individual test programme", type="INDIVIDUAL")
        individual_plan.save(user=cls.user)
        cls.individual_enrolment = Beneficiary(individual=individual, benefit_plan=individual_plan, status="ACTIVE")
        cls.individual_enrolment.save(user=cls.user)

    def setUp(self):
        configuration = {
            "business_monitoring": deepcopy(CONFIG),
            "gql_business_monitoring_view_perms": ["171007"],
            "gql_business_monitoring_submit_perms": ["171008"],
            "gql_business_monitoring_edit_perms": ["171009"],
            "gql_business_monitoring_delete_perms": ["171010"],
        }
        self.configuration = configuration
        self.submission = uuid4()
        self.version = effective_monitoring_form(CONFIG, "123456789")["version"]

    def submit(self, **updates):
        values = {
            "enrolment_id": self.enrolment.pk,
            "enrolment_type": "GROUP",
            "submission_id": self.submission,
            "period_start": date(2026, 1, 1),
            "period_end": date(2026, 1, 31),
            "form_version": self.version,
            "answers": {"active": True, "employees": 1, "income": "250.05", "expenses": "30.02"},
        }
        with (
            patch("social_protection.business_monitoring_schema.monitoring_configuration", return_value=self.configuration),
            patch("social_protection.business_monitoring_access.monitoring_enabled", return_value=True),
            patch.object(SocialProtectionConfig, "enable_benefit_plan_access_control", False),
            patch.object(type(self.user), "has_perms", return_value=True),
        ):
            return SubmitBusinessMonitoringRecord.mutate(
                None, SimpleNamespace(context=SimpleNamespace(user=self.user)), **{**values, **updates},
            )

    def test_persists_snapshot_and_retries_without_duplication(self):
        self.assertEqual(self.submit().id, self.submission)
        self.configuration["business_monitoring"]["programmes"]["123456789"]["fields"][0]["label"] = "New label"
        self.assertEqual(self.submit().id, self.submission)
        self.assertEqual(BusinessMonitoringRecord.objects.count(), 1)
        record = BusinessMonitoringRecord.objects.get()
        self.assertEqual(record.group_beneficiary, self.enrolment)
        self.assertEqual(record.submitted_by_id, self.user.pk)
        self.assertEqual(record.form["fields"][0]["label"], "Active business")
        self.assertEqual(record.answers["profit"], "220.03")
        self.assertIn("form_version", self.submit(submission_id=uuid4()).errors)

    def test_rejects_wrong_period_and_invalid_answers(self):
        self.assertIn("period_end", self.submit(period_end=date(2025, 12, 31)).errors)
        self.assertIn("employees", self.submit(answers={"active": True, "employees": -1}).errors)
        self.assertFalse(BusinessMonitoringRecord.objects.exists())

    def test_individual_records_are_scoped_to_their_enrolment(self):
        config = self.configuration["business_monitoring"]
        config["programmes"]["987654321"] = {"fields": deepcopy(FIELDS)}
        version = effective_monitoring_form(config, "987654321")["version"]
        self.submit()
        individual_id = uuid4()
        result = self.submit(
            enrolment_id=self.individual_enrolment.pk, enrolment_type="INDIVIDUAL",
            submission_id=individual_id, form_version=version,
        )
        self.assertEqual(result.id, individual_id)
        with (
            patch("social_protection.business_monitoring_schema.monitoring_configuration", return_value=self.configuration),
            patch("social_protection.business_monitoring_access.monitoring_enabled", return_value=True),
            patch.object(SocialProtectionConfig, "enable_benefit_plan_access_control", False),
            patch.object(type(self.user), "has_perms", return_value=True),
        ):
            result = graphene.Schema(query=BusinessMonitoringQuery).execute(
                """
                query Records($id: UUID!) {
                  businessMonitoringRecords(enrolmentId: $id, enrolmentType: INDIVIDUAL) {
                    id submitter form answers
                  }
                }
                """,
                variable_values={"id": str(self.individual_enrolment.pk)},
                context_value=SimpleNamespace(user=self.user),
            )
        self.assertIsNone(result.errors)
        records = result.data["businessMonitoringRecords"]
        self.assertEqual([record["id"] for record in records], [str(individual_id)])
        self.assertEqual(records[0]["submitter"], self.user.username)
        self.assertEqual(records[0]["form"]["programme_code"], "987654321")
