"""
Builds the PWP report dashboards (PWP Reports and Dashboard requirements, section 1), one per openIMIS report page:

    Households   (Group reports)        group_beneficiary: households enrolled and KYC
    Public works (Beneficiary reports)  national summary (with payroll), group_project_enrollment and project:
                                        households working, sub-activities
    Payments     (Payment reports)      payment
    Grievances   (Grievance reports)    ticket_report

    python pwp_dashboards.py [--osd-url URL] [--import]

Writes opensearch_pwp_dashboards.ndjson next to this file; --import also uploads it to Dashboards. Uses the
dashboard builder of the individual module, so run it with the backend's Python.

The public works panels follow the dashboard time picker through the household's worklog dates: a household counts
as working in the period when any of its worklogs was captured in it. Set it to the payment cycle's dates.
"""
import json
from pathlib import Path

from individual.import_data.dashboard_builder import (
    COUNT, DashboardBuilder, filters, run, search_source, terms, unique_count,
)

OUTPUT = Path(__file__).with_name('opensearch_pwp_dashboards.ndjson')
# Every date a worklog was captured for the household; a range matches when any of them falls in it
WORK_TIME_FIELD = 'worklog_dates'
AGE_GROUPS = ['Youth (18-35)', 'Middle aged (36-60)', 'Elderly (above 60)', 'Under 18']

enrolment = DashboardBuilder(index='group_beneficiary', namespace='pwp-enrolment')
work = DashboardBuilder(index='group_project_enrollment', namespace='pwp-work')
projects = DashboardBuilder(index='project', namespace='pwp-projects')
payments = DashboardBuilder(index='payment', namespace='pwp-payments')
grievances = DashboardBuilder(index='ticket_report', namespace='pwp-grievances')
# Consolidated payrolls: the district wage sheets
wage_sheets = DashboardBuilder(index='payroll', namespace='pwp-wage-sheets')


def total(agg_id, field, label):
    return {'id': agg_id, 'enabled': True, 'type': 'sum', 'schema': 'metric',
            'params': {'field': field, 'customLabel': label}}


def count(label):
    return {**COUNT, 'params': {'customLabel': label}}


# Same colour for a gender (and KYC answer) on every chart
SERIES_COLOURS = {'Male': '#6092C0', 'Female': '#54B399',
                  'With KYC': '#54B399', 'Without KYC': '#D6BF57'}


def with_colours(objects):
    for obj in objects:
        if obj.get('type') == 'visualization' and 'uiStateJSON' in obj['attributes']:
            obj['attributes']['uiStateJSON'] = json.dumps({'vis': {'colors': SERIES_COLOURS}})
            state = json.loads(obj['attributes']['visState'])
            if state.get('type') == 'pie':
                # The legend names each slice; labels on the slices get clipped in narrow panels
                state['params']['labels']['show'] = False
                # Legend under the donut, so the donut keeps the panel's width
                state['params']['legendPosition'] = 'bottom'
                obj['attributes']['visState'] = json.dumps(state)
    return objects


