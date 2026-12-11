import logging

from django.apps import apps
from django.conf import settings

logger = logging.getLogger(__name__)

is_unit_test_env = getattr(settings, 'IS_UNIT_TEST_ENV', False)

# Check if the 'opensearch_reports' app is in INSTALLED_APPS
if 'opensearch_reports' in apps.app_configs and not is_unit_test_env:
    from kombu.exceptions import OperationalError as BrokerOperationalError
    from opensearchpy.exceptions import OpenSearchException
    from opensearch_reports.service import BaseSyncDocument
    from django_opensearch_dsl import fields as opensearch_fields
    from django_opensearch_dsl.registries import registry
    from social_protection.models import Beneficiary, BenefitPlan, GroupBeneficiary
    from social_protection.reporting import household_enrolment_fields
    from individual.models import Group, GroupIndividual, Individual

    @registry.register_document
    class BeneficiaryDocument(BaseSyncDocument):
        DASHBOARD_NAME = 'Beneficiary'

        benefit_plan = opensearch_fields.ObjectField(properties={
            'code': opensearch_fields.KeywordField(),
            'name': opensearch_fields.KeywordField(),
        })
        individual = opensearch_fields.ObjectField(properties={
            'first_name': opensearch_fields.KeywordField(),
            'last_name': opensearch_fields.KeywordField(),
            'dob': opensearch_fields.DateField(),
        })
        status = opensearch_fields.KeywordField(fields={
            'status_key': opensearch_fields.KeywordField()}
        )
        date_created = opensearch_fields.DateField()
        json_ext = opensearch_fields.ObjectField()

        class Index:
            name = 'beneficiary'
            settings = {
                'number_of_shards': 1,
                'number_of_replicas': 0
            }
            auto_refresh = True

        class Django:
            model = Beneficiary
            related_models = [BenefitPlan, Individual]
            fields = [
                'id'
            ]
            queryset_pagination = 5000

        def bulk(self, actions, using=None, from_celery=False, **kwargs):
            try:
                return super().bulk(
                    actions,
                    using=using,
                    from_celery=from_celery,
                    **kwargs,
                )
            except (
                BrokerOperationalError,
                OpenSearchException,
                ConnectionError,
                TimeoutError,
                OSError,
            ):
                # Search indexing is secondary to the database transaction.
                # A stopped Celery broker must not roll back an approved Phase
                # update (or any other beneficiary-related database change).
                logger.warning(
                    "Unable to queue beneficiary OpenSearch synchronization; "
                    "the database change will still be committed.",
                    exc_info=True,
                )
                return None

        def get_instances_from_related(self, related_instance):
            if isinstance(related_instance, BenefitPlan):
                return Beneficiary.objects.filter(benefit_plan=related_instance)
            elif isinstance(related_instance, Individual):
                return Beneficiary.objects.filter(individual=related_instance)

        def prepare_json_ext(self, instance):
            json_ext_data = instance.json_ext
            json_data = self.__flatten_dict(json_ext_data)
            return json_data

        def __flatten_dict(self, d, parent_key='', sep='__'):
            items = {}
            for k, v in d.items():
                new_key = f"{parent_key}{sep}{k}" if parent_key else k
                if isinstance(v, dict):
                    items.update(self.__flatten_dict(v, new_key, sep=sep))
                else:
                    items[new_key] = v
            return items

    def _person(**extra):
        return opensearch_fields.ObjectField(properties={
            'code': opensearch_fields.KeywordField(), 'name': opensearch_fields.KeywordField(), **extra,
        })

    @registry.register_document
    class GroupBeneficiaryDocument(BaseSyncDocument):
        """A household enrolled in a Phase, with its location and primary worker, for the PWP reports."""
        DASHBOARD_NAME = 'Household enrolment'

        benefit_plan = opensearch_fields.ObjectField(properties={
            'code': opensearch_fields.KeywordField(),
            'name': opensearch_fields.KeywordField(),
        })
        status = opensearch_fields.KeywordField()
        date_created = opensearch_fields.DateField()
        household = opensearch_fields.ObjectField(properties={
            'code': opensearch_fields.KeywordField(),
            'form_number': opensearch_fields.KeywordField(),
        })
        location = opensearch_fields.ObjectField(properties={
            'district': _person(), 'ta': _person(), 'gvh': _person(), 'village': _person(),
            'micro_catchments': opensearch_fields.KeywordField(),
            'catchments': opensearch_fields.KeywordField(),
        })
        primary_worker = opensearch_fields.ObjectField(properties={
            'first_name': opensearch_fields.KeywordField(),
            'last_name': opensearch_fields.KeywordField(),
            'gender': opensearch_fields.KeywordField(),
            'dob': opensearch_fields.DateField(),
            'age': opensearch_fields.IntegerField(),
            'age_group': opensearch_fields.KeywordField(),
            'national_id': opensearch_fields.KeywordField(),
            'has_kyc': opensearch_fields.BooleanField(),
            'payment_provider_code': opensearch_fields.KeywordField(),
        })

        class Index:
            name = 'group_beneficiary'
            settings = {
                'number_of_shards': 1,
                'number_of_replicas': 0
            }
            auto_refresh = True

        class Django:
            model = GroupBeneficiary
            related_models = [BenefitPlan, Group, GroupIndividual, Individual]
            fields = [
                'id'
            ]
            queryset_pagination = 5000

        def get_queryset(self, *args, **kwargs):
            return super().get_queryset(*args, **kwargs).filter(is_deleted=False).select_related(
                'benefit_plan', 'group__location__parent__parent__parent',
            )

        def bulk(self, actions, using=None, from_celery=False, **kwargs):
            try:
                return super().bulk(actions, using=using, from_celery=from_celery, **kwargs)
            except (BrokerOperationalError, OpenSearchException, ConnectionError, TimeoutError, OSError):
                # As for beneficiaries: indexing must not roll back the database change
                logger.warning("Unable to queue household enrolment OpenSearch synchronization; "
                               "the database change will still be committed.", exc_info=True)
                return None

        def get_instances_from_related(self, related_instance):
            if isinstance(related_instance, BenefitPlan):
                return GroupBeneficiary.objects.filter(benefit_plan=related_instance)
            if isinstance(related_instance, Group):
                return GroupBeneficiary.objects.filter(group=related_instance)
            if isinstance(related_instance, GroupIndividual):
                return GroupBeneficiary.objects.filter(group_id=related_instance.group_id)
            if isinstance(related_instance, Individual):
                return GroupBeneficiary.objects.filter(group__groupindividuals__individual=related_instance)

        def _report_fields(self, instance):
            # One computation per document, shared by the three prepare_* methods
            cached = getattr(instance, '_report_fields', None)
            if cached is None:
                cached = instance._report_fields = household_enrolment_fields(instance)
            return cached

        def prepare_household(self, instance):
            return self._report_fields(instance)['household']

        def prepare_location(self, instance):
            return self._report_fields(instance)['location']

        def prepare_primary_worker(self, instance):
            return self._report_fields(instance)['primary_worker']
