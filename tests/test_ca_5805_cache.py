"""AA76 rates are half-year data; CA's annual figures stay annual."""
import copy
import json
from datetime import datetime

import pytest

from agents.lib import tax_law_fetcher as F
from agents.lib.tax_law_export import audit_schema

SOURCE = 'https://www.ftb.ca.gov/pay/penalties-and-interest/interest-and-estimate-penalty-rates.html'
NOW = datetime(2026, 10, 20, 12)
RATES = [{'effective_from': '2025-01-01', 'annual_rate': .08},
         {'effective_from': '2025-07-01', 'annual_rate': .07},
         {'effective_from': '2026-01-01', 'annual_rate': .06}]


def cache(tmp_path):
    data = F.create_empty_tax_law(2025)
    data['state'] = F.create_state_template('CA', tax_year=2025)
    F.save_tax_law(2025, data, str(tmp_path))
    return tmp_path / 'tax_law_2025.json'


def set_rates(tmp_path, rates=None, **kwargs):
    return F.set_figure(2025, 'state.underpayment_rates', RATES if rates is None else rates,
        SOURCE, str(tmp_path), now=NOW, **kwargs)


def test_only_the_schedule_has_an_independent_multi_period_pin(tmp_path):
    path = cache(tmp_path)
    info = set_rates(tmp_path, applies_to='2026-H1')
    data = json.loads(path.read_text())
    assert info['pin'] == 'state.CA.underpayment_rates'
    assert F.source_pins(data)['state.CA.underpayment_rates'] == 'state.underpayment_rates'
    assert 'state.CA.underpayment_rates' in F.multi_period_pins()
    assert 'state.CA' not in F.multi_period_pins()
    assert data['_sources']['state.CA.underpayment_rates'] == SOURCE
    assert data['_provenance']['state.CA.underpayment_rates']['applies_to'] == '2026-H1'
    # Unfetched scaffold fields are expected; the valid next-year period isn't.
    report = F.check_freshness(2025, str(tmp_path))
    assert not any('_provenance.state.CA.underpayment_rates' in field for field in report['null_fields'])
    schema = audit_schema(data, 2025)
    assert 'state.CA.underpayment_rates' in schema['multi_period_pins']
    assert schema['source_pins']['state.CA.underpayment_rates'] == 'state.underpayment_rates'


@pytest.mark.parametrize('period', ['2025-H1', '2025-H2', '2026-H1', 2026, None])
def test_valid_half_year_or_calendar_year_can_be_written(tmp_path, period):
    cache(tmp_path)
    assert set_rates(tmp_path, applies_to=period)['applies_to'] == (2025 if period is None else period)


@pytest.mark.parametrize('period', ['2026-Q1', '2026-H3', '2026-H0', '2026-h1', True, [], {}, 0])
def test_other_periods_are_refused_atomically(tmp_path, period):
    path = cache(tmp_path)
    before = path.read_bytes()
    with pytest.raises(F.TaxLawSetError):
        set_rates(tmp_path, applies_to=period)
    assert path.read_bytes() == before


def test_next_year_does_not_leak_into_brackets_or_exemptions(tmp_path):
    path = cache(tmp_path)
    set_rates(tmp_path, applies_to='2026-H1')
    before = path.read_bytes()
    for field, value in [('state.standard_deduction.single', 1234),
                         ('state.personal_exemption.amount', 99),
                         ('state.brackets.x', [{'min': 0, 'max': None, 'rate': .05}])]:
        with pytest.raises(F.TaxLawSetError, match='2025 figure'):
            F.set_figure(2025, field, value, SOURCE, str(tmp_path), applies_to='2026-H1', now=NOW)
        assert path.read_bytes() == before