def age_gender_chart(builder, slug, title, distinct_households=False, time_field=None):
    """Households by age group (fixed order) and gender, as a stacked Vega bar with the dashboard's colours.
    With a time field it follows the time range; %context% alone applies only the filters."""
    by_gender = {'terms': {'field': 'primary_worker.gender', 'size': 5}}
    if distinct_households:
        by_gender['aggs'] = {'households': {'cardinality': {'field': 'household.code'}}}
    value = 'datum.g.households.value' if distinct_households else 'datum.g.doc_count'
    data = builder.vega_data({'age': {'terms': {'field': 'primary_worker.age_group', 'size': 10},
                                      'aggs': {'gender': by_gender}}}, 'age')
    if time_field:
        data['url']['%timefield%'] = time_field
    return builder.vega(slug, title, {
        'data': data,
        'transform': [
            {'flatten': ['gender.buckets'], 'as': ['g']},
            {'calculate': 'datum.key', 'as': 'Age group'},
            {'calculate': 'datum.g.key', 'as': 'Gender'},
            {'calculate': value, 'as': 'Households'},
        ],
        'mark': {'type': 'bar', 'tooltip': True},
        # With no matching data Vega warns about empty scales; an empty chart is enough
        'config': {'kibana': {'hideWarnings': True}},
        'encoding': {
            'x': {'field': 'Age group', 'type': 'nominal', 'sort': AGE_GROUPS,
                  'axis': {'labelAngle': 0, 'labelExpr': "split(replace(datum.label, ')', ''), ' (')"}},
            'y': {'field': 'Households', 'type': 'quantitative', 'stack': 'zero'},
            'color': {'field': 'Gender', 'type': 'nominal',
                      'scale': {'domain': ['Male', 'Female'],
                                'range': [SERIES_COLOURS['Male'], SERIES_COLOURS['Female']]},
                      'legend': {'orient': 'bottom'}},
        },
    })


def has_kyc(agg_id, schema):
    return filters(agg_id, schema, [('With KYC', 'primary_worker.has_kyc:true'),
                                    ('Without KYC', 'primary_worker.has_kyc:false')])


def kpi(builder, slug, title, aggs, value_expr, caption_expr):
    return builder.vega(slug, title, {
        'data': builder.vega_data(aggs),
        'transform': [{'calculate': value_expr, 'as': 'value'}, {'calculate': caption_expr, 'as': 'caption'}],
        'config': {'kibana': {'hideWarnings': True}},
        'layer': [
            # Same sizes as the count tiles
            {'mark': {'type': 'text', 'fontSize': 60, 'fontWeight': 'bold', 'baseline': 'middle'},
             'encoding': {'text': {'field': 'value'}}},
            {'mark': {'type': 'text', 'fontSize': 18, 'dy': 48},
             'encoding': {'text': {'field': 'caption'}}},
        ],
    })


PHASE = ('benefit_plan.name', 'Phase', None)
DISTRICT = ('location.district.name', 'District', None)
TA = ('location.ta.name', 'TA', 'District')  # lists only the TAs of the districts picked


def controls(builder, *pickers):
    """Pickers (field, label, label of the picker it depends on); their filters apply to every panel on the
    dashboard, so each field must be in every index the dashboard reads."""
    pickers = pickers or (PHASE, DISTRICT, TA)
    position = {label: n for n, (_, label, _) in enumerate(pickers)}

    def control(n, field, label, parent):
        return {'id': str(n), 'fieldName': field, 'label': label, 'type': 'list',
                'parent': str(position[parent]) if parent else '',
                'options': {'type': 'terms', 'multiselect': True, 'dynamicOptions': True, 'size': 500, 'order': 'asc'},
                'indexPatternRefName': f'control_{n}_index_pattern'}
    obj = builder.visualization('controls', 'Filters', {
        'type': 'input_control_vis', 'aggs': [],
        'params': {'controls': [control(n, *picker) for n, picker in enumerate(pickers)],
                   'updateFiltersOnChange': True, 'useTimeFilter': False, 'pinFilters': False},
    })
    obj['attributes']['kibanaSavedObjectMeta']['searchSourceJSON'] = json.dumps(
        {'query': {'query': '', 'language': 'kuery'}, 'filter': []})
    obj['references'] = [{'id': builder.index_pattern_id, 'name': f'control_{n}_index_pattern', 'type': 'index-pattern'}
                         for n in range(len(pickers))]
    builder.untitled_panels.add('controls')
    return obj


def heading(builder, slug, text):
    return builder.markdown(slug, text, f'#### {text}')


