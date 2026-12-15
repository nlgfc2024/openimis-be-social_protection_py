from datetime import date

from django.test import SimpleTestCase, TestCase

from core.test_helpers import create_test_interactive_user
from individual.models import Group, GroupIndividual, Individual
from location.models import (
    Catchment, Location, MicroCatchment, MicroCatchmentCatchment, MicroCatchmentGVH, MicroCatchmentTA,
)
from social_protection.models import BenefitPlan, GroupBeneficiary
from social_protection.locations import location_names
from social_protection.reporting import (
    age_group, completed_years, household_enrolment_fields, household_form_number, worker_fields,
)


class AgeGroupTest(SimpleTestCase):
    def test_age_groups_follow_the_reports_requirements(self):
        cases = [(17, "Under 18"), (18, "Youth (18-35)"), (35, "Youth (18-35)"), (36, "Middle aged (36-60)"),
                 (60, "Middle aged (36-60)"), (61, "Elderly (above 60)"), (None, None)]
        for age, expected in cases:
            with self.subTest(age=age):
                self.assertEqual(age_group(age), expected)

    def test_completed_years_count_birthdays(self):
        self.assertEqual(completed_years(date(1990, 6, 15), date(2026, 6, 14)), 35)
        self.assertEqual(completed_years(date(1990, 6, 15), date(2026, 6, 15)), 36)
        self.assertIsNone(completed_years(None, date(2026, 1, 1)))
        self.assertIsNone(completed_years(date(2027, 1, 1), date(2026, 1, 1)))

    def test_kyc_is_reported_as_present_without_the_account_details(self):
        person = Individual(first_name="Ann", last_name="Banda", dob=date(1990, 1, 1), json_ext={
            "gender": "Female", "national_id": "NID1", "account_number": "123", "account_name": "Ann Banda",
            "bank": "NBM", "payment_provider_code": "NBM",
        })
        fields = worker_fields(person, on=date(2026, 12, 11))
        self.assertEqual((fields["has_kyc"], fields["payment_provider_code"]), (True, "NBM"))
        for secret in ("account_number", "account_name", "bank"):
            self.assertNotIn(secret, fields)
        person.json_ext = {"gender": "Male", "account_number": "123"}
        self.assertFalse(worker_fields(person)["has_kyc"])
        self.assertIsNone(worker_fields(None))


class HouseholdEnrolmentFieldsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_test_interactive_user(username="reportsadmin")
        location = None
        cls.levels = {}
        for location_type in ["R", "D", "W", "V"]:
            location = Location.objects.create(type=location_type, code=f"RPT-{location_type}",
                                               name=f"Report {location_type}", parent=location, audit_user_id=-1)
            cls.levels[location_type] = location
        micro = MicroCatchment.objects.create(code="MC1", name="Micro one", district=cls.levels["R"],
                                              audit_user_id=-1)
        MicroCatchmentGVH.objects.create(micro_catchment=micro, location=cls.levels["W"], audit_user_id=-1)
        catchment = Catchment.objects.create(code="C1", name="Catchment one", audit_user_id=-1)
        MicroCatchmentCatchment.objects.create(micro_catchment=micro, catchment=catchment, audit_user_id=-1)

        cls.group = Group(code="HH1", location=location, json_ext={"validation_status": "VERIFIED",
                                                                     "form_number": "F-100"})
        cls.group.save(username=cls.user.username)
        cls.worker = cls._member("Ann", {"primary_worker": True}, {"gender": "Female", "national_id": "NID1",
                                                                     "account_number": "1", "bank": "NBM"})
        cls._member("Ben", {}, {"gender": "Male"})
        # Adding members rebuilds the household's json_ext from its head; set the validated state afterwards
        Group.objects.filter(pk=cls.group.pk).update(json_ext={"validation_status": "VERIFIED", "form_number": "F-100"})
        cls.group.refresh_from_db()
        plan = BenefitPlan(code="PH1", name="Phase one", type="GROUP")
        plan.save(username=cls.user.username)
        cls.enrolment = GroupBeneficiary(group=cls.group, benefit_plan=plan, status="ACTIVE")
        cls.enrolment.save(username=cls.user.username)

    @classmethod
    def _member(cls, name, membership, person):
        individual = Individual(first_name=name, last_name="Phiri", dob=date(1996, 1, 1), json_ext=person)
        individual.save(username=cls.user.username)
        GroupIndividual(group=cls.group, individual=individual, json_ext=membership).save(username=cls.user.username)
        return individual

    def test_household_enrolment_fields(self):
        fields = household_enrolment_fields(self.enrolment, on=date(2026, 12, 11))

        self.assertEqual(fields["household"], {"code": "HH1", "form_number": "F-100"})
        location = fields["location"]
        self.assertEqual({level: location[level]["code"] for level in ("district", "ta", "gvh", "village")},
                         {"district": "RPT-R", "ta": "RPT-D", "gvh": "RPT-W", "village": "RPT-V"})
        self.assertEqual((location["micro_catchments"], location["catchments"]), (["Micro one"], ["Catchment one"]))
        worker = fields["primary_worker"]
        self.assertEqual((worker["first_name"], worker["gender"], worker["age"], worker["age_group"]),
                         ("Ann", "Female", 30, "Youth (18-35)"))
        self.assertEqual((worker["national_id"], worker["has_kyc"]), ("NID1", True))

    def test_form_number_falls_back_to_the_household_code(self):
        self.assertEqual(household_form_number(self.group, self.worker), "F-100")
        Group.objects.filter(pk=self.group.pk).update(json_ext={})
        self.group.refresh_from_db()

        self.assertEqual(household_form_number(self.group, self.worker), "HH1")
        self.assertIsNone(household_form_number(None, self.worker))

    def test_a_household_without_a_primary_worker_has_none(self):
        GroupIndividual.objects.filter(individual=self.worker).update(json_ext={})

        self.assertIsNone(household_enrolment_fields(self.enrolment)["primary_worker"])

    def test_ages_default_to_the_enrolment_date(self):
        enrolled_on = self.enrolment.date_created.date()
        worker = household_enrolment_fields(self.enrolment)["primary_worker"]

        self.assertEqual(worker["age"], completed_years(date(1996, 1, 1), enrolled_on))

    def test_micro_catchments_come_from_both_the_gvh_and_the_ta(self):
        ta_micro = MicroCatchment.objects.create(code="MC0", name="Micro zero", district=self.levels["R"],
                                                 audit_user_id=-1)
        MicroCatchmentTA.objects.create(micro_catchment=ta_micro, location=self.levels["D"], audit_user_id=-1)

        location = household_enrolment_fields(self.enrolment)["location"]

        self.assertEqual(location["micro_catchments"], ["Micro one", "Micro zero"])

    def test_several_primary_workers_leave_the_household_without_one(self):
        second = self._member("Cara", {"primary_worker": True}, {"gender": "Female"})
        Group.objects.filter(pk=self.group.pk).update(json_ext={"validation_status": "VERIFIED"})

        with self.assertLogs("social_protection.locations", level="WARNING"):
            self.assertIsNone(household_enrolment_fields(self.enrolment)["primary_worker"])
        self.assertTrue(second.pk)

    def test_location_names_follow_the_levels(self):
        self.assertEqual(location_names(self.levels["V"]), ("Report R", "Report D", "Report W", "Report V"))
        self.assertEqual(location_names(self.levels["D"]), ("Report R", "Report D", "", ""))
        self.assertEqual(location_names(None), ("", "", "", ""))