@pytest.mark.parametrize('rates', [[], [{'effective_from': '2025-04-01', 'annual_rate': .08}],
    [{'effective_from': '20250101', 'annual_rate': .08}],
    [{'effective_from': '2025-01-01', 'annual_rate': float('nan')}],
    [{'effective_from': '2025-01-01', 'annual_rate': True}],
    [{'effective_from': '2025-01-01', 'annual_rate': -1}],
    [{'effective_from': '2025-01-01', 'annual_rate': .08, 'extra': 1}], RATES[::-1], RATES + RATES[-1:]])
def test_schedule_shape_cannot_hide_a_gap_with_a_carryable_rate(tmp_path, rates):
    path = cache(tmp_path)
    before = path.read_bytes()
    with pytest.raises(F.TaxLawSetError):
        set_rates(tmp_path, rates)
    assert path.read_bytes() == before


def test_hand_edited_half_year_period_is_checked_by_freshness_too(tmp_path):
    from agents.lib.secure_fs import write_secure
    path = cache(tmp_path)
    set_rates(tmp_path, applies_to='2026-H1')
    data = json.loads(path.read_text())
    data['_provenance']['state.CA.underpayment_rates']['applies_to'] = '2026-Q1'
    write_secure(path, json.dumps(data))
    assert any('_provenance.state.CA.underpayment_rates' in field
        for field in F.check_freshness(2025, str(tmp_path))['null_fields'])


def test_seed_contains_no_default_shares_thresholds_dates_or_rates():
    seed = F.create_state_template('CA', tax_year=2025)
    assert seed['underpayment_rates'] == []
    policy = copy.deepcopy(seed['estimated_tax_safe_harbor'])
    assert policy['installment_shares'] == policy['due_dates'] == []
    assert all(v is None for v in policy['prior_agi_threshold'].values())
    assert policy['prior_year_share_high_income'] is None
    assert policy['current_year_share'] is None
    assert policy['early_filing_deadline'] is None


# FTB 2025 Form 540 rate schedules: the breaks of X, Y and Z.
CA_BREAKS = {'x': (11079, 26264, 41452, 57542, 72724, 371479, 445771, 742953),
             'y': (22158, 52528, 82904, 115084, 145448, 742958, 891542, 1485906),
             'z': (22173, 52530, 67716, 83805, 98990, 505208, 606251, 1010417)}


def _bands(breaks):
    rates = (.01, .02, .04, .06, .08, .093, .103, .113, .123)
    return [{'min': low, 'max': high, 'rate': rate}
            for low, high, rate in zip((0, *breaks), (*breaks, None), rates, strict=True)]


@pytest.mark.parametrize('order', ['xyz', 'zyx', 'yzx'])
def test_the_published_schedules_save_in_any_order(tmp_path, order):
    cache(tmp_path)
    for key in order:
        F.set_figure(2025, f'state.brackets.{key}', _bands(CA_BREAKS[key]), SOURCE, str(tmp_path), now=NOW)


@pytest.mark.parametrize(('letter', 'table'), [
    ('y', 'x'), ('y', 'z'), ('z', 'x'), ('z', 'y'), ('x', 'y'), ('x', 'z')])
@pytest.mark.parametrize('last', [True, False])
def test_a_schedule_saved_under_another_letter_refuses(tmp_path, letter, table, last):
    # Schedule X saved as Y taxed a couple at single rates: all three share
    # one page, so the source pin matched and nothing compared the bands.
    path = cache(tmp_path)
    keys = sorted(CA_BREAKS, key=lambda key: (key == letter) is last)

    def fill():
        for key in keys:
            F.set_figure(2025, f'state.brackets.{key}', _bands(CA_BREAKS[table if key == letter else key]),
                         SOURCE, str(tmp_path), now=NOW)
    with pytest.raises(F.TaxLawSetError, match='check each schedule'):
        fill()
    # An edit that went around `set` is reported by the freshness check too.
    data = json.loads(path.read_text())
    data['state']['brackets'] = {key: _bands(CA_BREAKS[table if key == letter else key]) for key in 'xyz'}
    path.write_text(json.dumps(data))
    assert any('check each schedule' in field for field in F.check_freshness(2025, str(tmp_path))['null_fields'])