def enrolment_panels():
    gender = 'primary_worker.gender'
    return [
        enrolment.metric('households', 'Households enrolled', count('Households'), 'Households'),
        enrolment.donut('gender', 'Primary worker gender', terms('2', gender, 'segment')),
        age_gender_chart(enrolment, 'age-groups', 'Primary worker age group'),
        enrolment.bar_chart('by-district', 'Households by district',
                            [terms('2', 'location.district.name', 'segment', size=40, label='District'),
                             terms('3', gender, 'group', label='Gender')], 'Households', horizontal=True),
        kpi(enrolment, 'kyc-coverage', 'KYC coverage',
            {'all': {'value_count': {'field': 'id'}}, 'kyc': {'filter': {'term': {'primary_worker.has_kyc': True}}}},
            "datum.all.value ? format(datum.kyc.doc_count / datum.all.value, '.1%') : '-'",
            "format(datum.kyc.doc_count, ',') + ' of ' + format(datum.all.value, ',') + ' with account details'"),
        tidy(enrolment.bar_chart('kyc-by-district', 'KYC by district',
                                 [terms('2', 'location.district.name', 'segment', size=40, label='District'),
                                  has_kyc('3', 'group')],
                                 'Households', horizontal=True), legend_position='bottom'),
        enrolment.donut('kyc-psp', 'KYC by payment provider',
                        terms('2', 'primary_worker.payment_provider_code', 'segment', label='Payment provider')),
    ]


def work_panels():
    return [
        work.metric('working', 'Households working', unique_count('1', 'household.code', 'Households working'),
                    'Households working'),
        work.metric('days-worked', 'Days worked', total('1', 'days_worked', 'Days worked'), 'Days worked'),
        work.metric('paid-days', 'Paid days', total('1', 'paid_days', 'Paid days'), 'Paid days'),
        age_gender_chart(work, 'working-age-gender', 'Households working by age group and gender',
                         distinct_households=True, time_field=WORK_TIME_FIELD),
        tidy(work.bar_chart('working-by-district', 'Households working by district',
                            [terms('2', 'location.district.name', 'segment', size=40, label='District')],
                            'Households', horizontal=True,
                            metric_agg=unique_count('1', 'household.code', 'Households working')), legend=False),
    ]


def project_panels():
    work_only = 'project_type:WORK'
    return [
        projects.metric('sub-activities', 'Sub-activities', count('Sub-activities'), 'Sub-activities'),
        tidy(projects.bar_chart('by-sector', 'Sub-activities by sector',
                                [terms('2', 'sector', 'segment', size=30, label='Sector')], 'Sub-activities',
                                horizontal=True, query=work_only), legend=False),
        projects.table('sub-activity-list', 'Sub-activities', [
            total('1', 'enrolled_households', 'Households enrolled'),
            terms('2', 'name', 'bucket', size=500, label='Sub-activity'),
            terms('3', 'sector', 'bucket', size=30, label='Sector'),
            terms('4', 'location.district.name', 'bucket', size=40, label='District'),
            terms('5', 'location.ta.name', 'bucket', size=200, label='TA'),
            terms('6', 'status', 'bucket', size=5, label='Status'),
        ], per_page=10),
    ]


WAGE_SHEET = 'payroll_type:CONSOLIDATED'
VEGA_SCHEMA = 'https://vega.github.io/schema/vega/v5.json'
# National summary columns: (label, position across the panel); numbers are right-aligned at their position
SUMMARY_COLUMNS = [('District', 0), ('Households enrolled', 0.34), ('Households worked', 0.50),
                   ('Sub-activities', 0.64), ('Wage sheets submitted', 0.82), ('Wage sheets approved', 1)]
ROW_HEIGHT = 26


def by_district(index, aggs=None, **url):
    """Vega data: one bucket per district of an index, under the dashboard's filters."""
    terms = {'terms': {'field': 'location.district.name', 'size': 500}}
    if aggs:
        terms['aggs'] = aggs
    return {'url': {'%context%': True, 'index': index, **url, 'body': {'size': 0, 'aggs': {'d': terms}}},
            'format': {'property': 'aggregations.d.buckets'}}


