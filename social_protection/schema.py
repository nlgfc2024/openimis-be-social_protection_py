import graphene
import pandas as pd

from django.contrib.auth.models import AnonymousUser
from django.db.models import (
    Q, Case, When, BooleanField, Value, OuterRef, Subquery
)
from django.core.exceptions import PermissionDenied, ValidationError
from individual.models import GroupIndividual

from django.utils.translation import gettext as _
from core.custom_filters import CustomFilterWizardStorage
from core.gql_queries import ValidationMessageGQLType
from core.schema import OrderedDjangoFilterConnectionField
from core.services import wait_for_mutation
from core.utils import append_validity_filter, validate_json_schema
from social_protection.apps import SocialProtectionConfig
from social_protection.business_monitoring_schema import (
    BusinessMonitoringQuery, DeleteBusinessMonitoringRecord, SubmitBusinessMonitoringRecord,
    UpdateBusinessMonitoringRecord,
)
from social_protection.gql_mutations import (
    CreateBenefitPlanMutation,
    UpdateBenefitPlanMutation,
    DeleteBenefitPlanMutation,
    UndoDeleteBenefitPlanMutation,
    CloseBenefitPlanMutation,
    CreateBeneficiaryMutation,
    UpdateBeneficiaryMutation,
    DeleteBeneficiaryMutation,
    CreateGroupBeneficiaryMutation,
    UpdateGroupBeneficiaryMutation,
    DeleteGroupBeneficiaryMutation,
    AssignBenefitPlanUserMutation,
    RevokeBenefitPlanUserAccessMutation,
)
from social_protection.gql_queries import (
    BenefitPlanGQLType,
    BeneficiaryGQLType, GroupBeneficiaryGQLType,
    BenefitPlanDataUploadQGLType, BenefitPlanSchemaFieldsGQLType,
    BenefitPlanHistoryGQLType, annotate_group_beneficiary_primary_recipient,
    UserBenefitPlanAccessGQLType,
)
from social_protection.benefit_plan_access import (
    filter_queryset_by_benefit_plan,
    require_benefit_plan_assignment_management,
    require_benefit_plan_assignment_management_permission,
)
from social_protection.export_mixin import ExportableSocialProtectionQueryMixin
from social_protection.models import (
    BenefitPlan,
    Beneficiary,
    GroupBeneficiary,
    BenefitPlanDataUploadRecords,
    UserBenefitPlanAccess,
)
from social_protection.validation import (
    validate_bf_unique_code,
    validate_bf_unique_name,
)
import graphene_django_optimizer as gql_optimizer
from location.apps import LocationConfig
from location.models import Location
from location.models import MicroCatchmentGVH, MicroCatchmentTA


def patch_details(beneficiary_df: pd.DataFrame):
    # Transform extension to DF columns
    df_unfolded = pd.json_normalize(beneficiary_df['json_ext'])
    # Merge unfolded DataFrame with the original DataFrame
    df_final = pd.concat([beneficiary_df, df_unfolded], axis=1)
    df_final = df_final.drop('json_ext', axis=1)
    return df_final


class BfTypeEnum(graphene.Enum):
    INDIVIDUAL = BenefitPlan.BenefitPlanType.INDIVIDUAL_TYPE
    GROUP = BenefitPlan.BenefitPlanType.GROUP_TYPE