def test_two_wrong_schedules_are_replaced_together(tmp_path):
    # Each correction alone would refuse against the other's wrong bands.
    path = cache(tmp_path)
    data = json.loads(path.read_text())
    data['state']['brackets'] = {key: _bands([b + 1000 * (key != 'z') for b in CA_BREAKS[key]]) for key in 'xyz'}
    path.write_text(json.dumps(data))
    with pytest.raises(F.TaxLawSetError, match='set state.brackets with all three'):
        F.set_figure(2025, 'state.brackets.x', _bands(CA_BREAKS['x']), SOURCE, str(tmp_path), now=NOW)
    F.set_figure(2025, 'state.brackets', {key: _bands(CA_BREAKS[key]) for key in 'xyz'}, SOURCE, str(tmp_path), now=NOW)
    assert json.loads(path.read_text())['state']['brackets']['y'][0]['max'] == 22158


def test_a_schedule_rounded_on_its_own_may_miss_double_by_a_dollar(tmp_path):
    cache(tmp_path)
    F.set_figure(2025, 'state.brackets.x', _bands(CA_BREAKS['x']), SOURCE, str(tmp_path), now=NOW)
    near = [b + 1 for b in CA_BREAKS['y']]
    F.set_figure(2025, 'state.brackets.y', _bands(near), SOURCE, str(tmp_path), now=NOW)
    with pytest.raises(F.TaxLawSetError, match='twice'):
        F.set_figure(2025, 'state.brackets.y', _bands([near[0] + 1, *near[1:]]), SOURCE, str(tmp_path), now=NOW)


@pytest.mark.parametrize('identity', [{'code': 'ca'}, {'code': None}, {'code': ' CA ', 'name': None}])
def test_the_schedules_are_compared_however_california_is_named(tmp_path, identity):
    path = cache(tmp_path)
    data = json.loads(path.read_text())
    data['state'].update(identity, brackets={key: _bands(CA_BREAKS['x']) for key in 'xyz'})
    with pytest.raises(F.TaxLawSetError, match='twice'):
        F._sanity(data)


@pytest.mark.parametrize('flat', [True, False])
def test_schedules_fetched_one_by_one_retire_the_blocks_date(tmp_path, flat):
    # The block's own entry, from a flat list or from saving all three at
    # once, outlived every schedule under it and held the state at STALE.
    path = cache(tmp_path)
    data = json.loads(path.read_text())
    data['state']['brackets'] = _bands(CA_BREAKS['x']) if flat else {key: _bands(CA_BREAKS[key]) for key in 'xyz'}
    old = {'retrieved': '2025-01-01T00:00:00', 'applies_to': 2025, 'source': SOURCE, 'figure_digests': {}}
    data['_provenance'] = {'state.brackets': old}
    path.write_text(json.dumps(data))
    for key, kept in (('x', True), ('y', True), ('z', False)):
        F.set_figure(2025, f'state.brackets.{key}', _bands(CA_BREAKS[key]), SOURCE, str(tmp_path), now=NOW)
        assert ('state.brackets' in json.loads(path.read_text())['_provenance']) is kept


@pytest.mark.parametrize('bands', [
    [{'min': 0, 'max': None, 'rate': .093}],  # One open band has no break to compare.
    [dict(band, rate=.05 if band['rate'] == .04 else band['rate']) for band in _bands(CA_BREAKS['y'])]])
def test_a_schedule_with_other_rates_refuses(tmp_path, bands):
    cache(tmp_path)
    F.set_figure(2025, 'state.brackets.x', _bands(CA_BREAKS['x']), SOURCE, str(tmp_path), now=NOW)
    with pytest.raises(F.TaxLawSetError, match='same rates'):
        F.set_figure(2025, 'state.brackets.y', bands, SOURCE, str(tmp_path), now=NOW)