def national_summary_table():
    """Households enrolled, households worked in the selected period, sub-activities and wage sheets, by district
    and for the whole country. Reads four indexes, so it is drawn in Vega."""
    by_district_sheets = {'d': {'terms': {'field': 'location.district.name', 'size': 500},
                                'aggs': {'approved': {'filter': {'term': {'approved': True}}}}}}
    consolidated = {'filter': {'term': {'payroll_type': 'CONSOLIDATED'}}, 'aggs': by_district_sheets}
    sheets = {'url': {'%context%': True, 'index': 'payroll',
                      'body': {'size': 0, 'aggs': {'sheets': consolidated}}},
              'format': {'property': 'aggregations.sheets.d.buckets'}}
    columns = ['c0', 'c1', 'c2', 'c3', 'c4']
    cell = {'type': 'text', 'from': {'data': 'table'}, 'encode': {'update': {
        'y': {'signal': '(datum.n + 0.5) * rowHeight + 4'}, 'baseline': {'value': 'middle'}, 'fontSize': {'value': 13},
        'fontWeight': {'signal': "datum.national ? 'bold' : 'normal'"}}}}

    def column(n, field, label, position):
        mark = {**cell, 'encode': {'update': {
            **cell['encode']['update'], 'x': {'signal': f'{position} * width'},
            'align': {'value': 'left' if n == 0 else 'right'},
            'text': {'signal': 'datum.district' if n == 0 else f"format(datum.{field} || 0, ',')"}}}}
        return mark

    return {
        '$schema': VEGA_SCHEMA,
        # Rows keep their height and the panel scrolls when there are many districts; the width leaves room
        # for the scroll bar, so there is no sideways scrolling
        'autosize': 'none',
        'padding': 8,
        'config': {'kibana': {'hideWarnings': True}},
        'signals': [{'name': 'rowHeight', 'value': ROW_HEIGHT},
                    {'name': 'width', 'update': 'containerSize()[0] - 32', 'on': [
                        {'events': {'source': 'window', 'type': 'resize'}, 'update': 'containerSize()[0] - 32'}]},
                    {'name': 'height', 'update': "(length(data('table')) + 1) * rowHeight + 8"}],
        'data': [
            {'name': 'enrolled', **by_district('group_beneficiary')},
            # Households worked follow the time range, through their worklog dates
            {'name': 'worked', **by_district('group_project_enrollment',
                                             {'households': {'cardinality': {'field': 'household.code'}}},
                                             **{'%timefield%': WORK_TIME_FIELD})},
            {'name': 'subs', **by_district('project')},
            {'name': 'sheets', **sheets},
            {'name': 'rows', 'source': 'enrolled', 'transform': [
                {'type': 'lookup', 'from': 'worked', 'key': 'key', 'fields': ['key'], 'as': ['w']},
                {'type': 'lookup', 'from': 'subs', 'key': 'key', 'fields': ['key'], 'as': ['s']},
                {'type': 'lookup', 'from': 'sheets', 'key': 'key', 'fields': ['key'], 'as': ['p']},
                {'type': 'formula', 'as': 'district', 'expr': 'datum.key'},
                {'type': 'formula', 'as': 'c0', 'expr': 'datum.doc_count'},
                {'type': 'formula', 'as': 'c1', 'expr': 'datum.w ? datum.w.households.value : 0'},
                {'type': 'formula', 'as': 'c2', 'expr': 'datum.s ? datum.s.doc_count : 0'},
                {'type': 'formula', 'as': 'c3', 'expr': 'datum.p ? datum.p.doc_count : 0'},
                {'type': 'formula', 'as': 'c4', 'expr': 'datum.p ? datum.p.approved.doc_count : 0'},
                {'type': 'formula', 'as': 'national', 'expr': 'false'},
            ]},
            {'name': 'total', 'source': 'rows', 'transform': [
                {'type': 'aggregate', 'ops': ['sum'] * 5, 'fields': columns, 'as': columns},
                {'type': 'formula', 'as': 'district', 'expr': "'National'"},
                {'type': 'formula', 'as': 'national', 'expr': 'true'},
            ]},
            {'name': 'table', 'source': ['rows', 'total'], 'transform': [
                {'type': 'collect', 'sort': {'field': ['national', 'c0'], 'order': ['ascending', 'descending']}},
                {'type': 'window', 'ops': ['row_number'], 'as': ['n']},
            ]},
            {'name': 'columns', 'values': [{'label': label, 'position': position, 'first': n == 0}
                                           for n, (label, position) in enumerate(SUMMARY_COLUMNS)]},
        ],
        'marks': [
            {'type': 'text', 'from': {'data': 'columns'}, 'encode': {'update': {
                'x': {'signal': 'datum.position * width'}, 'y': {'signal': 'rowHeight / 2'},
                'align': {'signal': "datum.first ? 'left' : 'right'"}, 'baseline': {'value': 'middle'},
                'text': {'field': 'label'}, 'fontWeight': {'value': 'bold'}, 'fontSize': {'value': 13}}}},
            {'type': 'rule', 'encode': {'update': {
                'x': {'value': 0}, 'x2': {'signal': 'width'}, 'y': {'signal': 'rowHeight + 2'},
                'y2': {'signal': 'rowHeight + 2'}, 'stroke': {'value': '#98a2b3'}}}},
            # A line above the national total
            {'type': 'rule', 'from': {'data': 'table'}, 'encode': {'update': {
                'x': {'value': 0}, 'x2': {'signal': 'width'},
                'y': {'signal': 'datum.n * rowHeight + 4'}, 'y2': {'signal': 'datum.n * rowHeight + 4'},
                'stroke': {'value': '#98a2b3'}, 'strokeOpacity': {'signal': 'datum.national ? 1 : 0'}}}},
            *[column(n, field, label, position)
              for n, ((label, position), field) in enumerate(zip(SUMMARY_COLUMNS, ['district', *columns]))],
        ],
    }