class Query(ExportableSocialProtectionQueryMixin, BusinessMonitoringQuery):
    export_patches = {
        'beneficiary': [
            patch_details
        ],
        'group_beneficiary': [
            patch_details
        ]
    }
    exportable_fields = ['beneficiary', 'group_beneficiary']
    module_name = "social_protection"
    object_type = "BenefitPlan"

    benefit_plan = OrderedDjangoFilterConnectionField(
        BenefitPlanGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        dateValidFrom__Gte=graphene.DateTime(),
        dateValidTo__Lte=graphene.DateTime(),
        applyDefaultValidityFilter=graphene.Boolean(),
        client_mutation_id=graphene.String(),
        individual_id=graphene.String(),
        group_id=graphene.String(),
        beneficiary_status=graphene.String(),
        search=graphene.String(),
        sort_alphabetically=graphene.Boolean(),
    )
    beneficiary = OrderedDjangoFilterConnectionField(
        BeneficiaryGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        dateValidFrom__Gte=graphene.DateTime(),
        dateValidTo__Lte=graphene.DateTime(),
        parent_location=graphene.String(),
        parent_location_level=graphene.Int(),
        # improved version of parent_location + parent_location_level query
        village_or_child_of=graphene.Int(),
        applyDefaultValidityFilter=graphene.Boolean(),
        client_mutation_id=graphene.String(),
        customFilters=graphene.List(of_type=graphene.String),
        micro_catchment_uuid=graphene.String(),
    )
    group_beneficiary = OrderedDjangoFilterConnectionField(
        GroupBeneficiaryGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        dateValidFrom__Gte=graphene.DateTime(),
        dateValidTo__Lte=graphene.DateTime(),
        parent_location=graphene.String(),
        parent_location_level=graphene.Int(),
        # improved version of parent_location + parent_location_level query
        village_or_child_of=graphene.Int(),
        applyDefaultValidityFilter=graphene.Boolean(),
        client_mutation_id=graphene.String(),
        customFilters=graphene.List(of_type=graphene.String),
        micro_catchment_uuid=graphene.String(),
        group_primary_recipient_first_name_icontains=graphene.String(
            name="group_PrimaryRecipient_FirstName_Icontains",
        ),
        group_primary_recipient_last_name_icontains=graphene.String(
            name="group_PrimaryRecipient_LastName_Icontains",
        ),
        group_primary_recipient_dob_gte=graphene.Date(
            name="group_PrimaryRecipient_Dob_Gte",
        ),
        # Used by the Phase beneficiary-list export. It is deliberately not a
        # queryset filter: it only controls the number of rows in the workbook.
        phase_beneficiary_summary_only=graphene.Boolean(),
    )

    beneficiary_data_upload_history = OrderedDjangoFilterConnectionField(
        BenefitPlanDataUploadQGLType,
        orderBy=graphene.List(of_type=graphene.String),
        dateValidFrom__Gte=graphene.DateTime(),
        dateValidTo__Lte=graphene.DateTime(),
        applyDefaultValidityFilter=graphene.Boolean(),
        client_mutation_id=graphene.String()
    )

    bf_code_validity = graphene.Field(
        ValidationMessageGQLType,
        bf_code=graphene.String(required=True),
        description="Checks that the specified Benefit Plan code is valid"
    )
    bf_name_validity = graphene.Field(
        ValidationMessageGQLType,
        bf_name=graphene.String(required=True),
        description="Checks that the specified Benefit Plan name is valid"
    )
    bf_schema_validity = graphene.Field(
        ValidationMessageGQLType,
        bf_schema=graphene.String(required=True),
        description="Checks that the specified Benefit Plan schema is valid"
    )
    benefit_plan_schema_field = graphene.Field(
        BenefitPlanSchemaFieldsGQLType,
        bf_type=graphene.Argument(BfTypeEnum),
        description="Endpoint for getting all fields from all BF schemas"
    )
    benefit_plan_history = OrderedDjangoFilterConnectionField(
        BenefitPlanHistoryGQLType,
        orderBy=graphene.List(of_type=graphene.String),
        dateValidFrom__Gte=graphene.DateTime(),
        dateValidTo__Lte=graphene.DateTime(),
        applyDefaultValidityFilter=graphene.Boolean(),
        client_mutation_id=graphene.String(),
        individual_id=graphene.String(),
        group_id=graphene.String(),
        beneficiary_status=graphene.String(),
        search=graphene.String(),
        sort_alphabetically=graphene.Boolean(),
    )
    benefit_plan_user_access = OrderedDjangoFilterConnectionField(
        UserBenefitPlanAccessGQLType,
        benefit_plan_id=graphene.UUID(required=True),
        orderBy=graphene.List(of_type=graphene.String),
    )


    def resolve_bf_code_validity(self, info, **kwargs):
        perms = SocialProtectionConfig.gql_benefit_plan_search_perms
        if not info.context.user.has_perms(perms):
            raise PermissionDenied(_("unauthorized"))
        errors = validate_bf_unique_code(kwargs['bf_code'])
        if errors:
            return ValidationMessageGQLType(
                False, error_message=errors[0]['message']
            )
        else:
            return ValidationMessageGQLType(True)

    def resolve_benefit_plan_user_access(self, info, benefit_plan_id, **kwargs):
        require_benefit_plan_assignment_management_permission(
            info.context.user,
        )
        if not BenefitPlan.objects.filter(
            id=benefit_plan_id,
            is_deleted=False,
        ).exists():
            raise ValidationError("mutation.benefit_plan_not_found")
        require_benefit_plan_assignment_management(
            info.context.user,
            benefit_plan_id,
        )
        return UserBenefitPlanAccess.objects.filter(
            benefit_plan_id=benefit_plan_id,
            is_deleted=False,
        ).select_related(
            "user",
            "user__i_user",
            "user__officer",
            "user__claim_admin",
            "user__t_user",
        ).order_by("user__username")

    def resolve_bf_name_validity(self, info, **kwargs):
        perms = SocialProtectionConfig.gql_benefit_plan_search_perms
        if not info.context.user.has_perms(perms):
            raise PermissionDenied(_("unauthorized"))
        errors = validate_bf_unique_name(kwargs['bf_name'])
        if errors:
            return ValidationMessageGQLType(
                False, error_message=errors[0]['message']
            )
        else:
            return ValidationMessageGQLType(True)

    def resolve_bf_schema_validity(self, info, **kwargs):
        perms = SocialProtectionConfig.gql_benefit_plan_search_perms
        if not info.context.user.has_perms(perms):
            raise PermissionDenied(_("unauthorized"))
        errors = validate_json_schema(kwargs['bf_schema'])
        if errors:
            return ValidationMessageGQLType(
                False, error_message=errors[0]['message']
            )
        else:
            return ValidationMessageGQLType(True)

    def resolve_benefit_plan(self, info, **kwargs):
        filters = append_validity_filter(**kwargs)

        search = kwargs.get("search", None)
        if search:
            search_terms = search.split(' ')
            search_queries = Q()
            for term in search_terms:
                search_queries |= (
                    Q(code__icontains=term) | Q(name__icontains=term)
                )
            filters.append(search_queries)

        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(
                Q(mutations__mutation__client_mutation_id=client_mutation_id)
            )

        individual_id = kwargs.get("individual_id", None)
        if individual_id:
            individual_filter = (
                Q(beneficiary__individual__id=individual_id)
                | Q(groupbeneficiary__group__groupindividuals__individual__id=individual_id)  # noqa: E501
            )
            filters.append(Q(individual_filter))

        group_id = kwargs.get("group_id", None)
        if group_id:
            filters.append(Q(groupbeneficiary__group__id=group_id))

        beneficiary_status = kwargs.get("beneficiary_status", None)
        if beneficiary_status:
            filters.append(
                Q(beneficiary__status=beneficiary_status)
                | Q(groupbeneficiary__status=beneficiary_status)
            )

        Query._check_permissions(
            info.context.user,
            SocialProtectionConfig.gql_benefit_plan_search_perms
        )

        query = filter_queryset_by_benefit_plan(
            BenefitPlan.objects.filter(*filters),
            info.context.user,
            "id",
        )

        sort_alphabetically = kwargs.get("sort_alphabetically", None)
        if sort_alphabetically:
            query = query.order_by('code')
        return gql_optimizer.query(query, info)

    def resolve_beneficiary(self, info, **kwargs):
        def _build_filters(info, **kwargs):
            filters = append_validity_filter(**kwargs)

            client_mutation_id = kwargs.get("client_mutation_id")
            if client_mutation_id:
                mutation_filter = Q(
                    mutations__mutation__client_mutation_id=client_mutation_id
                )
                filters.append(mutation_filter)

            Query._check_permissions(
                info.context.user,
                SocialProtectionConfig.gql_beneficiary_search_perms
            )
            return filters

        def _apply_custom_filters(query, **kwargs):
            custom_filters = kwargs.get("customFilters")
            if custom_filters:
                query = CustomFilterWizardStorage \
                    .build_custom_filters_queryset(
                        Query.module_name,
                        Query.object_type,
                        custom_filters,
                        query
                    )
            return query

        def _get_eligible_uuids(query, info, **kwargs):
            status = kwargs.get("status")
            benefit_plan_id = kwargs.get("benefit_plan__id")
            default_results = (set(), False)

            if not status or not benefit_plan_id:
                return default_results

            bp = filter_queryset_by_benefit_plan(
                BenefitPlan.objects.filter(id=benefit_plan_id),
                info.context.user,
                "id",
            ).first()
            if not bp:
                return default_results

            advanced = (bp.json_ext or {}).get('advanced_criteria', {})
            eligibility_filters = advanced.get(status)
            if not eligibility_filters:
                return default_results

            query_eligible = CustomFilterWizardStorage \
                .build_custom_filters_queryset(
                    Query.module_name,
                    Query.object_type,
                    eligibility_filters,
                    query
                )
            eligible_beneficiaries = gql_optimizer.query(query_eligible, info)
            eligible_uuids = set(
                eligible_beneficiaries.values_list('uuid', flat=True)
            )
            return eligible_uuids, True

        def _annotate_is_eligible(query, eligible_uuids, check_performed):
            return query.annotate(
                is_eligible=Case(
                    When(uuid__in=eligible_uuids, then=Value(True)),
                    When(
                        ~Q(uuid__in=eligible_uuids) & Value(check_performed),
                        then=Value(False)
                    ),
                    default=Value(None),
                    output_field=BooleanField()
                )
            )

        filters = _build_filters(info, **kwargs)

        micro_catchment_uuid = kwargs.get("micro_catchment_uuid")
        if micro_catchment_uuid:
            gvh_uuids = MicroCatchmentGVH.objects.filter(
                micro_catchment__uuid=micro_catchment_uuid,
                validity_to__isnull=True,
                micro_catchment__validity_to__isnull=True,
            ).values_list("location__uuid", flat=True)
            catchment_filter = Q(pk__in=[])
            for gvh_uuid in gvh_uuids:
                catchment_filter |= Query._get_location_filters(gvh_uuid, 2, prefix="individual__")
            ta_uuids = MicroCatchmentTA.objects.filter(
                micro_catchment__uuid=micro_catchment_uuid,
                validity_to__isnull=True,
                micro_catchment__validity_to__isnull=True,
            ).values_list("location__uuid", flat=True)
            for ta_uuid in ta_uuids:
                catchment_filter |= Query._get_location_filters(ta_uuid, 1, prefix="individual__")
            filters.append(catchment_filter)

        parent_location = kwargs.get('parent_location')
        parent_location_level = kwargs.get('parent_location_level')
        if parent_location is not None and parent_location_level is not None:
            filters.append(Query._get_location_filters(
                parent_location, parent_location_level, prefix='individual__'
            ))

        location_id = kwargs.pop("village_or_child_of", None)
        if location_id is not None:
            filters.append(
                Query._get_location_filters_v2(location_id, 'individual')
            )

        query = Beneficiary.get_queryset(None, info.context.user)
        query = _apply_custom_filters(query.filter(*filters), **kwargs)

        eligible_uuids, check_performed = _get_eligible_uuids(
            query, info, **kwargs
        )
        query = _annotate_is_eligible(query, eligible_uuids, check_performed)

        return gql_optimizer.query(query, info)

    def resolve_group_beneficiary(self, info, **kwargs):
        def _build_filters(info, **kwargs):
            filters = append_validity_filter(**kwargs)

            client_mutation_id = kwargs.get("client_mutation_id")
            if client_mutation_id:
                mutation_filter = Q(
                    mutations__mutation__client_mutation_id=client_mutation_id
                )
                filters.append(mutation_filter)

            Query._check_permissions(
                info.context.user,
                SocialProtectionConfig.gql_beneficiary_search_perms
            )
            return filters

        def _apply_custom_filters(query, **kwargs):
            custom_filters = kwargs.get("customFilters")
            if custom_filters:
                query = CustomFilterWizardStorage \
                    .build_custom_filters_queryset(
                        Query.module_name,
                        Query.object_type,
                        custom_filters,
                        query,
                        "group__groupindividuals__individual",
                    )
            return query

        def _get_eligible_group_uuids(query, info, **kwargs):
            status = kwargs.get("status")
            benefit_plan_id = kwargs.get("benefit_plan__id")
            default_results = (set(), False)

            if not status or not benefit_plan_id:
                return default_results

            bp = filter_queryset_by_benefit_plan(
                BenefitPlan.objects.filter(id=benefit_plan_id),
                info.context.user,
                "id",
            ).first()
            if not bp:
                return default_results

            advanced = (bp.json_ext or {}).get('advanced_criteria', {})
            eligibility_filters = advanced.get(status)
            if not eligibility_filters:
                return default_results

            query_eligible = CustomFilterWizardStorage \
                .build_custom_filters_queryset(
                    Query.module_name,
                    Query.object_type,
                    eligibility_filters,
                    query,
                    "group__groupindividuals__individual",
                )
            eligible_group_beneficiaries = gql_optimizer.query(
                query_eligible, info
            )
            eligible_group_uuids = set(
                eligible_group_beneficiaries.values_list('uuid', flat=True)
            )
            return eligible_group_uuids, True

        def _annotate_is_eligible(query, eligible_uuids, check_performed):
            return query.annotate(
                is_eligible=Case(
                    When(uuid__in=eligible_uuids, then=Value(True)),
                    When(
                        ~Q(uuid__in=eligible_uuids) & Value(check_performed),
                        then=Value(False)
                    ),
                    default=Value(None),
                    output_field=BooleanField()
                )
            )

        filters = _build_filters(info, **kwargs)

        micro_catchment_uuid = kwargs.get("micro_catchment_uuid")
        if micro_catchment_uuid:
            gvh_uuids = MicroCatchmentGVH.objects.filter(
                micro_catchment__uuid=micro_catchment_uuid,
                validity_to__isnull=True,
                micro_catchment__validity_to__isnull=True,
            ).values_list("location__uuid", flat=True)
            catchment_filter = Q(pk__in=[])
            for gvh_uuid in gvh_uuids:
                catchment_filter |= Query._get_location_filters(gvh_uuid, 2, prefix="group__")
            ta_uuids = MicroCatchmentTA.objects.filter(
                micro_catchment__uuid=micro_catchment_uuid,
                validity_to__isnull=True,
                micro_catchment__validity_to__isnull=True,
            ).values_list("location__uuid", flat=True)
            for ta_uuid in ta_uuids:
                catchment_filter |= Query._get_location_filters(ta_uuid, 1, prefix="group__")
            filters.append(catchment_filter)

        parent_location = kwargs.get('parent_location')
        parent_location_level = kwargs.get('parent_location_level')
        if parent_location is not None and parent_location_level is not None:
            filters.append(Query._get_location_filters(
                parent_location, parent_location_level, prefix='group__'
            ))

        location_id = kwargs.pop("village_or_child_of", None)
        if location_id is not None:
            filters.append(
                Query._get_location_filters_v2(location_id, 'group')
            )

        query = GroupBeneficiary.get_queryset(None, info.context.user)
        query = _apply_custom_filters(query.filter(*filters), **kwargs)
        query = annotate_group_beneficiary_primary_recipient(query)
        for argument, lookup in (
            (
                "group_primary_recipient_first_name_icontains",
                "primary_recipient_first_name__icontains",
            ),
            (
                "group_primary_recipient_last_name_icontains",
                "primary_recipient_last_name__icontains",
            ),
            ("group_primary_recipient_dob_gte", "primary_recipient_dob__gte"),
        ):
            value = kwargs.get(argument)
            if value not in (None, ""):
                query = query.filter(**{lookup: value})

        eligible_group_uuids, check_performed = _get_eligible_group_uuids(
            query, info, **kwargs
        )
        query = _annotate_is_eligible(
            query, eligible_group_uuids, check_performed
        )

        # Annotate head fields for ordering support
        head_subquery = GroupIndividual.objects.filter(
            group_id=OuterRef('group_id'),
            role=GroupIndividual.Role.HEAD,
            is_deleted=False
        )
        query = query.annotate(
            head_first_name=Subquery(
                head_subquery.values('individual__first_name')[:1]
            ),
            head_last_name=Subquery(
                head_subquery.values('individual__last_name')[:1]
            ),
            head_dob=Subquery(head_subquery.values('individual__dob')[:1]),
        )

        return gql_optimizer.query(query, info)

    def resolve_awaiting_beneficiary(self, info, **kwargs):
        filters = append_validity_filter(**kwargs)

        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(
                Q(mutations__mutation__client_mutation_id=client_mutation_id)
            )

        Query._check_permissions(
            info.context.user,
            SocialProtectionConfig.gql_beneficiary_search_perms
        )
        query = GroupBeneficiary.get_queryset(
            GroupBeneficiary.objects.filter(*filters),
            info.context.user,
        )
        return gql_optimizer.query(query, info)

    def resolve_beneficiary_data_upload_history(self, info, **kwargs):
        filters = append_validity_filter(**kwargs)

        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(
                Q(mutations__mutation__client_mutation_id=client_mutation_id)
            )

        Query._check_permissions(
            info.context.user,
            SocialProtectionConfig.gql_beneficiary_search_perms
        )
        query = filter_queryset_by_benefit_plan(
            BenefitPlanDataUploadRecords.objects.filter(*filters),
            info.context.user,
        )
        return gql_optimizer.query(query, info)

    def resolve_benefit_plan_schema_field(self, info, **kwargs):
        filters = append_validity_filter(**kwargs)

        Query._check_permissions(
            info.context.user,
            SocialProtectionConfig.gql_schema_search_perms
        )

        bf_type = kwargs.get("bf_type", None)
        if bf_type:
            filters.append(Q(type=bf_type))

        query = filter_queryset_by_benefit_plan(
            BenefitPlan.objects.filter(*filters),
            info.context.user,
            "id",
        )
        return gql_optimizer.query(query, info)

    @staticmethod
    def _check_permissions(user, permission):
        is_anon = type(user) is AnonymousUser
        if is_anon or not user.id or not user.has_perms(permission):
            raise PermissionError("Unauthorized")

    def resolve_benefit_plan_history(self, info, **kwargs):
        filters = append_validity_filter(**kwargs)

        search = kwargs.get("search", None)
        if search:
            search_terms = search.split(' ')
            search_queries = Q()
            for term in search_terms:
                search_queries |= (
                    Q(code__icontains=term) | Q(name__icontains=term)
                )
            filters.append(search_queries)

        client_mutation_id = kwargs.get("client_mutation_id", None)
        if client_mutation_id:
            wait_for_mutation(client_mutation_id)
            filters.append(
                Q(mutations__mutation__client_mutation_id=client_mutation_id)
            )

        individual_id = kwargs.get("individual_id", None)
        if individual_id:
            filters.append(Q(beneficiary__individual__id=individual_id))

        group_id = kwargs.get("group_id", None)
        if group_id:
            filters.append(Q(groupbeneficiary__group__id=group_id))

        beneficiary_status = kwargs.get("beneficiary_status", None)
        if beneficiary_status:
            filters.append(
                Q(beneficiary__status=beneficiary_status)
                | Q(groupbeneficiary__status=beneficiary_status)
            )

        Query._check_permissions(
            info.context.user,
            SocialProtectionConfig.gql_benefit_plan_search_perms
        )

        query = filter_queryset_by_benefit_plan(
            BenefitPlan.history.filter(*filters),
            info.context.user,
            "id",
        )

        sort_alphabetically = kwargs.get("sort_alphabetically", None)
        if sort_alphabetically:
            query = query.order_by('code')
        return gql_optimizer.query(query, info)

    @staticmethod
    def _get_location_filters(parent_location, parent_location_level,
                              prefix=""):
        query_key = "uuid"
        loc_types_len = len(LocationConfig.location_types)
        for i in range(loc_types_len - parent_location_level - 1):
            query_key = "parent__" + query_key
        query_key = prefix + "location__" + query_key
        return Q(**{query_key: parent_location})

    @staticmethod
    def _get_location_filters_v2(location_id, prefix):
        children = Location.objects.children(location_id, loc_type="V")
        village_ids = [v.id for v in children]
        root = Location.objects.get(id=location_id)
        if root.type == "V":
            village_ids.append(root.id)
        query_key = prefix + "__location_id__in"
        return Q(**{query_key: village_ids})