def wage_sheet_panels():
    return [
        filtered(wage_sheets.metric('submitted', 'Wage sheets submitted', count('Submitted'), 'Submitted'), WAGE_SHEET),
        filtered(wage_sheets.metric('approved', 'Wage sheets approved', count('Approved'), 'Approved'),
                 f'{WAGE_SHEET} and approved:true'),
        filtered(wage_sheets.metric('pending', 'Wage sheets pending approval', count('Pending approval'),
                                    'Pending approval'), f'{WAGE_SHEET} and status:PENDING_APPROVAL'),
        work.vega('national-summary', 'Totals by district', national_summary_table()),
    ]


def filtered(obj, query):
    """A panel limited to the documents matching a query (e.g. paid payments)."""
    obj['attributes']['kibanaSavedObjectMeta']['searchSourceJSON'] = search_source(query)
    return obj


def tidy(obj, legend=None, legend_position=None):
    """The legend, which the builder always shows on the right."""
    state = json.loads(obj['attributes']['visState'])
    if legend is not None:
        state['params']['addLegend'] = legend
    if legend_position:
        state['params']['legendPosition'] = legend_position
    obj['attributes']['visState'] = json.dumps(state)
    return obj


def payment_panels():
    paid = 'paid:true'
    return [
        payments.metric('payees', 'On payrolls', unique_count('1', 'household.code', 'Participants'),
                        'Participants'),
        filtered(payments.metric('paid', 'Paid', count('Paid'), 'Paid'), paid),
        filtered(payments.metric('not-paid', 'Not paid', count('Not paid'), 'Not paid'), 'paid:false'),
        filtered(payments.metric('disbursed', 'Amount disbursed (MWK)', total('1', 'amount', 'MWK'), 'MWK'), paid),
        filtered(payments.metric('fees', 'Withdrawal fees (MWK)', total('1', 'withdrawal_fee', 'MWK'), 'MWK'), paid),
        tidy(filtered(payments.bar_chart('by-psp', 'Amount disbursed by payment provider',
                                         [terms('2', 'provider.name', 'segment', size=20, label='Payment provider')],
                                         'Amount (MWK)', horizontal=True,
                                         metric_agg=total('1', 'amount', 'Amount disbursed (MWK)')),
                      paid), legend=False),
        payments.table('by-district', 'Payments by district', [
            count('Payments'),
            {'id': '3', 'enabled': True, 'type': 'sum', 'schema': 'metric',
             'params': {'field': 'amount', 'customLabel': 'Amount (MWK)'}},
            {'id': '4', 'enabled': True, 'type': 'sum', 'schema': 'metric',
             'params': {'field': 'withdrawal_fee', 'customLabel': 'Withdrawal fees (MWK)'}},
            terms('5', 'location.district.name', 'bucket', size=40, label='District'),
            terms('6', 'payment_status', 'bucket', size=2, label='Payment'),
        ], per_page=20),
    ]


def grievance_panels():
    still_open = 'open:true'
    return [
        grievances.metric('reported', 'Reported', count('Reported'), 'Reported'),
        filtered(grievances.metric('resolved', 'Resolved', count('Resolved'), 'Resolved'), 'status:RESOLVED'),
        filtered(grievances.metric('open', 'Not resolved', count('Not resolved'), 'Not resolved'), still_open),
        filtered(grievances.metric('invalid', 'Closed – invalid', count('Invalid'), 'Invalid'), 'status:CLOSED'),
        filtered(grievances.metric('referred', 'Referred', count('Referred'), 'Referred'), 'was_referred:true'),
        # Open grievances raised more than 14 days ago; worked out when the dashboard loads, so it stays current
        filtered(grievances.metric('overdue', 'Overdue', count('Over 14 days'), 'Over 14 days'),
                 'open:true and date_launched < now-14d/d'),
        tidy(grievances.bar_chart('by-category', 'Grievances by case category',
                                  [terms('2', 'case_category', 'segment', size=40, label='Case category'),
                                   terms('3', 'status_label', 'group', size=10, label='Status')],
                                  'Grievances', horizontal=True), legend=True),
        grievances.table('by-district', 'Grievances by district', [
            count('Grievances'),
            terms('2', 'location.district.name', 'bucket', size=40, label='District'),
            terms('3', 'status_label', 'bucket', size=10, label='Status'),
        ], per_page=20),
    ]


HOUSEHOLDS_LAYOUT = [
    ('controls', 0, 0, 48, 4),
    ('h-enrolment', 0, 4, 48, 3),
    ('households', 0, 7, 16, 14),
    ('gender', 16, 7, 16, 14),
    ('age-groups', 32, 7, 16, 14),
    ('by-district', 0, 21, 48, 12),
    ('h-kyc', 0, 33, 48, 3),
    ('kyc-coverage', 0, 36, 16, 14, 'Households with account details'),
    ('kyc-by-district', 16, 36, 16, 14),
    ('kyc-psp', 32, 36, 16, 14),
]

PUBLIC_WORKS_LAYOUT = [
    ('controls', 0, 0, 48, 4),
    ('h-national', 0, 4, 48, 3),
    ('pwp-wage-sheets/submitted', 0, 7, 16, 8),
    ('pwp-wage-sheets/approved', 16, 7, 16, 8),
    ('pwp-wage-sheets/pending', 32, 7, 16, 8),
    ('national-summary', 0, 15, 48, 12),
    ('h-work', 0, 27, 48, 3),
    ('working', 0, 30, 16, 8),
    ('days-worked', 16, 30, 16, 8),
    ('paid-days', 32, 30, 16, 8),
    ('working-age-gender', 0, 38, 24, 14),
    ('working-by-district', 24, 38, 24, 14),
    ('h-projects', 0, 52, 48, 3),
    ('pwp-projects/sub-activities', 0, 55, 16, 8),
    ('pwp-projects/by-sector', 16, 55, 32, 14),
    ('pwp-projects/sub-activity-list', 0, 69, 48, 16),
]