class Mutation(graphene.ObjectType):
    submit_business_monitoring_record = SubmitBusinessMonitoringRecord.Field()
    update_business_monitoring_record = UpdateBusinessMonitoringRecord.Field()
    delete_business_monitoring_record = DeleteBusinessMonitoringRecord.Field()
    create_benefit_plan = CreateBenefitPlanMutation.Field()
    update_benefit_plan = UpdateBenefitPlanMutation.Field()
    delete_benefit_plan = DeleteBenefitPlanMutation.Field()
    undo_delete_benefit_plan = UndoDeleteBenefitPlanMutation.Field()
    close_benefit_plan = CloseBenefitPlanMutation.Field()
    assign_benefit_plan_user = AssignBenefitPlanUserMutation.Field()
    revoke_benefit_plan_user_access = RevokeBenefitPlanUserAccessMutation.Field()

    create_beneficiary = CreateBeneficiaryMutation.Field()
    update_beneficiary = UpdateBeneficiaryMutation.Field()
    delete_beneficiary = DeleteBeneficiaryMutation.Field()

    create_group_beneficiary = CreateGroupBeneficiaryMutation.Field()
    update_group_beneficiary = UpdateGroupBeneficiaryMutation.Field()
    delete_group_beneficiary = DeleteGroupBeneficiaryMutation.Field()