PAYMENTS_LAYOUT = [
    ('controls', 0, 0, 48, 7),
    # Counts a third of the row each, amounts half each: room for long numbers (MWK runs into the billions)
    ('payees', 0, 7, 16, 8),
    ('paid', 16, 7, 16, 8),
    ('not-paid', 32, 7, 16, 8),
    ('disbursed', 0, 15, 24, 8),
    ('fees', 24, 15, 24, 8),
    ('by-psp', 0, 23, 20, 14),
    ('by-district', 20, 23, 28, 14),
]

GRIEVANCES_LAYOUT = [
    ('controls', 0, 0, 48, 7),
    ('reported', 0, 7, 16, 8),
    ('resolved', 16, 7, 16, 8),
    ('open', 32, 7, 16, 8),
    ('invalid', 0, 15, 16, 8),
    ('referred', 16, 15, 16, 8),
    ('overdue', 32, 15, 16, 8),
    ('by-category', 0, 23, 28, 16),
    ('by-district', 28, 23, 20, 16),
]

# (report page, builder, dashboard title, description, layout)
DASHBOARDS = [
    ('Group reports', enrolment, 'PWP - Households', 'Households enrolled and KYC', HOUSEHOLDS_LAYOUT),
    ('Beneficiary reports', work, 'PWP - Public works',
     'National summary, households working in a period and sub-activities',
     PUBLIC_WORKS_LAYOUT),
    ('Payment reports', payments, 'PWP - Payments', 'Payees, payments and amounts disbursed', PAYMENTS_LAYOUT),
    ('Grievance reports', grievances, 'PWP - Grievances', 'Grievances by status, category and district',
     GRIEVANCES_LAYOUT),
]


def build_objects(osd_url):
    work_pattern = work.index_pattern(osd_url)
    # Work panels follow the time picker through the household's worklog dates
    work_pattern['attributes']['timeFieldName'] = WORK_TIME_FIELD
    # Panels first: heading() and controls() mark which panels show no title, which the dashboard reads
    panels = [
        controls(enrolment), heading(enrolment, 'h-enrolment', 'Households enrolled'),
        heading(enrolment, 'h-kyc', 'KYC (account details)'), *enrolment_panels(),
        controls(work), heading(work, 'h-national', 'National summary'),
        heading(work, 'h-work', 'Working in the selected period'), *wage_sheet_panels(),
        heading(work, 'h-projects', 'Sub-activities'), *work_panels(), *project_panels(),
        controls(payments, PHASE, ('payment_cycle.name', 'Payment cycle', 'Phase'),
                 ('provider.name', 'Payment provider', None), DISTRICT, TA), *payment_panels(),
        controls(grievances, PHASE, DISTRICT, TA, ('case_category', 'Case category', None)), *grievance_panels(),
    ]
    dashboards = [builder.dashboard(title, description, layout)
                  for _, builder, title, description, layout in DASHBOARDS]
    public_works = dashboards[1]
    public_works['attributes'].update({'timeRestore': True, 'timeFrom': 'now/M', 'timeTo': 'now/M'})
    patterns = [enrolment.index_pattern(osd_url), work_pattern, projects.index_pattern(osd_url),
                payments.index_pattern(osd_url), grievances.index_pattern(osd_url), wage_sheets.index_pattern(osd_url)]
    return [*patterns, *with_colours(panels), *dashboards]


def print_dashboard_ids():
    for page, builder, title, *_ in DASHBOARDS:
        print(f'  {page}: {title} {builder.object_id("dashboard")}')


if __name__ == '__main__':
    run(__doc__, OUTPUT, build_objects, enrolment)
    print_dashboard_ids()
