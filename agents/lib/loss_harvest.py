#!/usr/bin/env python3
"""Tax-loss harvesting scanner for /tax-harvest (backlog #4).

Reads a brokerage `holdings.json` listing open lots and recent transactions,
classifies each losing lot as CLEAR / PARTIAL / FULLY_BLOCKED under §1091 (with
SHARE-LEVEL proration — see below), computes the post-harvest Schedule D netting
against the baseline gains in result.json, and reports the federal + state $
savings of harvesting the allowed losses this year.

Federal savings is computed via the `compute_scenario` keystone (shared with
/tax-scenario and /tax-roth-convert): the harvest is expressed as a signed
capital_gains/other_income delta, the keystone applies the $3K ordinary offset
cap correctly, and the absolute tax at the harvested rung is ANCHORED to the real
result.json line 24 — so the rendered fed_savings is the Δ around the real number.

For WA, confirmed LT excise worksheets are repriced before/after the harvest.
Other state savings is a simplified estimate: state_marginal_rate × (federal_loss_used),
under the v1 assumption that the state taxes capital gains as ordinary income
(true for CA, NJ; near-true for most non-conforming states). Degrades to
"state not modeled" when tax_law.state.brackets is empty.

Wash-sale (§1091) detection — share-level matching:
  The matcher uses the planned sale order and assigns substantially identical
  purchases in acquisition order. Each replacement share matches at most once.
  Basis and holding period follow the matched shares into any later sale in the
  plan. Unreviewed in-window purchases hold the affected sale back.

  The report tracks deferred replacement basis, permanently disallowed loss and
  unresolved adjustments for the sales in the plan. These amounts have no
  current-year tax value in the report.

  A lot is cleared only against confirmed history (AA127). `transaction_coverage`
  states which accounts and dates `recent_transactions` covers; until it covers
  the whole file, every taxable losing lot keeps its loss out of the plan and the
  savings, in `unverified_loss` (see `_coverage_gap`).

Never mutates result.json or taxpayer_profile.json. Writes ONLY one
scenarios/<name>.json via the reused scenario.save_scenario guard. Pure compute +
markdown renderer + guarded writer + CLI.
"""

import datetime
import itertools
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Literal, TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.capabilities import CapabilityError, in_community_property_state  # noqa: E402
from agents.lib.irs_dates import dc_legal_holidays  # noqa: E402
from agents.lib.projection import (  # noqa: E402
    ProjectionError,
    _cache_state_code,
    _cache_state_code_present_but_invalid,
    _canonical_status,
    _capital_loss_limit,
    _full_status_key,
    _money,
    _none_type_allowed,
    _normalize_state_code,
    _num,
    _read_json,
)
from agents.lib.return_builder import _holds_an_amount  # noqa: E402
from agents.lib.rollover import (  # noqa: E402
    RolloverError,
    _validate_year_arg,
)
from agents.lib.scenario import (  # noqa: E402
    ScenarioError,
    _net_capital_gains,
    _rate_kwargs,
    _validate_name,
    child_refund_caveat,
    extract_baseline_inputs,
    require_the_return,
    medical_floor_caveat,
    medical_floor_may_move,
    projected_start,
    projection_banner,
    read_tax_year,
    refuse_where_the_charity_cap_moves,
    reprice_outcomes,
    signed_agi,
    schedule_a_caveat,
    salt_cap_may_move,
    salt_phasedown_caveat,
    save_scenario,
)
from agents.lib.tax_computations import (  # noqa: E402
    qdcg_worksheet_applies,
    _coerce_numeric,
    capital_loss_carryover,
    compute_bracket_tax,
    compute_scenario,
    state_brackets_for_status,
)
from agents.lib.tax_computations.state.planning import price_state_points  # noqa: E402
from agents.lib.secure_fs import redact  # noqa: E402
# Reuse the NIIT helpers from /tax-roth-convert so the two anchored-skills agree
# on how baseline NII is defined and how NIIT params are pulled from tax_law.
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_argument,
    resolve_under_workspace as _resolve_under,
    resolve_workspace,
    whole_interview,
)

SCHEMA = "tax-harvest/v1"
WASH_SALE_WINDOW_DAYS = 30
LT_THRESHOLD_DAYS = 365  # IRS: holding period MUST EXCEED one year for LT character


class LossHarvestError(Exception):
    """Raised when /tax-harvest cannot safely proceed."""


# --------------------------------------------------------------------------
# Holding-period and wash-sale primitives (pure functions; testable alone)
# --------------------------------------------------------------------------

def derive_holding_period(acquired: datetime.date, as_of: datetime.date
                          ) -> 'Literal["short", "long"]':
    """IRS holding period: long-term iff (as_of - acquired) STRICTLY EXCEEDS 1 year.

    Day-of-year math: 365 days held is short-term; 366 is long. (Leap years would
    push the threshold by a day, but for v1 we use a fixed-day comparison — the
    1-2 days near the boundary are not the harvesting decision driver users care
    about. Documented in caveats.)
    """
    return "long" if (as_of - acquired).days > LT_THRESHOLD_DAYS else "short"


def _parse_txn_date(raw, label: str) -> datetime.date:
    if isinstance(raw, datetime.date):
        return raw
    if not isinstance(raw, str):
        raise LossHarvestError(f"{label} date must be YYYY-MM-DD string, got {raw!r}")
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError as e:
        raise LossHarvestError(f"{label} date {raw!r} is not a valid YYYY-MM-DD: {redact(e)}")


_TXN_KINDS = ("buy", "sell")


def _txn_kind(txn: dict, where: str) -> str:
    """`buy` or `sell`; an absent kind is a buy.

    Any other value is refused. A dividend reinvestment recorded as `reinvest`
    used to be skipped as a non-buy, clearing a loss the purchase disallows.
    """
    raw = txn.get("kind")
    if raw is None:
        return "buy"
    kind = raw.strip().lower() if isinstance(raw, str) else None
    if kind not in _TXN_KINDS:
        raise LossHarvestError(
            f"{where} kind must be buy or sell. Record a dividend reinvestment, automatic "
            "investment, RSU vest or ESPP purchase as a buy")
    return kind


def _window_buys(recent_txns: list[dict], as_of: datetime.date):
    for index, txn in enumerate(recent_txns or []):
        where = f"recent_transactions[{index}]"
        if _txn_kind(txn, where) != "buy":
            continue
        tdate = _parse_txn_date(txn.get("date"), label=where)
        days = abs((tdate - as_of).days)
        if days > WASH_SALE_WINDOW_DAYS:
            continue
        ticker = _required_str(txn, "ticker", where).upper()
        raw_qty = txn.get("quantity")
        if raw_qty is None:
            qty = math.inf
            qty_label = "qty unknown"
        else:
            try:
                q = _coerce_numeric(raw_qty, default=None)
            except (TypeError, OverflowError):
                raise LossHarvestError(
                    f"{where} quantity must be finite and numeric") from None
            if q is None or not math.isfinite(q) or q < 0:
                raise LossHarvestError(
                    f"{where} has an invalid quantity")
            qty = q
            qty_label = f"qty {qty:g}"
        if qty > 0:
            reason = f"buy of {ticker} on {tdate.isoformat()} ({days}d from sale, {qty_label})"
            yield index, txn, ticker, tdate, qty, reason


def _ticker_pair(first: str, second: str) -> tuple[str, str]:
    return (first, second) if first < second else (second, first)


def _wash_sale_classifications(holdings: dict) -> dict[tuple[str, str], str]:
    raw = holdings.get("wash_sale_classifications", [])
    if not isinstance(raw, list):
        raise LossHarvestError("wash_sale_classifications must be a list of reviewed ticker pairs")
    decisions = {}
    for index, row in enumerate(raw):
        where = f"wash_sale_classifications[{index}]"
        if not isinstance(row, dict) or set(row) != {"ticker", "other_ticker", "classification"}:
            raise LossHarvestError(f"{where} requires exactly ticker, other_ticker and classification")
        ticker = _required_str(row, "ticker", where).upper()
        other = _required_str(row, "other_ticker", where).upper()
        pair = _ticker_pair(ticker, other)
        decision = row["classification"]
        if ticker == other or pair in decisions or decision not in ("identical", "not_identical"):
            raise LossHarvestError(
                f"{where} must classify a unique pair of different tickers as identical or not_identical")
        decisions[pair] = decision
    return decisions


def _decision(lot_ticker: str, bought: str,
              classifications: dict[tuple[str, str], str]) -> str | None:
    """`identical`, `not_identical`, or None while the pair is unreviewed."""
    if lot_ticker == bought:
        return "identical"
    return classifications.get(_ticker_pair(lot_ticker, bought))


def check_wash_sale(ticker: str, recent_txns: list[dict], as_of: datetime.date, *,
                    classifications: dict[tuple[str, str], str] | None = None
                    ) -> tuple[float, list[str]]:
    """Aggregate reviewed purchases within ±30 days across all accounts.

    Raises on an unreviewed pair. Lot-aware matching keeps the known portion
    and can hold back the rest, which this quantity-only interface cannot express.
    """
    target = (ticker or "").strip().upper()
    if not target:
        return 0.0, []
    decisions = classifications or {}
    total_qty = 0.0
    reasons = []
    for _, _, bought, _, qty, reason in _window_buys(recent_txns, as_of):
        decision = _decision(target, bought, decisions)
        if decision == "not_identical":
            continue
        if decision != "identical":
            raise LossHarvestError(
                f"{redact(target)} needs a reviewed wash_sale_classifications decision "
                f"for {redact(reason)}")
        total_qty += qty
        reasons.append(reason)
    return total_qty, reasons


# --------------------------------------------------------------------------
# Holdings parsing
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class HoldingLot:
    id: str
    ticker: str
    account: str
    acquired: datetime.date
    quantity: float
    cost_basis: float
    current_value: float
    unrealized_loss: float    # 0.0 when at a gain; positive when at a loss
    holding_period: 'Literal["short", "long"]'

    # Account type: True for IRA / 401(k) / 403(b) / HSA / Roth-IRA / Roth-401(k)
    # — any tax-deferred or tax-free account. Losses inside these accounts do NOT
    # flow to Schedule D (no §165 capital-loss deduction), so the lot is excluded
    # from `eligible_lot_ids` regardless of allowed_loss. Buy transactions inside
    # tax-advantaged accounts STILL contribute to the §1091 pool per Rev. Rul.
    # 2008-5 (an IRA purchase poisons a taxable sale of substantially identical
    # securities; the disallowed loss in that case is permanently lost — it
    # cannot shift to the IRA's basis).
    tax_advantaged: bool
    owner: str | None

    # Wash-sale state (populated by _apply_wash_sale_prorate after parse_holdings;
    # parse_holdings emits optimistic defaults: clear / no disallowance).
    # For tax-advantaged lots, the matcher skips proration entirely — there is no
    # deductible loss for §1091 to disallow, so status stays "clear" regardless
    # of replacement-pool signal:
    disallowed_loss: float    # IRC §1091 matched loss, including any incoming basis
    allowed_loss: float       # loss remaining after proration, zero for an excluded spouse's lot
    wash_sale_status: 'Literal["clear", "partial", "fully_blocked"]'
    wash_sale_blocked: bool   # back-compat alias: (status == "fully_blocked")
    wash_sale_reason: 'str | None'  # joined human-readable description of in-window buys

    est_value_per_dollar: float  # heuristic for ranking (set later, after rates)
    wash_sale_adjustments: list[dict] = field(default_factory=list)
    short_term_loss: float = 0.0
    long_term_loss: float = 0.0
    basis_received: float = 0.0
    # Why this taxable losing lot is held back from the harvest plan: the
    # file's one coverage gap (AA127, `_coverage_gap`). None when the history is
    # confirmed, and for lots with nothing to harvest.
    history_gap: 'str | None' = None
    classification_gaps: list[str] = field(default_factory=list)
    # Other sales whose execution is required for the priced loss.
    sell_with: list[str] = field(default_factory=list)

    @property
    def held_back(self) -> bool:
        # A lot at its cost has these only if `planned_sales` names it: it can hold back the sale of a losing one.
        return (self.allowed_loss > 0 or self.unrealized_loss == 0) and bool(self.history_gap or self.classification_gaps)


def _required_str(d: dict, key: str, label: str) -> str:
    v = d.get(key)
    if not isinstance(v, str) or not v.strip():
        raise LossHarvestError(f"{label} requires non-empty string {key!r}, got {v!r}")
    return v.strip()


def _required_num(d: dict, key: str, label: str, *, allow_negative: bool = False) -> float:
    raw = d.get(key)
    try:
        v = _coerce_numeric(raw, default=None)
    except TypeError:
        raise LossHarvestError(f"{label} {key!r} must be numeric, got bool")
    except OverflowError:
        v = math.inf
    if v is None:
        raise LossHarvestError(f"{label} {key!r} must be numeric, got {raw!r}")
    # An infinite quantity matched no replacement share (matched / inf is 0),
    # and a NaN basis read as no loss at all.
    if not math.isfinite(v):
        raise LossHarvestError(f"{label} {key!r} must be a finite number")
    if not allow_negative and v < 0:
        raise LossHarvestError(f"{label} {key!r} cannot be negative (got {v})")
    return float(v)


# Every key the scanner reads. An unknown key is refused, not ignored: a
# misspelled `planned_sales`, lot `owner` or buy `owner_is_taxpayer` read as
# absent prices a plan the filer did not ask for, and a spouse's loss can
# enter the savings or a spouse's buy pass as a lot's own acquisition.
HOLDINGS_KEYS = frozenset({
    "as_of", "lots", "planned_purchases_through", "planned_sales", "recent_transactions",
    "transaction_coverage", "wa_harvest", "wash_sale_classifications",
})
LOT_KEYS = frozenset({
    "id", "ticker", "account", "acquired", "quantity", "cost_basis", "current_value",
    "tax_advantaged", "owner",
})
# `amount` is the trade's cash total. The scanner prices from `cost_basis`
# and does not read it, but the documented example carries it.
TXN_KEYS = frozenset({
    "ticker", "account", "date", "kind", "quantity", "account_type", "cost_basis",
    "owner_is_taxpayer", "amount",
})


def _refuse_unknown_keys(data: dict, allowed: frozenset, where: str) -> None:
    # The message names the allowed keys and never echoes the file's own: a
    # key in a converted brokerage file can carry account data.
    if data.keys() - allowed:
        raise LossHarvestError(f"{where} has keys the tax-harvest schema does not define; "
                               f"allowed: {', '.join(sorted(allowed))}")


def parse_holdings(data: dict, *, today: datetime.date, owner_required: bool = False,
                   spouse_excluded: bool = False
                   ) -> 'tuple[list[HoldingLot], list[dict], datetime.date]':
    """Validate + normalize a holdings.json payload.

    Returns (lots_with_metadata, recent_transactions, as_of_date).
    Per-lot work: parses acquired date, derives holding period, computes unrealized
    loss (>= 0). Wash-sale state is set to optimistic defaults (clear / no
    disallowance) here; `_apply_wash_sale_prorate` (called by build_harvest)
    matches reviewed replacement purchases to the planned sales in sale order.
    Sets `est_value_per_dollar` to 0 here — caller fills it after rate kwargs.
    """
    if not isinstance(data, dict):
        raise LossHarvestError("holdings.json must be a JSON object.")
    _refuse_unknown_keys(data, HOLDINGS_KEYS, "holdings.json top level")
    lots_raw = data.get("lots")
    if not isinstance(lots_raw, list) or len(lots_raw) == 0:
        raise LossHarvestError("holdings.json must contain at least one lot under 'lots'.")
    as_of_raw = data.get("as_of")
    as_of = _parse_txn_date(as_of_raw, "as_of") if as_of_raw else today

    # Absent or null is "not listed"; any other non-list (`{}`, false, "") is
    # refused rather than read as an empty list (AA127).
    recent = data.get("recent_transactions")
    if recent is None:
        recent = []
    elif not isinstance(recent, list):
        raise LossHarvestError("'recent_transactions' must be a list when present.")
    # Each transaction must be a JSON object — mirrors the per-lot
    # `isinstance(raw, dict)` check below. A non-dict (string, null, list,
    # number) hand-edited into the file would otherwise raise an uncaught
    # AttributeError deep in _apply_wash_sale_prorate when it calls
    # txn.get(...), surfacing as an ugly Python traceback instead of the
    # clean LossHarvestError → "ERROR: ..." path the CLI uses.
    for idx, txn in enumerate(recent):
        if not isinstance(txn, dict):
            raise LossHarvestError(
                f"recent_transactions[{idx}] must be a JSON object, got {txn!r}")
        _refuse_unknown_keys(txn, TXN_KEYS, f"recent_transactions[{idx}]")
        if txn.get("account") is not None and not isinstance(txn["account"], str):
            raise LossHarvestError(f"recent_transactions[{idx}] account must be a string or null")

    lots: 'list[HoldingLot]' = []
    seen_ids: set = set()
    for idx, raw in enumerate(lots_raw):
        if not isinstance(raw, dict):
            raise LossHarvestError(f"lot #{idx} must be a JSON object")
        _refuse_unknown_keys(raw, LOT_KEYS, f"lot #{idx}")
        lot_id = _required_str(raw, "id", f"lot #{idx}")
        if lot_id in seen_ids:
            raise LossHarvestError(f"lot id {lot_id!r} must be unique across holdings")
        seen_ids.add(lot_id)
        ticker = _required_str(raw, "ticker", f"lot {lot_id}").upper()
        account = _required_str(raw, "account", f"lot {lot_id}")
        acquired = _parse_txn_date(raw.get("acquired"), f"lot {lot_id} acquired")
        if acquired > as_of:
            raise LossHarvestError(
                f"lot {lot_id} acquired={acquired.isoformat()} is in the future of "
                f"as_of={as_of.isoformat()}; cannot harvest unowned shares")
        quantity = _required_num(raw, "quantity", f"lot {lot_id}")
        # Zero-quantity is a closed/empty lot (e.g., the brokerage export still
        # carries the row after a full sell). It must NOT enter the harvest
        # plan — `unrealized_loss = basis - value` would otherwise recommend
        # selling shares the taxpayer no longer owns and inflate fed_savings.
        # cost_basis=0 (gift / employer match) and current_value=0 (worthless
        # security, §165(g) harvest case) are both legitimate and allowed.
        if quantity <= 0:
            raise LossHarvestError(
                f"lot {lot_id} quantity must be > 0 (got {quantity}); "
                "closed/empty lots cannot be harvested — remove them from holdings.json"
            )
        basis = _required_num(raw, "cost_basis", f"lot {lot_id}")
        value = _required_num(raw, "current_value", f"lot {lot_id}")
        tax_advantaged = raw.get("tax_advantaged")
        if not isinstance(tax_advantaged, bool):
            raise LossHarvestError(
                f"lot {redact(lot_id)} 'tax_advantaged' must be a JSON boolean (true/false)")
        owner = raw.get("owner")
        if (owner_required or owner is not None) and owner not in ("taxpayer", "spouse"):
            raise LossHarvestError(f"lot {redact(lot_id)} 'owner' must be 'taxpayer' or 'spouse'")
        loss = round(max(0.0, basis - value), 2)
        period = derive_holding_period(acquired, as_of)
        # Only a joint return reports the spouse's losses.
        allowed_loss = 0.0 if spouse_excluded and owner == "spouse" else loss
        lots.append(HoldingLot(
            id=lot_id, ticker=ticker, account=account, acquired=acquired,
            quantity=quantity, cost_basis=basis, current_value=value,
            unrealized_loss=loss, holding_period=period,
            tax_advantaged=tax_advantaged, owner=owner,
            disallowed_loss=0.0, allowed_loss=allowed_loss,
            wash_sale_status="clear", wash_sale_blocked=False, wash_sale_reason=None,
            est_value_per_dollar=0.0,
        ))
    return lots, recent, as_of


def parse_transaction_coverage(data: dict) -> 'dict | None':
    """The holder's statement of what transaction history `recent_transactions` holds.

    AA127: an absent list used to read as "no purchases", so every losing lot
    was cleared and the savings counted losses a spouse's or an IRA's purchase
    may already have disallowed, over-stating the figure a filer acts on. The
    statement names every account §1091 reaches and the dates its history
    spans. None means the file makes no statement, which holds every taxable
    losing lot back rather than clearing it. A malformed statement is refused,
    so a typo neither clears a lot nor turns a refusal into a quiet hold.
    """
    raw = data.get("transaction_coverage")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise LossHarvestError("transaction_coverage must be a JSON object with "
                               "accounts, from and through")
    accounts = raw.get("accounts")
    if (not isinstance(accounts, list) or not accounts
            or any(not isinstance(a, str) or not a.strip() for a in accounts)):
        raise LossHarvestError("transaction_coverage.accounts must name every account "
                               "§1091 reaches, each by a non-empty label")
    start = _parse_txn_date(raw.get("from"), "transaction_coverage.from")
    end = _parse_txn_date(raw.get("through"), "transaction_coverage.through")
    if start > end:
        raise LossHarvestError("transaction_coverage.from is after its through date")
    return {"accounts": [a.strip() for a in accounts], "from": start, "through": end}


def _account_key(label) -> str:
    """How account labels compare everywhere here: trimmed, case-insensitive."""
    return (label or "").strip().lower()


def _coverage_gap(coverage: 'dict | None', lots: 'list[HoldingLot]',
                  txns: 'list[dict]', txns_listed: bool, as_of: datetime.date,
                  today: datetime.date) -> 'str | None':
    """Why the history does not confirm the §1091 window, or None when it does.

    One answer for the whole file, because §1091 reaches every account at once.
    The statement must come with a `recent_transactions` list; span the window
    from 30 days before the sale through the earlier of 30 days after it and
    today (history cannot attest the future, so purchases still to come are
    the interview's to list); name every account the file names on a lot or a
    buy; and be consistent with the lots, so a lot bought inside the window
    needs its buy listed. An account the file never mentions only the interview
    can catch.
    """
    window = datetime.timedelta(days=WASH_SALE_WINDOW_DAYS)
    needed_from, needed_through = as_of - window, min(as_of + window, today)
    if coverage is None:
        return "holdings.json has no transaction_coverage"
    if not txns_listed:
        return "transaction_coverage is stated, but holdings.json has no recent_transactions list"
    if coverage["from"] > needed_from:
        return (f"transaction history starts {coverage['from'].isoformat()}, "
                f"after {needed_from.isoformat()}")
    if coverage["through"] < needed_through:
        return (f"transaction history ends {coverage['through'].isoformat()}, "
                f"before {needed_through.isoformat()}: download the activity of every account again, through that day")
    covered = {_account_key(a) for a in coverage["accounts"]}
    named: 'dict[str, str]' = {}
    for label in [*(l.account for l in lots), *(t.get("account") for t in txns)]:
        if _account_key(label):
            named.setdefault(_account_key(label), label.strip())
    missing = [label for key, label in named.items() if key not in covered]
    if missing:
        return (f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} "
                "not in transaction_coverage.accounts")
    # Shares, not only a buy at the key: a 10-share buy listed beside 60
    # shares bought that day (the taxpayer's 10 and the spouse's 50) cleared
    # the lot the unlisted 50 replace.
    held: 'dict[tuple, float]' = defaultdict(float)
    for l in lots:
        if needed_from <= l.acquired <= as_of + window:
            held[(l.ticker, l.acquired, _account_key(l.account))] += l.quantity
    bought: 'dict[tuple, float]' = defaultdict(float)
    for _, txn, ticker, tdate, qty, _ in _window_buys(txns, as_of):
        bought[(ticker, tdate, _account_key(txn.get("account")))] += qty
    unlisted = [l.id for l in lots if (key := (l.ticker, l.acquired, _account_key(l.account))) in held
                and bought.get(key, 0.0) < held[key] - 1e-9]
    if unlisted:
        return (f"lot {', '.join(unlisted)} was bought inside the wash-sale window, but "
                "recent_transactions lists fewer shares bought that day in that account "
                "(record a later split in the purchase's share count)")
    return None


@dataclass(frozen=True)
class ReplacementPurchase:
    index: int
    ticker: str
    date: datetime.date
    quantity: Fraction | None
    reason: str
    account: str
    account_type: str | None
    cost_basis: float | None
    owner_is_taxpayer: bool | None
    account_key: str

    @property
    def description(self) -> str:
        return f"{self.reason} in {self.account}"


@dataclass(frozen=True)
class ReplacementShares:
    purchase: ReplacementPurchase
    quantity: Fraction | None
    lot: HoldingLot | None = None
    lot_offset: Fraction = Fraction(0)
    # Bought the same day as other owners' lots at this key, so which of the
    # key's shares these are is not settled; a sale meeting them is held.
    unsettled: bool = False
    # A purchase with no quantity, the only buy at its key: the lots there it
    # may have acquired. Their sales are held until it states one, since any
    # shares past theirs replace them (`_match_sales`).
    may_hold: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LossSlice:
    quantity: Fraction
    cents: int
    holding_days: int


@dataclass(frozen=True)
class BasisTransfer:
    offset: Fraction
    quantity: Fraction
    cents: int
    holding_days: int
    sold_lot_id: str


@dataclass
class LotMatch:
    lot: HoldingLot
    original_disallowed: float
    basis_sources: set[str]


def _sale_key(lot: HoldingLot) -> tuple:
    return lot.acquired, -lot.unrealized_loss / lot.quantity, lot.id


def _planned_sales(holdings: dict, candidates: list[HoldingLot]) -> set[str] | None:
    if "planned_sales" not in holdings:
        return None
    supplied = holdings["planned_sales"]
    if not isinstance(supplied, list) or any(
        not isinstance(lot_id, str) or not lot_id.strip() for lot_id in supplied
    ):
        raise LossHarvestError("planned_sales must be a list of losing taxable lot IDs")
    ids = {lot_id.strip() for lot_id in supplied}
    if len(ids) != len(supplied):
        raise LossHarvestError("planned_sales must list each lot ID once")
    if ids - {lot.id for lot in candidates}:
        raise LossHarvestError("planned_sales must name only taxable lots on this return, at a loss or exactly at their cost. A sale of a lot "
                               "at a gain is not priced here: its gain comes off the losses")
    return ids


def _sellable(lots: list[HoldingLot], holdings: dict, *, spouse_excluded: bool) -> list[HoldingLot]:
    """The lots that a plan can sell: every losing one, and one exactly at its cost if `planned_sales` names it.

    New shares stand at their cost when a plan is made before they come in. Their sale can bring the loss that they took from older ones.
    """
    named = holdings.get("planned_sales")
    named = {lot_id.strip() for lot_id in named if isinstance(lot_id, str)} if isinstance(named, list) else set()

    def at_cost(lot: HoldingLot) -> bool:
        return (lot.id in named and round(lot.current_value - lot.cost_basis, 2) == 0
                and not (spouse_excluded and lot.owner == "spouse"))
    return sorted((lot for lot in lots if not lot.tax_advantaged and (lot.allowed_loss > 0 or at_cost(lot))), key=_sale_key)


def _buy_matches_owner(buy: ReplacementPurchase, lot: HoldingLot, shared_owners: bool,
                       spouse_excluded: bool) -> bool:
    if spouse_excluded and lot.owner == "spouse":
        return False
    if buy.owner_is_taxpayer is None:
        return not shared_owners
    return (lot.owner == "spouse") == (buy.owner_is_taxpayer is False)


def _replacement_purchases(
    lots: list[HoldingLot], recent_txns: list[dict], as_of: datetime.date,
) -> list[ReplacementPurchase]:
    """Parse the window's purchases, checking each account type against its lots."""
    account_regimes: dict[str, set[bool]] = defaultdict(set)
    for lot in lots:
        account_regimes[_account_key(lot.account)].add(lot.tax_advantaged)
    buys = []
    for index, txn, ticker, date, quantity, reason in _window_buys(recent_txns, as_of):
        account_key = _account_key(txn.get("account"))
        account_type = txn.get("account_type")
        if account_type not in (None, "taxable", "ira", "roth_ira", "other_tax_advantaged"):
            raise LossHarvestError("replacement account_type must be taxable, ira, "
                                   "roth_ira, other_tax_advantaged, or null")
        owner = txn.get("owner_is_taxpayer")
        if owner is not None and not isinstance(owner, bool):
            raise LossHarvestError("replacement owner_is_taxpayer must be a boolean or null")
        regimes = account_regimes[account_key]
        if account_key and account_type is not None and (
            len(regimes) > 1 or (regimes and (account_type != "taxable") not in regimes)
        ):
            raise LossHarvestError("replacement account_type conflicts with its listed account lots")
        basis = txn.get("cost_basis")
        if basis is not None:
            try:
                basis = _coerce_numeric(basis, default=None)
            except TypeError:
                raise LossHarvestError("replacement cost_basis must be numeric") from None
            if basis is None or not math.isfinite(basis) or basis < 0:
                raise LossHarvestError("replacement cost_basis must be finite and non-negative")
        buys.append(ReplacementPurchase(
            index, ticker, date, None if math.isinf(quantity) else Fraction(str(quantity)),
            reason, txn.get("account") or "account unspecified", account_type, basis, owner,
            account_key))
    return buys


# More same-day orders than this are not priced: every planned sale is held.
SAME_DAY_ORDER_LIMIT = 720
SAME_DAY_ORDER_GAP = ("The file leaves open the order of same-day purchases or of sales of "
                      "lots acquired the same day, and here the order changes the result; list "
                      "fewer sales in planned_sales")
OWNER_KEY_GAP = ("A purchase bought shares the same day as lots of a different owner in "
                 "its account, and which of those shares this sale meets is not settled")
KEY_SHARES_GAP = ("Shares bought the same day in one account belong to more than one holding, "
                  "one of them sold later in this plan, and which of them this sale meets is "
                  "not settled")
SAME_DAY_ORDER_LIMIT_GAP = ("Same-day purchases and sales here can be ordered in more ways than "
                            "the scanner prices; list fewer sales in planned_sales")


def _ticker_groups(tickers: set[str], buys: list[ReplacementPurchase],
                   classifications: dict[tuple[str, str], str]) -> dict[str, str]:
    """Each ticker's group: tickers joined through a planned ticker they are identical to.

    Purchases or sales in different groups never meet the same sale, so the
    order between them cannot change a result.
    """
    parent = {ticker: ticker for ticker in {*tickers, *(buy.ticker for buy in buys)}}

    def root(ticker: str) -> str:
        while parent[ticker] != ticker:
            ticker = parent[ticker]
        return ticker

    for ticker in sorted(tickers):
        for other in sorted(parent):
            if _decision(ticker, other, classifications) == "identical":
                parent[root(other)] = root(ticker)
    return {ticker: root(ticker) for ticker in parent}


def _purchase_orders(
    buys: list[ReplacementPurchase], tickers: set[str],
    classifications: dict[tuple[str, str], str],
) -> tuple[list[list[ReplacementPurchase]], int]:
    """Every order of same-day purchases that can change the match, and how many there are.

    The file has no time of day, so the order of two purchases on one date is
    unknown. Purchases that differ only in amount are interchangeable, so only
    the order between classes is varied, within a group of tickers that can
    replace the same planned sale; past `SAME_DAY_ORDER_LIMIT`, one order.
    """
    group = _ticker_groups(tickers, buys, classifications)

    def relevant(buy: ReplacementPurchase) -> bool:
        return any(_decision(ticker, buy.ticker, classifications) == "identical"
                   for ticker in tickers)

    by_date: dict[datetime.date, dict[tuple, list[ReplacementPurchase]]] = defaultdict(
        lambda: defaultdict(list))
    for buy in buys:
        # A different cost per share changes the matched basis a buy reports.
        unit_cost = (-1 if buy.cost_basis is None or not buy.quantity
                     else Fraction(str(buy.cost_basis)) / buy.quantity)
        by_date[buy.date][(not relevant(buy), group[buy.ticker], buy.ticker, buy.account_key,
                           buy.account_type or "", buy.owner_is_taxpayer is None,
                           buy.owner_is_taxpayer is True, buy.quantity is None,
                           unit_cost)].append(buy)
    per_date = []
    count = 1
    for date in sorted(by_date):
        classes = by_date[date]
        for members in classes.values():
            members.sort(key=lambda buy: (
                buy.quantity or 0, buy.cost_basis if buy.cost_basis is not None else -1,
                buy.account))
        keys = sorted(classes)
        groups: dict[str, list[tuple]] = defaultdict(list)
        for key in keys:
            if not key[0]:
                groups[key[1]].append(key)
        count *= math.prod(math.factorial(len(members)) for members in groups.values())
        fixed = [buy for key in keys if key[0] for buy in classes[key]]
        choices = ([[members] for members in groups.values()] if count > SAME_DAY_ORDER_LIMIT
                   else [[list(order) for order in itertools.permutations(members)]
                         for members in groups.values()])
        per_date.append([[buy for order in combo for key in order for buy in classes[key]] + fixed
                         for combo in itertools.product(*choices)])
    return [[buy for day in combo for buy in day]
            for combo in itertools.product(*per_date)], count


def _lots_at_key(lots: list[HoldingLot]) -> dict[tuple, list[HoldingLot]]:
    at_key: dict[tuple, list[HoldingLot]] = defaultdict(list)
    for lot in sorted(lots, key=_sale_key):
        at_key[(lot.ticker, lot.acquired, _account_key(lot.account))].append(lot)
    return at_key


def _sale_orders(candidates: list[HoldingLot], touched: set[str], group: dict[str, str],
                 planned: set[str] | None = None) -> tuple[list[list[HoldingLot]], int]:
    """Every order of the sales the file leaves open, and how many there are.

    Reg. §1.1091-1(b) disallows the loss shares in the order they were
    acquired, so lots acquired the same day are tied. A same-day class of
    one ticker group is reordered once one of its lots is `touched` (meets or
    receives shares in some order): a class none of whose lots takes anything
    changes nothing wherever its lots stand. Past `SAME_DAY_ORDER_LIMIT`, the
    `_sale_key` order alone.
    """
    ties: dict[tuple, list[int]] = defaultdict(list)
    for position, lot in enumerate(candidates):
        if planned is None or lot.id in planned:   # a lot left unsold has no place to vary
            ties[(lot.acquired, group.get(lot.ticker, lot.ticker))].append(position)
    # A lot that takes nothing where it stands could take shares from a
    # touched lot ahead of it, so a touched class is reordered whole.
    tied = [positions for positions in ties.values()
            if len(positions) > 1 and any(candidates[index].id in touched for index in positions)]
    count = math.prod(math.factorial(len(positions)) for positions in tied)
    if count > SAME_DAY_ORDER_LIMIT:
        return [candidates], count
    orders = []
    for combo in itertools.product(*(itertools.permutations(positions) for positions in tied)):
        order = list(candidates)
        for positions, arranged in zip(tied, combo):
            for position, source in zip(positions, arranged):
                order[position] = candidates[source]
        orders.append(order)
    return orders, count


def _replacement_shares(
    lots: list[HoldingLot], buys: list[ReplacementPurchase], *, spouse_excluded: bool,
) -> list[ReplacementShares]:
    """Link each acquisition share, in the order given, to at most one lot at its key.

    Which of a key's alike shares are whose is not settled; `_match_sales`
    holds a sale whose result depends on it (KEY_SHARES_GAP).
    """
    arranged = _lots_at_key(lots)
    buys_at_key = Counter((buy.ticker, buy.date, buy.account_key) for buy in buys)
    key_buys: dict[tuple, list[ReplacementPurchase]] = defaultdict(list)
    for buy in buys:
        if buy.quantity is not None:
            key_buys[(buy.ticker, buy.date, buy.account_key)].append(buy)
    # Each known-quantity buy's shares, in the order the key's arrangement
    # lays them: the key's shares are one stream in buy order, and each lot,
    # or None for the shares no listed lot holds, takes the next run of it.
    runs: dict[int, list[ReplacementShares]] = {}
    for key, in_key in key_buys.items():
        order = [*arranged[key], None]
        key_lots = [lot for lot in order if lot is not None]
        shared_owners = (any(lot.owner == "spouse" for lot in key_lots)
                         and any(lot.owner != "spouse" for lot in key_lots))
        total = sum((buy.quantity or Fraction(0) for buy in in_key), Fraction(0))
        held = sum((Fraction(str(lot.quantity)) for lot in key_lots), Fraction(0))
        if all(_buy_matches_owner(buy, lot, shared_owners, spouse_excluded)
               for buy in in_key for lot in key_lots):
            stream = [[buy, buy.quantity] for buy in in_key]
            position = 0
            for holder in order:
                size = Fraction(str(holder.quantity)) if holder else max(Fraction(0), total - held)
                offset = Fraction(0)
                while size > 0 and position < len(stream):
                    buy, left = stream[position]
                    take = min(size, left)
                    runs.setdefault(id(buy), []).append(
                        ReplacementShares(buy, take, holder, offset) if holder
                        else ReplacementShares(buy, take))
                    offset += take
                    size -= take
                    stream[position][1] = left - take
                    if stream[position][1] == 0:
                        position += 1
            continue
        # Owners differ: link each buy to the lots its owner may hold, and
        # hold any sale that meets these shares, since which are which is
        # not settled when the key has more than one place for them.
        unsettled = len(key_lots) + (total > held) > 1
        next_offset = {lot.id: Fraction(0) for lot in key_lots}
        for buy in in_key:
            remaining = buy.quantity or Fraction(0)
            pieces = []
            for lot in key_lots:
                if remaining == 0:
                    break
                if not _buy_matches_owner(buy, lot, shared_owners, spouse_excluded):
                    continue
                linked = min(remaining, Fraction(str(lot.quantity)) - next_offset[lot.id])
                if linked <= 0:
                    continue
                pieces.append(ReplacementShares(buy, linked, lot, next_offset[lot.id], unsettled))
                next_offset[lot.id] += linked
                remaining -= linked
            if remaining:
                pieces.append(ReplacementShares(buy, remaining, unsettled=unsettled))
            runs[id(buy)] = pieces
    fragments = []
    for buy in buys:
        key = (buy.ticker, buy.date, buy.account_key)
        if buy.quantity is not None:
            fragments.extend(runs.get(id(buy), []))
            continue
        same_key_lots = [lot for lot in arranged[key] if lot is not None]
        shared_owners = (any(lot.owner == "spouse" for lot in same_key_lots)
                         and any(lot.owner != "spouse" for lot in same_key_lots))
        # Alone at its key, it may have acquired any lot there its owner may
        # hold. Beside another buy it stays a replacement of unknown size.
        owned = [lot for lot in same_key_lots if buys_at_key[key] == 1
                 and _buy_matches_owner(buy, lot, shared_owners, spouse_excluded)]
        lone = same_key_lots[0] if len(same_key_lots) == buys_at_key[key] == 1 else None
        linked = lone if lone in owned else None
        fragments.append(ReplacementShares(
            buy, None, linked, may_hold=frozenset(lot.id for lot in owned)))
    return fragments


def _loss_slices(lot: HoldingLot, transfers: list[BasisTransfer],
                 as_of: datetime.date) -> list[LossSlice]:
    """Split a sold lot at the share boundaries where its basis and term change."""
    lot_quantity = Fraction(str(lot.quantity))
    lot_cents = round(lot.unrealized_loss * 100)
    own_days = (as_of - lot.acquired).days
    offset = Fraction(0)
    allocated = 0
    slices = []
    for transfer in sorted(transfers, key=lambda entry: entry.offset):
        if offset < transfer.offset:
            cumulative = round(lot_cents * transfer.offset / lot_quantity)
            slices.append(LossSlice(transfer.offset - offset, cumulative - allocated, own_days))
            allocated = cumulative
        offset = transfer.offset + transfer.quantity
        cumulative = round(lot_cents * offset / lot_quantity)
        slices.append(LossSlice(
            transfer.quantity, cumulative - allocated + transfer.cents,
            own_days + transfer.holding_days))
        allocated = cumulative
    if offset < lot_quantity:
        slices.append(LossSlice(lot_quantity - offset, lot_cents - allocated, own_days))
    return slices


def _basis_adjustment(
    fragment: ReplacementShares, sold_days: int, quantity: Fraction, cents: int, *,
    applies_to_later_sale: bool,
) -> dict:
    buy = fragment.purchase
    lot = fragment.lot
    taxable = buy.quantity is not None and (
        buy.account_type == "taxable" or (lot is not None and not lot.tax_advantaged))
    # Rev. Rul. 2008-5 covers only the seller's own IRA.
    ira = (buy.quantity is not None and buy.account_type in ("ira", "roth_ira")
           and buy.owner_is_taxpayer is True)
    before = (round(buy.cost_basis * float(quantity / buy.quantity), 2)
              if taxable and buy.cost_basis is not None and buy.quantity else None)
    loss = cents / 100
    return {
        "replacement_purchase_index": buy.index,
        "replacement_acquired": buy.date.isoformat(),
        "replacement_ticker": buy.ticker,
        "replacement_account": buy.account,
        "replacement_lot_id": lot.id if lot else None,
        "applied_to_later_sale": applies_to_later_sale,
        "account_type": buy.account_type,
        "owner_is_taxpayer": buy.owner_is_taxpayer,
        "matched_quantity": float(quantity),
        "disallowed_loss": loss,
        "basis_increase": loss if taxable else 0.0 if ira else None,
        "permanent_loss": loss if ira else 0.0 if taxable else None,
        "matched_basis_before": before,
        "matched_basis_after": None if before is None else round(before + loss, 2),
        "holding_period_days_added": sold_days if taxable else None,
        "complete": taxable or ira,
    }


def _slice_kind(part: LossSlice) -> tuple:
    return part.holding_days, Fraction(part.cents) / part.quantity


SLICE_GAP = ("Shares of this lot carry different basis or holding periods, and they meet "
             "replacements or stay allowed in different parts; the shares of one purchase "
             "share a date, so Reg. §1.1091-1 does not settle which part is which")


def _match_sales(
    sales: list[HoldingLot], replacements: list[ReplacementShares], as_of: datetime.date,
    classifications: dict[tuple[str, str], str],
) -> dict[str, LotMatch]:
    """Match the selected sales, using every acquisition share at most once."""
    positions = {lot.id: index for index, lot in enumerate(sales)}
    # Who holds each purchase key's shares: its lots, and None for shares no
    # listed lot holds. The shares of one day's purchase are alike, so which
    # holder's shares a sale meets is not settled.
    def key_of(fragment: ReplacementShares) -> tuple:
        return fragment.purchase.ticker, fragment.purchase.date, fragment.purchase.account_key

    holders: dict[tuple, set[str | None]] = defaultdict(set)
    for fragment in replacements:
        buy = fragment.purchase
        holders[(buy.ticker, buy.date, buy.account_key)].add(
            fragment.lot.id if fragment.lot is not None else None)
    used = [Fraction(0) for _ in replacements]
    consumers: list[set[str]] = [set() for _ in replacements]
    pending: dict[str, list[BasisTransfer]] = defaultdict(list)
    matched = {}
    for position, lot in enumerate(sales):
        reasons, gaps = [], []
        incoming = pending[lot.id]
        basis_sources = {transfer.sold_lot_id for transfer in incoming}
        sell_with = set(basis_sources)
        slices = _loss_slices(lot, incoming, as_of)
        available = []
        for index, fragment in enumerate(replacements):
            if lot.id in fragment.may_hold:
                gaps.append(f"Record the quantity of {fragment.purchase.description}, bought with "
                            "this lot, in recent_transactions")
                continue
            if fragment.lot is not None and fragment.lot.id == lot.id:
                continue
            buy = fragment.purchase
            decision = _decision(lot.ticker, buy.ticker, classifications)
            if decision is None:
                gaps.append(f"Record a wash_sale_classifications decision for {buy.description} "
                            f"against {lot.ticker}")
            elif decision == "identical":
                sell_with.update(consumers[index])
                if fragment.quantity is None or used[index] < fragment.quantity:
                    available.append(index)
                    if fragment.unsettled:
                        gaps.append(OWNER_KEY_GAP)

        if not any(part.cents for part in slices):
            # A sale with no loss takes no replacement, so nothing about it needs a review.
            available, gaps, sell_with = [], [], set()

        # What each purchase key has left for this sale, before it takes any.
        left_at_key: dict[tuple, Fraction | None] = {}
        for index in available:
            fragment = replacements[index]
            key = key_of(fragment)
            left = (None if fragment.quantity is None or left_at_key.get(key, 0) is None
                    else (left_at_key.get(key) or 0) + fragment.quantity - used[index])
            left_at_key[key] = left
        taken_at_key: dict[tuple, Fraction] = defaultdict(Fraction)
        adjustments = []
        # Every slice continues where the previous slice stopped in the same pool.
        replacement_cursor = 0
        matched_quantity = Fraction(0)
        short_cents = long_cents = disallowed_cents = 0
        # Where each kind of slice went: a replacement, or allowed.
        destinations: set = set()
        for loss_slice in sorted(slices, key=lambda part: tuple(-key for key in _slice_kind(part))):
            if not loss_slice.cents:
                # §1091 disallows a loss. Shares without one take no replacement from a sale that has one.
                destinations.add("allowed")
                continue
            used_shares = Fraction(0)
            used_cents = 0
            while used_shares < loss_slice.quantity and replacement_cursor < len(available):
                index = available[replacement_cursor]
                fragment = replacements[index]
                remaining = loss_slice.quantity - used_shares
                taken = remaining if fragment.quantity is None else min(
                    remaining, fragment.quantity - used[index])
                used_shares += taken
                cumulative = round(loss_slice.cents * used_shares / loss_slice.quantity)
                cents = cumulative - used_cents
                used_cents = cumulative
                target = fragment.lot
                applies = (fragment.quantity is not None and target is not None
                           and positions.get(target.id, -1) > position)
                if applies and target is not None:
                    pending[target.id].append(BasisTransfer(
                        fragment.lot_offset + used[index], taken, cents,
                        loss_slice.holding_days, lot.id))
                adjustments.append(_basis_adjustment(
                    fragment, loss_slice.holding_days, taken, cents,
                    applies_to_later_sale=applies))
                reasons.append(fragment.purchase.reason)
                taken_at_key[key_of(fragment)] += taken
                consumers[index].add(lot.id)
                destinations.add(index)
                used[index] += taken
                if used[index] == fragment.quantity:
                    replacement_cursor += 1
            matched_quantity += used_shares
            disallowed_cents += used_cents
            allowed = loss_slice.cents - used_cents
            if used_shares < loss_slice.quantity:
                destinations.add("allowed")
            if loss_slice.holding_days > LT_THRESHOLD_DAYS:
                long_cents += allowed
            else:
                short_cents += allowed

        for key, taken in taken_at_key.items():
            others = holders[key] - {lot.id}
            if (taken and (left_at_key[key] is None or taken < left_at_key[key])
                    and len(others) > 1
                    and any(positions.get(other or "", -1) > position for other in others)):
                # It takes part of shares more than one holding owns, one of
                # them sold later, so whether its loss passes into that sale
                # depends on which shares are whose, and that is not settled.
                gaps.append(KEY_SHARES_GAP)
        if len(destinations) > 1 and len({_slice_kind(part) for part in slices}) > 1:
            # Which slice meets which replacement is not settled, and here it
            # changes where the loss goes, so the sale is held.
            gaps.append(SLICE_GAP)
        lot_quantity = Fraction(str(lot.quantity))
        status: Literal["clear", "partial", "fully_blocked"] = "clear"
        if matched_quantity == lot_quantity:
            status = "fully_blocked"
        elif matched_quantity:
            status = "partial"
        priced = replace(
            lot, allowed_loss=(short_cents + long_cents) / 100,
            disallowed_loss=disallowed_cents / 100, short_term_loss=short_cents / 100,
            long_term_loss=long_cents / 100, wash_sale_status=status,
            wash_sale_blocked=status == "fully_blocked",
            wash_sale_reason="; ".join(dict.fromkeys(reasons)) or None,
            wash_sale_adjustments=adjustments, classification_gaps=list(dict.fromkeys(gaps)),
            sell_with=sorted(sell_with - {lot.id}, key=positions.__getitem__),
            basis_received=sum(entry.cents for entry in incoming) / 100,
        )
        original_disallowed = round(
            round(lot.unrealized_loss * 100) * matched_quantity / lot_quantity) / 100
        matched[lot.id] = LotMatch(priced, original_disallowed, basis_sources)
    return matched


def _omitted_gaps(lot: HoldingLot, *, held: bool, explicit: bool, history_gap: str | None,
                  order_gap: str | None) -> list[str]:
    """The reasons a sale left out of the plan was held back."""
    if not held or history_gap:
        return lot.classification_gaps
    gaps = [*lot.classification_gaps, *([order_gap] if order_gap else [])]
    if explicit and not gaps:
        gaps = ["Another sale is held, and the entire planned_sales set is priced only as a whole"]
    return gaps


def _price_plan(
    lots: list[HoldingLot], candidates: list[HoldingLot], declared: set[str] | None,
    replacements: list[ReplacementShares], as_of: datetime.date,
    classifications: dict[tuple[str, str], str], history_gap: str | None,
    order_gap: str | None = None,
) -> tuple[list[HoldingLot], list[str]]:
    """Price the planned sales, dropping from a default plan any sale that drops out.

    A held sale (history or classification gap, or `order_gap`) leaves the plan;
    an explicit plan with one held sale is held whole. A default-plan sale with
    no allowed loss stays only when a later kept sale takes its basis.
    """
    selected = {lot.id for lot in candidates} if declared is None else declared.copy()
    omitted: dict[str, HoldingLot] = {}
    kept_out: dict[str, str] = {}   # default-plan sales dropped for an unsettled lot, and why
    while True:
        sales = [lot for lot in candidates if lot.id in selected]
        matched = _match_sales(sales, replacements, as_of, classifications)
        held = {lot_id for lot_id, result in matched.items()
                if history_gap or order_gap or result.lot.classification_gaps}
        if declared is not None:
            # The price of an explicit set cannot silently turn into a subset price.
            held = set(selected) if held else set()
            required = selected - held
        else:
            # A lot unsettled only by the basis earlier sales pass into it is
            # kept, and those sales leave the plan instead.
            unsettled = {lot_id for lot_id in held
                         if matched[lot_id].lot.classification_gaps == [SLICE_GAP]
                         and not (history_gap or order_gap)}
            held -= unsettled
            sources = {source for lot_id in unsettled for source in matched[lot_id].basis_sources}
            for lot_id in sorted(unsettled):
                for source in matched[lot_id].basis_sources:
                    kept_out.setdefault(source, (
                        f"Sold with lot {lot_id}, this sale passes basis into shares of that lot "
                        "whose match Reg. §1.1091-1 does not settle, so the plan keeps it"))
            required = set()
            for lot in reversed(sales):
                result = matched[lot.id]
                if lot.id not in held and (result.lot.allowed_loss > 0 or lot.id in required
                                           or lot.id in unsettled):
                    required.add(lot.id)
                    # The earlier sales it relies on stay: those passing basis
                    # into it, and those taking replacement shares that would
                    # otherwise replace it (`sell_with`). Dropping one moves the
                    # shares onto this sale and can cascade down the plan.
                    required.update(set(result.lot.sell_with) - (
                        result.basis_sources if lot.id in unsettled else set()))
            required -= sources
        dropped = (selected - required) | held
        if not dropped:
            break
        for lot_id in dropped:
            result = matched[lot_id]
            lot = result.lot
            omitted[lot_id] = replace(
                lot, allowed_loss=round(lot.unrealized_loss - result.original_disallowed, 2),
                disallowed_loss=result.original_disallowed, short_term_loss=0, long_term_loss=0,
                basis_received=0, sell_with=[], history_gap=history_gap,
                classification_gaps=(
                    [kept_out[lot_id]] if lot_id in kept_out and lot_id not in held
                    else _omitted_gaps(lot, held=lot_id in held, explicit=declared is not None,
                                       history_gap=history_gap, order_gap=order_gap)),
                wash_sale_adjustments=(
                    [] if lot.basis_received or any(a["applied_to_later_sale"]
                                                   for a in lot.wash_sale_adjustments)
                    else lot.wash_sale_adjustments),
            )
        selected -= dropped
    return [
        matched[lot.id].lot if lot.id in matched else omitted.get(lot.id, lot)
        for lot in lots
    ], [lot.id for lot in sales]


def _replacement_basis(sold: list[HoldingLot]) -> dict[str, float]:
    """Deferred, permanent and unresolved loss of the sold lots, a transfer counted once."""
    basis = {"deferred": 0.0, "permanent": 0.0, "unresolved": 0.0}
    for lot in sold:
        for adjustment in lot.wash_sale_adjustments:
            if adjustment["applied_to_later_sale"]:
                continue
            if adjustment["basis_increase"] is None:
                basis["unresolved"] += adjustment["disallowed_loss"]
            else:
                basis["deferred"] += adjustment["basis_increase"]
                basis["permanent"] += adjustment["permanent_loss"]
    return basis


@dataclass
class PricedPlan:
    lots: list[HoldingLot]
    sales: list[str]                      # execution order
    long_term_not_lowest: bool = False    # another order puts less LT loss on a planned lot
    basis_floor: dict[str, float] | None = None   # deferred / permanent every order agrees on
    order_matters: bool = False           # some figure or attribution differs by order


def _apply_wash_sale_prorate(
    lots: list[HoldingLot], recent_txns: list[dict], as_of: datetime.date,
    classifications: dict[tuple[str, str], str], holdings: dict,
    history_gap: str | None, *, spouse_excluded: bool = False,
) -> PricedPlan:
    """Choose the planned sales and price them under §1091 matching.

    The file has no time of day, so each order of same-day purchases that can
    change the match is priced. The order allowing the least loss is used only
    when its sale set, re-priced in every order, is lowest in both short- and
    long-term loss: every saving (federal, state) and each carryforward term
    only grows with either term's loss, so no other order can come in below it.
    Otherwise, or when there are too many orders to price, every planned sale
    is held: another order could save less.

    Also reports whether another order puts less long-term loss on some
    planned lot (Washington prices each lot's own, which the totals do not
    bound); when the deferred / permanent split differs by order, the amounts
    every order agrees on; and whether any figure or attribution differs by
    order, which limits the figures to a sale on `as_of`: a later date can
    move another order's tacked holding period past a year.
    """
    candidates = _sellable(lots, holdings, spouse_excluded=spouse_excluded)
    declared = _planned_sales(holdings, candidates)
    buys = _replacement_purchases(lots, recent_txns, as_of)
    # Only the planned sales' tickers decide which orders can matter.
    tickers = {lot.ticker for lot in candidates if declared is None or lot.id in declared}
    group = _ticker_groups(tickers, buys, classifications)
    buy_orders, purchase_count = _purchase_orders(buys, tickers, classifications)

    def price(order: tuple, plan: set[str] | None,
              order_gap: str | None = None) -> tuple[list[HoldingLot], list[str]]:
        buy_order, sale_order = order
        replacements = _replacement_shares(lots, buy_order, spouse_excluded=spouse_excluded)
        return _price_plan(lots, sale_order, plan, replacements, as_of, classifications,
                           history_gap, order_gap)

    def sold(plan: tuple[list[HoldingLot], list[str]]) -> list[HoldingLot]:
        sales = set(plan[1])
        return [lot for lot in plan[0] if lot.id in sales]

    def terms(plan: tuple[list[HoldingLot], list[str]]) -> tuple[int, int]:
        return (sum(round(lot.short_term_loss * 100) for lot in sold(plan)),
                sum(round(lot.long_term_loss * 100) for lot in sold(plan)))

    def long_term_not_lowest(plans: list[tuple[list[HoldingLot], list[str]]], chosen: int) -> bool:
        """Whether another order puts less long-term loss on some lot than `chosen` does."""
        by_lot = [{lot.id: round(lot.long_term_loss * 100) for lot in sold(plan)} for plan in plans]
        return any(cents > other.get(lot_id, 0) + 1
                   for lot_id, cents in by_lot[chosen].items() for other in by_lot)

    # A sale that meets no replacement share and receives no basis changes
    # nothing for the others wherever it stands, so tied sales are reordered
    # only once they are touched in some order, until no new one is.
    touched: set[str] = set()
    while True:
        sale_orders, sequenced = _sale_orders(candidates, touched, group, declared)
        complete = purchase_count * sequenced <= SAME_DAY_ORDER_LIMIT
        # An order is a purchase order and an order of the sales of lots
        # acquired the same day.
        orders = ([(buy_order, sale_order) for buy_order in buy_orders
                   for sale_order in sale_orders]
                  if complete else [(buy_orders[0], sale_orders[0])])
        plans = [price(order, declared) for order in orders]
        best = min(range(len(plans)), key=lambda index: (sum(terms(plans[index])),
                                                          terms(plans[index])))
        repriced = plans
        if declared is None and len({tuple(plan[1]) for plan in plans}) > 1:
            # A default plan is the set the user sells; price that set in every order.
            chosen = set(plans[best][1])
            repriced = [price(order, chosen) for order in orders]
        grow = {lot.id for plan in (*plans, *repriced) for lot in sold(plan)
                if lot.wash_sale_adjustments or lot.basis_received} - touched
        if not complete or not grow:
            break
        touched |= grow
    totals = [terms(plan) for plan in repriced]
    # Splitting a sold lot's loss across shares rounds each part to the cent,
    # so orders that agree can differ by a cent a sold lot.
    slack = max(len(plan[1]) for plan in repriced)
    if complete and all(all(mine <= theirs + slack for mine, theirs in zip(totals[best], other))
                        for other in totals):
        splits = [_replacement_basis(sold(plan)) for plan in repriced]
        floor = None
        if any(abs(split[key] - splits[0][key]) * 100 > slack
               for split in splits for key in ("deferred", "permanent")):
            floor = {key: min(split[key] for split in splits) for key in ("deferred", "permanent")}
        signatures = {tuple(sorted(
            (lot.id, lot.short_term_loss, lot.long_term_loss,
             tuple((a["replacement_purchase_index"], a["matched_quantity"], a["disallowed_loss"],
                    a["matched_basis_after"]) for a in lot.wash_sale_adjustments))
            for lot in sold(plan)))
            for plan in repriced}
        return PricedPlan(*plans[best], long_term_not_lowest(repriced, best), floor,
                          len(signatures) > 1)
    return PricedPlan(*price(orders[best], declared,
                             SAME_DAY_ORDER_GAP if complete else SAME_DAY_ORDER_LIMIT_GAP))


# --------------------------------------------------------------------------
# Rate helpers
# --------------------------------------------------------------------------

def _ordinary_marginal_rate(brackets: list, taxable_income: float) -> float:
    """Return the marginal ordinary-income rate at `taxable_income`.

    Each bracket entry is {"rate", "min", "max"} (max may be None for top bracket).
    """
    if not brackets:
        return 0.0
    for b in brackets:
        bmax = b.get("max")
        if bmax is None or taxable_income < bmax:
            return float(b.get("rate", 0.0))
    return float(brackets[-1].get("rate", 0.0))


def _ltcg_marginal_rate(taxable_income: float, cg_zero: 'float | None',
                        cg_fifteen: 'float | None') -> float:
    """0%, 15%, or 20% based on where taxable income lands."""
    if cg_zero is None or cg_fifteen is None:
        return 0.15  # safe planning default when tax_law incomplete
    if taxable_income <= cg_zero:
        return 0.0
    if taxable_income <= cg_fifteen:
        return 0.15
    return 0.20


def _state_marginal_rate(tax_law: dict, filing_status: 'str | None',
                         agi_proxy: float) -> 'tuple[bool, float | None]':
    """(modeled, rate) — derived from tax_law.state.brackets at `agi_proxy`.

    Returns (False, None) when there are no state brackets — caller renders the
    "state not modeled" banner and reports $0 state savings instead of guessing.
    The taxpayer's state of residence may simply have no income tax (TX, FL, …).

    `state.type == "none"` ALWAYS wins over brackets content (Codex
    round-12 P1, the harvest twin of projection.project_state_tax's same
    fix): round-11 taught tax_law_fetcher.check_freshness to flag a
    type-none cache carrying leftover real brackets as a contradiction, but
    this function reads the cache directly and never calls check_freshness
    — build_harvest's `cache_mismatch` guard (from _resolve_state_no_income
    _tax) is None for a MATCHING code/year, so a `code: "FL", type: "none"`
    cache with leftover CA brackets (copied/partially replaced, never
    stripped) would otherwise reach `_ordinary_marginal_rate` and fabricate
    state harvest savings. Checked FIRST so contradictory brackets can
    never be reached.

    The INVERSE regime contradiction is also rejected (Codex round-15 P2,
    projection.project_state_tax's twin fix): a `code` that IS a
    legitimate no-tax state for this cache's OWN declared year (per
    `_none_type_allowed`) must never be trusted for bracket-based rate
    math regardless of what `type` claims — a
    `code: "FL", type: "graduated_income"` cache with leftover CA brackets
    would otherwise sail past the `type == "none"` guard above (which only
    fires when type actually says "none") and fabricate state harvest
    savings from CA's real brackets under an FL taxpayer.
    """
    state = tax_law.get("state") or {}
    if state.get("type") == "none":
        return False, None
    _regime_code = _cache_state_code(state)
    if _regime_code is not None and _none_type_allowed(
            _regime_code, tax_law.get("tax_year")):
        return False, None
    # TN NEVER gets generic bracket math (Codex round-23 P2, projection.
    # project_state_tax's twin fix): post-repeal (TY2021+) TN is type
    # "none" and already short-circuits via _none_type_allowed above, so a
    # TN-coded cache reaching this point is pre-repeal (or year-corrupt)
    # and carries the Hall-tax rate as brackets. The Hall tax applied ONLY
    # to interest and dividends — applying its rate to harvested capital
    # losses would fabricate state savings that Tennessee law never
    # offered. Pre-repeal TN is UNSUPPORTED (degrade to not-modeled, the
    # safe under-statement direction) rather than mismodeled.
    if _regime_code == "TN":
        return False, None
    # `state.brackets` has two shapes and this reads whichever it is handed:
    # New York keys it by §601 rate SCHEDULE, and a dict is truthy, so the old
    # `or []` gate passed it straight into _ordinary_marginal_rate, where the
    # schedule keys arrive as strings and `b.get` raises AttributeError. See
    # state_brackets_for_status — this is `filing_status`'s FIRST use in this
    # function, which is why the parameter was here unread.
    brackets = state_brackets_for_status(
        state, _full_status_key(filing_status, "state harvest rate"))
    if not brackets:
        return False, None
    # The SCHEDULE's marginal rate, which for a state carrying a benefit
    # recapture is the LOWER of the two answers: inside the phase-in band, and
    # above the top of it, a harvested loss saves more than the schedule says.
    # Under-stating a harvest BENEFIT is the degrade direction (AGENTS.md §4),
    # unlike under-stating a liability, so it stands with the caveat rather
    # than blocking a plan.
    return True, _ordinary_marginal_rate(brackets, agi_proxy)


def state_no_income_tax(tax_law: dict) -> bool:
    """True only when the fetched state block POSITIVELY declares no income
    tax (state.type == "none" — FL). Absent/unknown type returns False so an
    unfetched cache keeps the "not modeled" warning: absence of data must
    never read as absence of tax (bias-direction rule)."""
    state = tax_law.get("state") or {}
    return state.get("type") == "none"


def _resolve_state_no_income_tax(tax_law: dict, resident_code: "str | None",
                                  year: int):
    """Decide the no-income-tax flag, guarded against a STALE cache for a
    different state than the taxpayer's resident state (round-6 P2 — the
    loss_harvest twin of projection._resolve_state_no_income_tax: a leftover
    FL state.type == "none" cache left beside a CA taxpayer's workspace must
    not print "$0 — correct and complete") AND against a cache saved for the
    wrong YEAR (round-9 P2, projection's twin fix: `tax_law_{year}.json` is
    read directly by this module's CLI with no freshness check of its own).

    The year check below is now also enforced EARLIER and HARDER by
    `build_harvest`'s own top-level cache-year guard (Codex round-11 P2,
    right after `read_tax_year`), which raises before this function — or
    `_rate_kwargs`/`compute_scenario` — ever runs, so `build_harvest`
    callers never actually reach the year-mismatch branch here. It stays as
    defense in depth for any other/future caller of this function directly.

    Returns (no_income_tax, mismatch_note):
    - cache's declared `tax_year` is missing, malformed, or != `year`: flag
      False + a loud mismatch note, checked FIRST and applying to EVERY
      branch below — including resident-state-unknown, since that branch
      trusts `cache_says_none` affirmatively with no other cross-check at
      all, and a wrong-year cache can't be trusted to declare "no state
      tax" for THIS year (e.g. a cache actually built for a repeal year
      reused against a pre-repeal year would otherwise mask a real Hall-tax
      obligation).
    - resident state UNKNOWN (no profile / absent address.state) AND year
      matches: flag False, no mismatch note (Codex round-22 P2 — this
      REPLACED the pre-round-22 "legacy cache-only" behavior that mirrored
      state_no_income_tax(tax_law) on trust). "$0 — correct and complete"
      is an affirmative claim about the TAXPAYER's state, and with no
      resident state there is no one to attribute the cache's no-tax
      declaration to — a stale FL cache beside a profile whose address
      block was lost would otherwise print the confident claim for a
      taxpayer who may well live in CA. projection's
      _resolve_state_no_income_tax already degrades quietly here
      (False, None, None); this brings loss_harvest in line. The quiet
      (no-mismatch) degrade is deliberate: absence of an address is not
      evidence of cache corruption, so the banner falls back to the
      ordinary "not modeled" path rather than a fabricated warning.
    - resident known AND year matches AND cache code known AND they DIFFER:
      flag False + a loud mismatch note, regardless of what the mismatched
      cache claims — a cache for the wrong state can't be trusted either
      way.
    - resident known AND year matches AND cache code MATCHES: flag mirrors
      the cache's declared state.type == "none".
    - resident known AND year matches AND cache code ABSENT (round-7 P2):
      flag is False, no mismatch note. A KNOWN resident is fresh evidence a
      code-less cache can't be checked against, so it can no longer affirm
      "$0 — correct and complete" on trust alone — mirrors
      projection._resolve_state_no_income_tax's asymmetry (that function
      requires a resolvable code before the affirmative claim; this brought
      loss_harvest in line with it). The banner falls back to the ordinary
      "not modeled" path instead of either a false mismatch warning or a
      false affirmation. Unknown-resident + code-less cache is unaffected —
      that's the branch above.
    - cache code KNOWN AND cache_says_none AND `type: "none"` isn't a
      regime that code can legitimately carry for `year` (round-10 P2,
      projection's twin fix): flag False + a loud mismatch note,
      regardless of whether the resident state is known — a code-matching
      CA cache with a corrupted `type: "none"` (no brackets to fall back
      on) would otherwise print "$0 — correct and complete" for a state
      that very much taxes capital gains. Checked via `_none_type_allowed`
      (tax_law_fetcher's single source of truth for the code<->regime
      allowlist) BEFORE the resident-unknown branch, since that branch
      would otherwise trust the corrupted claim just as readily as a
      genuine one.
    - `state.code` is PRESENT but does not normalize to a valid 2-letter
      code (Codex round-14 P2, e.g. "FLA"): flag False + a loud mismatch
      note, checked FIRST of all (before even the year check) — this is a
      property of the cache itself and needs no resident/year to compare
      against. `_normalize_state_code` collapses this to the same `None`
      an ABSENT code produces, which the code-mismatch branch above
      treats as "nothing to compare, safe to let brackets through" — a
      CA-bracket cache whose code was corrupted to "FLA" would otherwise
      skip that check (both sides must be non-None) and reach
      `_state_marginal_rate`, fabricating state harvest savings from CA's
      real brackets under a taxpayer whose actual resident state never
      gets compared against anything.
    """
    state_cfg = tax_law.get("state") or {}

    if _cache_state_code_present_but_invalid(state_cfg):
        mismatch = (f"state law cache has a malformed state.code "
                    f"({state_cfg.get('code')!r} — not a valid 2-letter "
                    f"USPS code); re-run /tax-setup; state savings not "
                    f"modeled")
        return False, mismatch

    cache_code = _cache_state_code(state_cfg)
    cache_says_none = state_no_income_tax(tax_law)

    cache_tax_year = tax_law.get("tax_year")
    if isinstance(cache_tax_year, bool) or not isinstance(cache_tax_year, int) \
            or cache_tax_year != year:
        mismatch = (f"state law cache does not declare tax_year {year} "
                    f"(found {cache_tax_year!r}) — re-run /tax-setup; "
                    f"state savings not modeled")
        return False, mismatch

    if cache_code is not None and cache_says_none \
            and not _none_type_allowed(cache_code, year):
        mismatch = (f"state law cache declares type \"none\" for "
                    f"{cache_code}, but {cache_code} is not a recognized "
                    f"no-income-tax state for tax year {year} (cache is "
                    f"corrupted or was hand-edited) — re-run /tax-setup; "
                    f"state savings not modeled")
        return False, mismatch

    # INVERSE regime contradiction (Codex round-15 P2, projection's twin
    # fix): a code that IS a legitimate no-tax state for `year` but is
    # typed something OTHER than "none" while carrying real leftover
    # brackets (e.g. code: "FL", type: "graduated_income") is just as
    # corrupted as the opposite case above — without this, no_income_tax
    # below would silently resolve to False with NO mismatch note
    # (cache_says_none is False), leaving the caller to show a generic
    # "not modeled" banner instead of flagging the actual data corruption.
    # Gated on non-empty brackets — a merely untyped-but-bracket-less cache
    # isn't the dangerous case this guards. Checked before the
    # resident-unknown branch, matching this function's existing ordering
    # for cache-vs-year-vs-regime checks.
    if cache_code is not None and not cache_says_none \
            and _none_type_allowed(cache_code, year) \
            and (state_cfg.get("brackets") or []):
        mismatch = (f"state law cache declares type "
                    f"{state_cfg.get('type')!r} for {cache_code}, but "
                    f"{cache_code} is a recognized no-income-tax state for "
                    f"tax year {year} (cache is corrupted or was "
                    f"hand-edited) — re-run /tax-setup; state savings not "
                    f"modeled")
        return False, mismatch

    if resident_code is None:
        # Round-22 P2: never make the affirmative no-tax claim without a
        # resident state to attribute it to — degrade like projection does.
        return False, None

    if cache_code is not None and cache_code != resident_code:
        mismatch = (f"state law cache is for {cache_code} but the taxpayer "
                    f"resides in {resident_code} — re-run /tax-setup; "
                    f"state savings not modeled")
        return False, mismatch

    no_income_tax = cache_code is not None and cache_says_none
    return no_income_tax, None


# --------------------------------------------------------------------------
# Baseline Schedule D figures
# --------------------------------------------------------------------------

GainsSource = Literal["by_term", "line_16", "line_7"]


def _baseline_capital_gains(result: dict) -> 'tuple[float, float, GainsSource]':
    """Extract baseline (net_st, net_lt) from result.json, and where they came from.

    Falls back gracefully when Schedule D detail is absent: treats line 16, or
    else line 7, as net LT (matches scenario.py extract_baseline_inputs). The
    source tells the carryover worksheet that the split by term is unknown, and
    that line 7 may hold a loss already capped by Schedule D line 21. A zero
    line 16 or line 7 is no split either: offsetting terms also net to zero.
    """
    sd = result.get("schedule_d")
    if isinstance(sd, dict):
        raw_st = (sd.get("part_i_short_term") or {}).get("line_7_net_short_term")
        raw_lt = (sd.get("part_ii_long_term") or {}).get("line_15_net_long_term")
        if (raw_st is None) != (raw_lt is None):
            # One term read as 0 would move the other's loss into the carryover.
            raise LossHarvestError("Schedule D records only one of line 7 and line 15; "
                                   "record both terms, or neither")
        net_st = _num(raw_st or 0, "net_st")
        net_lt = _num(raw_lt or 0, "net_lt")
        combined = _num(sd.get("line_16_combined") or 0, "line_16_combined")
        # The template's blank Schedule D: line 7 speaks, and a zero there is no activity.
        blank = raw_st is None and sd.get("line_16_combined") is None
        line_7 = _num((result.get("form_1040") or {}).get("line_7_capital_gain") or 0, "line_7")
        if blank and line_7:
            return 0.0, line_7, "line_7"
        blank = blank and not any(_holds_an_amount(sd.get(part)) for part in ("part_i_short_term", "part_ii_long_term"))
        if net_st or net_lt or blank or (raw_st is not None and not combined):
            return net_st, net_lt, "by_term"
        # No detail — fall through to combined
        return 0.0, combined, "line_16"
    return 0.0, _num(((result.get("form_1040") or {})
                      .get("line_7_capital_gain") or 0), "line_7"), "line_7"


# --------------------------------------------------------------------------
# Report types
# --------------------------------------------------------------------------

class CapitalLossByTerm(TypedDict):
    short_term: float | None  # None when the split by term cannot be known
    long_term: float | None
    total: float


class CarryforwardEffects(TypedDict):
    baseline: CapitalLossByTerm
    after: CapitalLossByTerm
    added: CapitalLossByTerm
    lower_bound: bool
    lower_bound_reasons: list[str]  # "taxable_income", "line_7_capped"
    gains_source: GainsSource


class HarvestEffects(TypedDict):
    current_year: dict[str, float]
    carryforward: CarryforwardEffects
    replacement_basis: dict[str, float]


def _taxable_income_may_be_negative(result: dict, harvested_loss_deduction: float,
                                    base_taxable: float, harvested_taxable: float) -> bool:
    """Whether the worksheet's line 1 may be below zero after the harvest.

    The keystone floors taxable income at 0 and omits line-10 adjustments, so
    it alone cannot tell. The return's own line 11 less line 14, moved by the
    keystone's change, can; an absent line reads as unknown, never as zero.
    Harvested taxable income is never above the baseline, so one side decides.
    """
    if harvested_loss_deduction <= 0:
        return False  # Worksheet line 2 is 0: line 1 changes nothing.
    if harvested_taxable == 0:
        return True
    f = result.get("form_1040") or {}
    agi, deductions = f.get("line_11_agi"), f.get("line_14_total_deductions")
    if agi is None or deductions is None:
        return True
    deductions = _num(deductions, "line_14_total_deductions")
    if deductions < _num(f.get("line_12_standard_deduction") or 0, "line_12"):
        return True  # Line 14 includes line 12: the template's 0 was never derived.
    return_taxable = _num(agi, "line_11_agi") - deductions
    return return_taxable + harvested_taxable - base_taxable < 0


def _carryforward_effects(base: 'tuple[float, float]', after: 'tuple[float, float]',
                          loss_cap: float, taxable: 'tuple[float, float]',
                          floor_may_bind: bool, source: GainsSource) -> CarryforwardEffects:
    """Baseline and post-harvest Schedule D carryovers, and the increment.

    Below-zero taxable income makes the worksheet use less than the cap, and the
    unused part comes from short-term loss first, so the totals are lower bounds
    but the increment's split by term is not bounded either way.
    """
    by_term = source == "by_term"
    base_st, base_lt = capital_loss_carryover(*base, loss_cap, taxable[0])
    after_st, after_lt = capital_loss_carryover(*after, loss_cap, taxable[1])

    def carry(st: float, lt: float, split: bool) -> CapitalLossByTerm:
        return {"short_term": st if split else None, "long_term": lt if split else None,
                "total": round(st + lt, 2)}

    reasons = ["taxable_income"] if floor_may_bind else []
    if source == "line_7" and sum(base) <= -loss_cap:
        reasons.append("line_7_capped")  # The real Schedule D loss may be larger.
    return {"baseline": carry(base_st, base_lt, by_term),
            "after": carry(after_st, after_lt, by_term),
            "added": carry(round(after_st - base_st, 2), round(after_lt - base_lt, 2),
                           by_term and not floor_may_bind),
            "lower_bound": bool(reasons), "lower_bound_reasons": reasons,
            "gains_source": source}


@dataclass(frozen=True)
class HarvestReport:
    schema: str
    name: str
    tax_year: int
    created: str
    as_of: str
    # AA127 step 3a: the sale the figures price. `as_of_source` is "holdings"
    # when holdings.json gives `as_of` and "today" when the run's date stood
    # in; `window_closes` is the last day a purchase replaces that sale;
    # `sale_valid_through` the last trade date the figures still hold for;
    # `no_buy_tickers` what not to buy, in any pooled account, through
    # `window_closes`.
    as_of_source: 'Literal["holdings", "today"]'
    # The date the file lists planned purchases through; None when it does
    # not say, which clears no sale after `as_of`.
    planned_purchases_through: 'str | None'
    window_closes: str
    sale_valid_through: str
    no_buy_tickers: 'list[str]'
    filing_status: 'str | None'
    anchor: dict  # {"line_24", "baseline_recompute_total"}

    # Lot inventory (every lot, ranked by est value × loss desc within eligible)
    lots: 'list[HoldingLot]'
    eligible_lot_ids: 'list[str]'
    planned_sale_lot_ids: list[str]            # execution order, including basis-transfer sales

    # Aggregates
    st_loss_harvested: float
    lt_loss_harvested: float
    total_loss_harvested: float
    wash_sale_blocked_loss: float
    # Total unrealized loss locked inside tax-advantaged accounts (IRA, 401(k),
    # HSA, etc.) — not deductible on Schedule D under §165, so excluded from
    # `eligible_lot_ids` regardless of allowed_loss. Reported for transparency so
    # the user sees losses in retirement accounts and can consider portfolio
    # rebalancing (no tax mechanism, but a real position-management signal).
    tax_advantaged_loss: float
    spouse_loss: float
    spouse_excluded: bool
    unplanned_loss: float

    # Schedule D netting outcome (signed; gains positive, losses negative)
    baseline_net_st_gain: float
    baseline_net_lt_gain: float
    new_net_st_gain: float
    new_net_lt_gain: float
    baseline_capital_loss_used_against_ordinary: float
    capital_loss_used_against_ordinary: float  # the $3K/$1.5K-MFS portion (>= 0)
    capital_loss_carryforward: float           # Schedule D worksheet total after harvest

    # Federal anchored savings, the 3.8% tax included
    baseline_fed_tax: float
    harvested_fed_tax: float
    fed_savings: float
    # NIIT (Net Investment Income Tax, §1411), part of both figures above.
    baseline_niit: float           # for transparency in JSON / markdown
    harvested_niit: float
    niit_relief: float             # = baseline_niit - harvested_niit (>= 0 for a harvest)
    niit_modeled: bool             # False when no `federal.niit.threshold` in tax_law

    # State savings
    state_modeled: bool
    state_mtr: 'float | None'
    state_savings: float

    total_savings: float
    effects: HarvestEffects

    # Rates surfaced for transparency in the markdown
    fed_ordinary_mtr: float
    fed_ltcg_mtr: float

    # True when tax_law.state.type == "none" (FL, TX, …) — distinguishes
    # "this state has no income tax, $0 is correct" from "state data was
    # never fetched" for the not-modeled banner in render_markdown. Guarded
    # against a stale cache for the WRONG state (round-6 P2) — see
    # _resolve_state_no_income_tax.
    state_no_income_tax: bool = False
    # For each fully blocked lot with a loss of its own, `_free_sale_days`.
    free_from: 'dict[str, dict]' = field(default_factory=dict)
    # For each fully blocked lot, `_ira_takes`.
    ira_takes: 'dict[str, str]' = field(default_factory=dict)
    # Set when tax_law.state.code (normalized) and the taxpayer's resident
    # state (taxpayer_profile.json address.state) are BOTH known and
    # DIFFERENT — a stale cache for the wrong state (round-6 P2, the
    # loss_harvest twin of projection.ProjectionReport.state_cache_mismatch).
    # None when there's nothing to warn about (codes match, or one/both
    # sides are unknown).
    state_cache_mismatch: "str | None" = None
    state_excise_unpriced: bool = False
    state_excise_note: "str | None" = None
    # Codex round-23 P2 (the harvest twin of projection.ProjectionReport.
    # nonresident_income_warning, round-8 finding F there): set whenever
    # profile flags.has_nonresident_source_income is True, REGARDLESS of
    # which state path resolved — a resident-state no-tax claim (or a
    # modeled resident-state rate) says nothing about a SEPARATE source
    # state's unmodeled tax on the harvested gains/losses, which can change
    # both the value and the ranking of harvested lots. Advisory read:
    # absent/None flags read False (this module never blocks a harvest
    # over an unanswered screening question).
    nonresident_income_warning: "str | None" = None
    # Set when the state's own cache declares a BENEFIT RECAPTURE — the
    # supplemental tax that claws back the graduated schedule above an income
    # threshold (New York Tax Law §601(d-x) is the one modeled here). Inside
    # the phase-in band and above the top of it, a dollar of harvested loss
    # saves MORE than the schedule's marginal rate, so `state_mtr` is a FLOOR
    # for those taxpayers, not the answer. Said out loud rather than silently
    # improved: under-stating a harvest BENEFIT is the degrade direction, and
    # deriving the true marginal rate needs the recapture worksheet, not a
    # bracket lookup.
    state_rate_floor_note: "str | None" = None
    # The shared state calculator priced the savings, and what it does not see.
    state_refusal: str = ""  # why the recorded state figures cannot be priced
    state_repriced: bool = False
    state_limitations: "tuple[str, ...]" = ()
    salt_cap_may_move: bool = True  # gates salt_phasedown_caveat
    medical_floor_may_move: bool = True  # gates medical_floor_caveat
    ctc_refunds: "tuple[float, ...]" = ()  # gates child_refund_caveat: before and after
    # AA23: Schedule A re-priced at the harvested AGI, and what that still held.
    schedule_a_repriced: bool = False
    # Same-day purchase order changes which replacement takes the loss; the
    # deferred and permanent totals are what every order agrees on.
    replacement_basis_by_order: bool = False
    # Some figure or the share-by-share basis plan differs by the unknown
    # order of same-day purchases; the table shows one order's assignment.
    purchase_order_matters: bool = False
    schedule_a_held: "list[str]" = field(default_factory=list)
    # AA127: allowed loss held out of the plan and the savings while the
    # transaction history is unconfirmed, and the coverage statement the plan
    # relied on, kept in the saved scenario as its record (None when absent).
    unverified_loss: float = 0.0
    transaction_coverage: "dict | None" = None
    projected: "dict | None" = None  # a saved projection, not a return, is the start


_HELD_BACK = "Held back: wash-sale history not confirmed"

_STATE_RATE_FLOOR_NOTE = (
    "This state's tax includes a benefit recapture above an income "
    "threshold, so the state rate above is the SCHEDULE's — a floor. A "
    "taxpayer inside or above the recapture band saves more per harvested "
    "dollar than these figures show."
)

_NONRESIDENT_INCOME_WARNING = (
    "Another state's nonresident liability is not modeled — the source "
    "state's tax on harvested gains/losses is missing from these savings "
    "figures and can change both the value and the ranking of harvested "
    "lots."
)


def _nonresident_income_flag(profile: dict) -> bool:
    """Advisory read of flags.has_nonresident_source_income (Codex round-23
    P2, mirrors projection._nonresident_income_flag): absent, None, or a
    non-dict flags block all read as False. Deliberately NOT the
    capabilities gate's fail-closed rule — /tax-harvest is read-only/
    advisory and must never block over an unanswered screening question;
    only an explicit `true` turns the warning on."""
    flags = profile.get("flags")
    if not isinstance(flags, dict):
        return False
    return flags.get("has_nonresident_source_income") is True


# --------------------------------------------------------------------------
# Core build
# --------------------------------------------------------------------------

def _wa_harvest_pricer(result, profile, tax_law, holdings, year, lots, as_of):
    """Return a reviewed excise-difference callable, or an explicit degrade note."""
    from agents.lib.tax_computations import compute_wa_capital_gains
    review = holdings.get("wa_harvest")
    args = profile.get("washington_inputs")
    stored = result.get("washington_ltcg_excise")
    if not isinstance(review, dict) or review.get("deductions_unchanged") is not True:
        return None, "Confirm unchanged WA deductions in holdings.wa_harvest."
    if not isinstance(args, dict) or not isinstance(stored, dict):
        return None, "Run /tax-compute with the reviewed washington_inputs worksheet first."
    taxable = review.get("taxable_lots")
    lt_lots = [lot for lot in lots if lot.long_term_loss > 0]
    if (not isinstance(taxable, dict) or set(taxable) != {l.id for l in lt_lots}
            or any(type(v) is not bool for v in taxable.values())):
        return None, "Classify every eligible LT lot with a boolean in wa_harvest.taxable_lots."
    # build_harvest refuses an as_of outside the tax year before this runs.
    # The legacy federal planner uses 365 days; WA savings must not call a
    # leap-year anniversary sale long-term. Exact anniversaries are still ST.
    for lot in lt_lots:
        if lot.basis_received and taxable[lot.id]:
            return None, "Confirm WA treatment of holding periods carried between planned sales."
        try:
            anniversary = lot.acquired.replace(year=lot.acquired.year + 1)
        except ValueError:  # Feb 29 acquisition, next year is not leap.
            anniversary = lot.acquired.replace(year=lot.acquired.year + 1, day=28)
        if taxable[lot.id] and as_of <= anniversary:
            return None, "Confirm actual long-term holding periods; an anniversary sale is short-term."
    if args.get("other_jurisdiction_credits") or args.get("b_o_tax_paid_on_same_gains"):
        return None, "WA credit allocations must be repriced for the proposed sales; not modeled."
    sd = result.get("schedule_d")
    sd = sd.get("part_ii_long_term") if isinstance(sd, dict) else None
    if not isinstance(sd, dict):
        return None, "WA pricing requires explicit Schedule D line 15; rerun /tax-compute."
    try:
        net_lt = _required_num(sd, "line_15_net_long_term", "Schedule D", allow_negative=True)
        baseline = compute_wa_capital_gains(year, profile.get("filing_status"), net_lt,
                                           tax_law.get("state"), **args)
        for key in ("computed_tax_year", "federal_net_long_term", "adjusted_wa_gain",
                    "standard_deduction", "business_deduction", "charitable_deduction",
                    "taxable_wa_gain", "credits", "total_tax"):
            if type(stored.get(key)) not in (int, float) or stored[key] != baseline[key]:
                return None, "WA baseline differs from the current worksheet/cache; rerun /tax-compute."
        def price(selected):
            loss = sum(lot.long_term_loss for lot in selected if taxable.get(lot.id) is True)
            after = compute_wa_capital_gains(year, profile.get("filing_status"), net_lt - loss,
                                            tax_law["state"], **args)
            return round(max(0.0, baseline["total_tax"] - after["total_tax"]), 2)
        # Verify the combined scenario too: a business deduction can exceed the
        # reduced base, which requires its own eligibility worksheet.
        price(lt_lots)
    except (ValueError, TypeError, LossHarvestError):
        return None, "WA worksheet or annual law is incomplete/unsupported; rerun /tax-compute."
    return price, "WA excise repriced from allowed, classified LT losses; ST losses save no WA tax. Deductions held unchanged; no credits."


def _no_buy_tickers(sold: 'list[HoldingLot]',
                    classifications: dict[tuple[str, str], str]) -> 'list[str]':
    """Each sold lot's ticker and every ticker reviewed `identical` to one, sorted."""
    sold_tickers = {lot.ticker for lot in sold}
    tickers = set(sold_tickers)
    for pair, decision in classifications.items():
        if decision == "identical" and sold_tickers & set(pair):
            tickers |= set(pair)
    return sorted(tickers)


def _planned_purchases_through(holdings: dict, as_of: datetime.date) -> 'datetime.date | None':
    """The date `holdings.json` lists planned purchases through, or None when it does not say.

    Like `transaction_coverage`, an absent statement clears no sale after
    `as_of`. A malformed date,
    or one before the sale, is refused.
    """
    raw = holdings.get("planned_purchases_through")
    if raw is None:
        return None
    through = _parse_txn_date(raw, "planned_purchases_through")
    if through < as_of:
        source = "" if holdings.get("as_of") else " (today; holdings.json gives none)"
        raise LossHarvestError(f"planned_purchases_through {through.isoformat()} is before "
                               f"as_of {as_of.isoformat()}{source}")
    return through


def _first_later_purchase(sold: 'list[HoldingLot]', txns: 'list[dict]',
                          window_closes: datetime.date,
                          classifications: dict[tuple[str, str], str]) -> 'datetime.date | None':
    """The first purchase listed after the window that may replace a sold lot.

    It may unless it is reviewed `not_identical` to that lot; an unreviewed
    one may.
    """
    sold_tickers = {lot.ticker for lot in sold}
    later = []
    for index, txn in enumerate(txns):
        where = f"recent_transactions[{index}]"
        if _txn_kind(txn, where) != "buy":
            continue
        bought = txn.get("ticker")
        bought = bought.strip().upper() if isinstance(bought, str) else ""
        tdate = _parse_txn_date(txn.get("date"), label=where)
        if tdate > window_closes and any(
                _decision(ticker, bought, classifications) != "not_identical" for ticker in sold_tickers):
            later.append(tdate)
    return min(later, default=None)


def _good_friday(year: int) -> datetime.date:
    """Two days before Easter (the Gregorian rule of Meeus, "Astronomical Algorithms", chapter 8). No federal holiday, but the exchange is closed."""
    a, (b, c) = year % 19, divmod(year, 100)
    d, e = divmod(b, 4)
    h = (19 * a + b - d - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    month, day = divmod(h + m - 7 * ((a + 11 * h + 22 * m) // 451) + 114, 31)
    return datetime.date(year, month, day + 1) - datetime.timedelta(days=2)


def _market_open(day: datetime.date) -> bool:
    """False on weekends and on the yearly holidays of the stock exchange. A closing that nobody planned is not known here, and the page says so."""
    open_anyway = day.month in (4, 10) or (day.month == 11 and day.day <= 12) or (day.month, day.day) == (12, 31)  # Emancipation, Columbus, Veterans Day
    return day.weekday() < 5 and day != _good_friday(day.year) and (open_anyway or day not in dc_legal_holidays(day.year))


def _ira_takes(lot: HoldingLot, lots: 'list[HoldingLot]', buys: 'list[ReplacementPurchase]',
               classifications: 'dict[tuple[str, str], str]') -> str:
    """If an IRA can take a blocked lot's loss for good: "all", "none", or "open" when the file does not settle it.

    Which purchase takes the loss depends on the order of one day's purchases and on the other sales, and the file has neither the time of day
    nor what the person will sell. So this asks only who bought, and not which purchase the plan happened to match.
    """
    not_ira = {_account_key(held.account) for held in lots if not held.tax_advantaged}
    kinds = {"own IRA" if buy.account_type in ("ira", "roth_ira") and buy.owner_is_taxpayer is True else
             "taxable" if buy.account_type == "taxable" or buy.account_type is None and buy.account_key in not_ira else "unsettled"
             for buy in buys if _decision(lot.ticker, buy.ticker, classifications) == "identical"}
    return "all" if kinds == {"own IRA"} else "none" if kinds == {"taxable"} else "open"


def _free_sale_days(lot: HoldingLot, lots: 'list[HoldingLot]', txns: 'list[dict]', today: datetime.date,
                    holdings: dict, *, spouse_excluded: bool) -> 'dict | None':
    """The first day with an open market from today on when the matcher blocks nothing of a sale of this lot alone, and the last one in a row.

    `last` is None when no listed purchase ends those days. `confirmed` is the last sale date for which the file says that it lists
    every purchase of the 30 days after it, or None. None in place of all: the history confirms no such day, a later row cannot be
    read, or none comes within a year. The order of one day's purchases decides which of them replaces a sale, never if
    one of them does, so one order is enough here.
    """
    coverage, classifications = parse_transaction_coverage(holdings), _wash_sale_classifications(holdings)
    window = datetime.timedelta(days=WASH_SALE_WINDOW_DAYS)
    year_on = today + datetime.timedelta(days=365)
    first = last = None
    try:
        buys = [(str(txn.get("ticker") or "").strip().upper(), _parse_txn_date(txn.get("date"), label="recent_transactions"))
                for index, txn in enumerate(txns) if _txn_kind(txn, f"recent_transactions[{index}]") == "buy"]
        end = min(year_on, max([today, *(day for _, day in buys if day <= year_on)]) + window + datetime.timedelta(days=5))
        for sale in (today + datetime.timedelta(days=number) for number in range((end - today).days + 1)):
            if not _market_open(sale) or sale <= lot.acquired:
                continue
            gap = _coverage_gap(coverage, lots, txns, holdings.get("recent_transactions") is not None, sale, today)
            replacements = _replacement_shares(lots, _replacement_purchases(lots, txns, sale), spouse_excluded=spouse_excluded)
            sold = _match_sales([lot], replacements, sale, classifications)[lot.id].lot
            if not gap and not sold.classification_gaps and not sold.wash_sale_adjustments:
                first, last = first or sale, sale
            elif first:
                break
        else:
            last = None
    except LossHarvestError:
        return None
    if first is None:
        return None
    through = _parse_txn_date(holdings["planned_purchases_through"], "planned_purchases_through") if holdings.get("planned_purchases_through") else None
    unreviewed = {ticker for ticker, day in buys if today - window <= day <= year_on and _decision(lot.ticker, ticker, classifications) is None}
    return {"first": first.isoformat(), "last": last and last.isoformat(), "unreviewed": sorted(unreviewed),
            "confirmed": (through - window).isoformat() if through and through >= first + window else None}


def _latest_covered_sale(coverage: 'dict | None', gap: 'str | None', as_of: datetime.date,
                         today: datetime.date) -> 'datetime.date | None':
    """The latest sale date `_coverage_gap` accepts for this file; None for no limit.

    A later sale moves the window's start later, inside what the history
    already covers, and keeps the same accounts and lots. It needs `through`
    to reach the earlier of 30 days after the sale and today, so history
    through today accepts any later sale and history that ends sooner accepts
    one up to 30 days before it ends. History that does not confirm the
    `as_of` sale confirms no later one.
    """
    if gap is not None or coverage is None:
        return as_of
    if coverage["through"] >= today:
        return None
    return coverage["through"] - datetime.timedelta(days=WASH_SALE_WINDOW_DAYS)


def _sale_valid_through(as_of: datetime.date, year: int, sold: 'list[HoldingLot]', *,
                        planned_through: 'datetime.date | None',
                        later_purchase: 'datetime.date | None',
                        covered_through: 'datetime.date | None',
                        order_matters: bool = False) -> datetime.date:
    """The last trade date for which the plan's figures still hold (AA127 step 3a).

    The earliest of: December 31 of the tax year, since a later sale is the
    next year's loss; 30 days before `planned_through`, as a later sale's 30
    days must have their planned purchases listed (`as_of` when the file does
    not say); 31 days before `later_purchase`, which a later sale brings
    inside the 30 days; the last sale date the transaction history confirms;
    the last day any matched purchase stays in the window; and each short-term
    lot's last short-term day. Basis transfers restrict the figures to the
    modeled sale date because the holding periods can change by share.
    """
    window = datetime.timedelta(days=WASH_SALE_WINDOW_DAYS)
    limits = [datetime.date(year, 12, 31),
              max(as_of, planned_through - window) if planned_through else as_of]
    if later_purchase is not None:
        limits.append(later_purchase - window - datetime.timedelta(days=1))
    if covered_through is not None:
        limits.append(covered_through)
    limits += [lot.acquired + datetime.timedelta(days=LT_THRESHOLD_DAYS)
               for lot in sold if lot.holding_period == "short"]
    if order_matters or any(lot.basis_received for lot in sold):
        # The holding periods of transferred slices can change separately, in
        # the plan or in another order of same-day purchases.
        limits.append(as_of)
    limits.extend(datetime.date.fromisoformat(adjustment["replacement_acquired"]) + window
                  for lot in sold for adjustment in lot.wash_sale_adjustments)
    return min(limits)


def build_harvest(result: dict, profile: dict, tax_law: dict, holdings: dict,
                  year: int, *, name: str, today: datetime.date) -> HarvestReport:
    """Compute the harvest plan + anchored tax savings for `holdings` at `as_of`.

    Steps:
      1. Validate result.json is for `year` (reuses scenario.read_tax_year).
      2. Validate the scenario name early (matches /tax-scenario/-roth-convert
         user-experience: name errors should not require a full compute first).
      3. Parse holdings → per-lot loss + holding period + wash-sale flag.
      4. Aggregate ST/LT losses across ELIGIBLE (non-wash-blocked) at-loss lots.
      5. Net against baseline Schedule D gains → new_net_st, new_net_lt.
      6. Express the harvest as a delta to the compute_scenario keystone:
         capital_gains delta (LT preferential change) and other_income delta
         (ST ordinary change), recovered from re-applying _net_capital_gains.
      7. Anchor harvested federal tax to the real line 24.
      8. Work the state tax again at the lower income, or put the federal taxable-income change through the state's brackets
         (degraded to $0 when state.brackets is empty).
    """
    read_tax_year(result, year, projection_allowed=True)
    _validate_name(name)

    # Cache-year hard-stop guard (Codex round-11 P2, loss_harvest's twin of
    # projection._validate_tax_law_year): a wrong-year tax_law_{year}.json
    # (missing/malformed/mismatched top-level tax_year) must be rejected
    # BEFORE _rate_kwargs/compute_scenario ever consume its federal ordinary
    # brackets, capital-gains thresholds, NIIT inputs, or deductions — the
    # round-9 year check inside _resolve_state_no_income_tax (below) only
    # disables the STATE portion, but by the time it runs `fed_savings` has
    # already been computed off the stale FEDERAL cache, so the report and
    # any saved scenario would recommend trades using a wrong dollar amount
    # while displaying only a state-cache warning.
    cache_tax_year = tax_law.get("tax_year")
    if isinstance(cache_tax_year, bool) or not isinstance(cache_tax_year, int) \
            or cache_tax_year != year:
        raise LossHarvestError(
            f"tax_law_{year}.json does not declare tax_year {year} "
            f"(found {cache_tax_year!r}) — this cache cannot be trusted for "
            f"federal harvest math (wrong brackets/capital-gains thresholds/"
            f"NIIT inputs/deductions). Re-run /tax-setup to fetch a {year} "
            f"cache."
        )

    filing_status = ((result.get("meta", {}) or {}).get("filing_status")
                     or profile.get("filing_status"))
    rate_kwargs = _rate_kwargs(profile, tax_law, filing_status, result)
    base_inputs = extract_baseline_inputs(result)

    # CG-threshold guard, at the ENTRY point rather than inside the keystone:
    # `compute_scenario` now refuses a missing breakpoint itself (X2), but its
    # message names the engine, and a harvest is the one caller where the
    # over-statement direction is fed_savings INFLATED (the opposite of
    # NIIT/IRMAA/state missing-data, which UNDERSTATES and degrades with a
    # banner). A harvest can only DECREASE capital_gains, so an eager check
    # on the baseline is sufficient. The condition is the keystone's own
    # guard over the keystone's own quantity — a net LOSS is not preferential
    # and box 1b is capped at box 1a, the same expression `roth_ladder`
    # spells — so what counts as preferential income cannot drift from it.
    preferential = (max(0.0, _num(base_inputs.get("capital_gains", 0), "capital_gains"))
                    + min(max(0.0, _num(base_inputs.get("qualified_dividends", 0),
                                        "qualified_dividends")),
                          max(0.0, _num(base_inputs.get("ordinary_dividends", 0),
                                        "ordinary_dividends"))))
    try:
        qdcg_worksheet_applies(preferential, rate_kwargs.get("cg_zero_limit"),
                               rate_kwargs.get("cg_fifteen_limit"))
    except ValueError:
        raise LossHarvestError(
            f"tax_law_{year}.json has incomplete federal.capital_gains_rates "
            f"(missing zero_pct_limit or fifteen_pct_limit for filing status "
            f"'{filing_status}'). Preferential income (LT capital gains or "
            "qualified dividends) would be silently priced at ordinary rates, "
            "INFLATING fed_savings. Run /tax-setup to fetch the thresholds, then "
            "re-run /tax-harvest."
        ) from None

    line24 = round(_num(((result.get("form_1040", {}) or {})
                         .get("line_24_total_tax")), "line_24"), 2)

    # Per-lot inventory; wash-sale state from the prorate matcher, then the hold
    # for history the file does not confirm (AA127).
    # Canonical, as the rates read it: "mfs" priced the $1,500 cap yet
    # counted the spouse's losses and asked for no owner. Every return but a
    # joint one excludes a lot the file marks as the spouse's (a married
    # filer living apart may file HoH); a separate return names each owner.
    status = _canonical_status(filing_status, "harvest lot ownership")
    spouse_excluded = status != "MFJ"
    try:
        community = status == "MFS" and in_community_property_state(profile)
    except CapabilityError as exc:
        raise LossHarvestError(str(exc)) from None
    if community:
        # A lot has one owner here; community property splits its loss
        # between the separate returns, so a community lot counted whole.
        raise LossHarvestError(
            "a separate return in a community-property state splits community gains and losses "
            "between the spouses (Form 8958), which this scanner does not model; plan the "
            "harvest on the Form 8958 allocation by hand")
    lots, txns, as_of = parse_holdings(holdings, today=today, owner_required=status == "MFS",
                                       spouse_excluded=spouse_excluded)
    as_of_source = "holdings" if holdings.get("as_of") else "today"
    if as_of.year != year:
        # The loss belongs to the year of the trade date (Pub. 550): a January
        # sale was priced on the prior year's return.
        named = "" if as_of_source == "holdings" else " (today; holdings.json gives none)"
        raise LossHarvestError(
            f"as_of {as_of.isoformat()}{named} is outside tax year {year}: a sale's loss "
            "belongs to the return for the year of its trade date. Set as_of to the planned "
            f"{year} trade date, or plan the sale on the {as_of.year} return")
    planned_through = _planned_purchases_through(holdings, as_of)
    coverage = parse_transaction_coverage(holdings)
    classifications = _wash_sale_classifications(holdings)
    listed = holdings.get("recent_transactions") is not None
    history_gap = _coverage_gap(coverage, lots, txns, listed, as_of, today)
    priced = _apply_wash_sale_prorate(
        lots, txns, as_of, classifications, holdings, history_gap,
        spouse_excluded=spouse_excluded)
    free_from = {lot.id: days for lot in priced.lots if lot.wash_sale_status == "fully_blocked" and lot.unrealized_loss > 0
                 and (days := _free_sale_days(lot, lots, txns, today, holdings, spouse_excluded=spouse_excluded))}
    window_buys = _replacement_purchases(lots, txns, as_of)
    ira_takes = {lot.id: _ira_takes(lot, lots, window_buys, classifications)
                 for lot in priced.lots if lot.wash_sale_status == "fully_blocked"}
    lots, planned_sales = priced.lots, priced.sales
    if priced.order_matters:
        # Which purchase's shares took which loss is one order's assignment,
        # so no share's basis before and after is stated.
        lots = [replace(lot, wash_sale_adjustments=[
            {**adjustment, "matched_basis_before": None, "matched_basis_after": None}
            for adjustment in lot.wash_sale_adjustments]) for lot in lots]
    long_term_by_order, basis_floor = priced.long_term_not_lowest, priced.basis_floor
    planned_ids = set(planned_sales)

    # Rates needed for est_value_per_dollar (ranking) — based on baseline state
    base_out = compute_scenario(base_inputs, {}, **rate_kwargs)
    # Before the check below, so a missing Schedule D net is named as that.
    base_st, base_lt, gains_source = _baseline_capital_gains(result)
    require_the_return(result, base_out)
    # Line 24 is before the refund of the child credit, and each total here is after it.
    baseline_recompute = round(base_out["total_federal_tax"] + base_out["ctc_refund"], 2)
    start_tax = round(line24 - base_out["ctc_refund"], 2)
    anchor = {"line_24": line24, "baseline_recompute_total": baseline_recompute}

    base_brackets = rate_kwargs["brackets"]
    ord_mtr = _ordinary_marginal_rate(base_brackets, base_out["taxable_income"])
    ltcg_mtr = _ltcg_marginal_rate(base_out["taxable_income"],
                                   rate_kwargs.get("cg_zero_limit"),
                                   rate_kwargs.get("cg_fifteen_limit"))

    # Cross-check the cache's declared state against the taxpayer's resident
    # state BEFORE deriving any state-rate figure (round-7 P1 — round-6 only
    # recorded the mismatch as a warning, but `_state_marginal_rate` and
    # `state_savings` had already consumed the STALE brackets sitting right
    # next to it: an FL resident with a leftover CA cache showed real CA
    # dollars in `total_savings`). On a known mismatch, state is forced
    # unmodeled entirely — no rate, no ranking weight, no savings — rather
    # than trusting a cache that admits it's for the wrong state.
    address = profile.get("address") if isinstance(profile, dict) else None
    resident_state = address.get("state") if isinstance(address, dict) else None
    resident_code = _normalize_state_code(resident_state)
    no_income_tax, cache_mismatch = _resolve_state_no_income_tax(
        tax_law, resident_code, year)

    state_brackets: list = []
    if cache_mismatch is not None:
        state_modeled, state_mtr = False, None
    else:
        try:
            state_law = tax_law.get("state") or {}
            # A cache that names no state is priced as the resident's.
            named = dict(state_law, code=_cache_state_code(state_law) or resident_code)
            state_modeled, state_mtr = _state_marginal_rate(dict(tax_law, state=named), filing_status, base_out["taxable_income"])
            if state_modeled:
                state_brackets = state_brackets_for_status(named, _full_status_key(filing_status, "state harvest rate"))
        except ValueError as exc:
            # An older or half-fetched California cache. Leaving the state out
            # only under-states the benefit, so the federal figures stand.
            if "Refresh California" not in str(exc):
                raise
            state_modeled, state_mtr = False, None
            cache_mismatch = f"{exc}; state savings not modeled"
    state_rate_floor_note = (
        _STATE_RATE_FLOOR_NOTE
        if state_modeled and (tax_law.get("state") or {}).get(
            "tax_table_benefit_recapture")
        else None)
    wa_price, excise_note = None, None
    if resident_code == "WA" and cache_mismatch is None:
        wa_price, excise_note = _wa_harvest_pricer(
            result, profile, tax_law, holdings, year, lots, as_of)
        if wa_price is not None and long_term_by_order:
            wa_price, excise_note = None, (
                "Confirm WA treatment: another order the file leaves open (same-day purchases "
                "or sales) puts less long-term loss on a planned lot.")
        state_modeled = wa_price is not None
        state_mtr = None
    state_rate_for_ranking = state_mtr or 0.0

    # Fill est_value_per_dollar — ST losses rank above LT losses because they can
    # offset ordinary income at ord_mtr; LT losses offset LT gains at ltcg_mtr
    # (only excess flows to ordinary). Lots with no ALLOWED loss (fully blocked
    # or gains) get 0 so they sink in the ranking.
    enriched: 'list[HoldingLot]' = []
    for lot in lots:
        if lot.allowed_loss <= 0:
            value_per_dollar = 0.0
        else:
            fed_rate = ((lot.short_term_loss * ord_mtr + lot.long_term_loss * ltcg_mtr)
                        / lot.allowed_loss)
            wa_rate = (wa_price([lot]) / lot.allowed_loss
                       if wa_price is not None and not lot.tax_advantaged else 0.0)
            value_per_dollar = round(fed_rate + state_rate_for_ranking + wa_rate, 4)
        enriched.append(replace(lot, est_value_per_dollar=value_per_dollar))

    # A sale can be required even when all of its loss flows into a later lot.
    # Retain the eligible-lot ranking for callers that use it separately.
    sold = [lot for lot in enriched if lot.id in planned_ids]
    eligible = [lot for lot in sold if lot.allowed_loss > 0]
    eligible.sort(key=lambda lot: (-lot.est_value_per_dollar * lot.allowed_loss, lot.id))
    eligible_ids = {lot.id for lot in eligible}
    others = sorted((lot for lot in enriched if lot.id not in eligible_ids), key=_sale_key)
    sorted_lots = eligible + others

    st_loss = round(sum(lot.short_term_loss for lot in sold), 2)
    lt_loss = round(sum(lot.long_term_loss for lot in sold), 2)
    total_loss = round(st_loss + lt_loss, 2)
    # Inventory reconciliation counts each loss once. The basis-transfer amount
    # is either allowed or disallowed when the target is sold later in the plan.
    transferred_loss = sum(a["disallowed_loss"] for lot in sold for a in lot.wash_sale_adjustments
                           if a["applied_to_later_sale"])
    blocked_loss = round(sum(lot.disallowed_loss for lot in enriched) - transferred_loss, 2)
    # Total unrealized loss locked in tax-advantaged accounts (not deductible).
    # Reconciliation invariant the renderer relies on:
    #   total_loss + blocked_loss + tax_advantaged_loss + spouse_loss + unverified_loss + unplanned_loss
    #     == Σ unrealized_loss over all lots
    spouse_lots = {lot.id for lot in enriched if spouse_excluded and lot.owner == "spouse"}
    tax_advantaged_loss = round(sum(l.unrealized_loss for l in enriched
                                    if l.tax_advantaged and l.id not in spouse_lots), 2)
    spouse_loss = round(sum(l.unrealized_loss for l in enriched if l.id in spouse_lots), 2)
    unverified_loss = round(sum(l.allowed_loss for l in enriched if l.held_back), 2)
    unplanned_loss = round(sum(lot.allowed_loss for lot in enriched
                               if lot.id not in planned_ids and not lot.tax_advantaged
                               and not lot.held_back), 2)

    # Baseline Schedule D
    base_cap_input, base_ord_short = _net_capital_gains(base_st, base_lt)

    # Post-harvest Schedule D
    new_st = round(base_st - st_loss, 2)
    new_lt = round(base_lt - lt_loss, 2)
    new_cap_input, new_ord_short = _net_capital_gains(new_st, new_lt)

    # Loss-cap accounting (signals to the user, separate from the keystone math
    # which applies the cap internally via capital_loss_limit):
    loss_cap = _capital_loss_limit(filing_status, "harvest")
    baseline_loss_deduction = min(loss_cap, max(0.0, -(base_st + base_lt)))
    harvested_loss_deduction = min(loss_cap, max(0.0, -(new_st + new_lt)))

    # Federal anchored recompute via the keystone, expressed as a verbatim delta.
    delta = {
        "capital_gains": round(new_cap_input - base_cap_input, 2),
        "other_income": round(new_ord_short - base_ord_short, 2),
    }

    return_agi = signed_agi(base_out)
    baseline_niit = base_out["niit"]
    niit_modeled = rate_kwargs["niit_threshold"] is not None

    if delta["capital_gains"] == 0 and delta["other_income"] == 0:
        # Anchor-invariant: no harvest → harvested = the start exactly. baseline
        # and harvested NIIT are the same (no marginal effect to add).
        harvested_anchored = start_tax
        harvested_niit = baseline_niit
        harvested_agi = return_agi
        harv_held = base_out
        harv_out = base_out
        repriced, held_notes = False, []
    else:
        harvest_inputs = {**base_inputs, "held": {**base_inputs["held"], "short_term_gain": new_ord_short}}
        harv_held = compute_scenario(harvest_inputs, delta, **rate_kwargs)
        # AA23: the federal side on a Schedule A priced at the harvested AGI,
        # where the return recorded what a re-run needs. The state estimate
        # below keeps the held figure: it prices a federal taxable-income
        # change at a STATE rate, and the federal deduction is not the state's.
        (harv_out,), repriced, held_notes = reprice_outcomes(
            result, rate_kwargs, return_agi, [(harvest_inputs, delta)],
            [harv_held])
        harvested_agi = signed_agi(harv_out)
        harvested_niit = harv_out["niit"]
        harvested_anchored = round(line24 + harv_out["total_federal_tax"] - baseline_recompute, 2)

    fed_savings = round(start_tax - harvested_anchored, 2)
    niit_relief = round(baseline_niit - harvested_niit, 2)

    # State savings: the state calculator of the other planners where it can
    # price this start. Elsewhere simplified: most states tax capital gains as
    # ordinary income, so the federal taxable-income change goes through the
    # state's own brackets. The whole change is a capital gain or loss there.
    moved = {**base_inputs, "capital_gains": round(base_inputs["capital_gains"] + delta["capital_gains"] + delta["other_income"], 2)}
    state_effect = ({"modeled": False} if cache_mismatch is not None or wa_price is not None else
                    price_state_points(result, tax_law, year, filing_status, base_inputs, base_out,
                                       [(base_inputs, base_out), (moved, harv_out)], profile=profile))
    state_limitations: "tuple[str, ...]" = ()
    state_refusal = ""
    if wa_price is not None:
        state_savings = wa_price(sold)
    elif state_effect["modeled"]:
        before, after = (point["anchored_total_tax"] for point in state_effect["points"])
        state_modeled, state_rate_floor_note = True, None
        state_limitations = tuple(state_effect["limitations"])
        state_savings = round(before - after, 2)
    elif state_modeled and not state_effect.get("no_inputs"):
        # The recorded state figures cannot be priced (a minimum tax, a part-year return), so an estimate could read high.
        state_savings, state_refusal = 0.0, "; ".join(state_effect["limitations"])
    elif state_modeled:
        state_limitations = tuple(state_effect["limitations"])
        # Bracket by bracket: one rate for the whole loss reads high where it reaches into a lower bracket.
        try:
            state_savings = round(sum(
                sign * compute_bracket_tax(max(0.0, out["taxable_income"]), state_brackets)[0]
                for sign, out in ((1, base_out), (-1, harv_held))), 2)
        except (ValueError, TypeError, KeyError) as exc:
            state_savings, state_refusal = 0.0, f"the state's brackets cannot be used ({redact(exc)}). Fetch them again with /tax-setup"
    else:
        state_savings = 0.0
    if state_refusal:
        # No rate, no ranking weight and no savings. The order stays: every lot with a loss had the same state rate.
        state_modeled, state_mtr, state_rate_floor_note, state_limitations = False, None, None, ()
        sorted_lots = [replace(lot, est_value_per_dollar=round(lot.est_value_per_dollar - state_rate_for_ranking, 4))
                       if lot.allowed_loss > 0 else lot for lot in sorted_lots]

    refuse_where_the_charity_cap_moves(result, return_agi, [harvested_agi], repriced=repriced)
    taxable = (base_out["taxable_income"], harv_out["taxable_income"])
    carryforward = _carryforward_effects(
        (base_st, base_lt), (new_st, new_lt), loss_cap, taxable,
        _taxable_income_may_be_negative(result, harvested_loss_deduction, *taxable),
        gains_source)
    replacement_basis = _replacement_basis(sold)
    if basis_floor is not None:
        # The order of same-day purchases decides which replacement takes the
        # loss: report what every order agrees on, the rest as unresolved.
        total_basis = sum(replacement_basis.values())
        replacement_basis = {**basis_floor,
                             "unresolved": total_basis - sum(basis_floor.values())}
    total_savings = round(fed_savings + state_savings, 2)
    effects: HarvestEffects = {
        "current_year": {"federal": fed_savings, "state": state_savings, "total": total_savings},
        "carryforward": carryforward,
        "replacement_basis": {key: round(amount, 2) for key, amount in replacement_basis.items()},
    }
    window_closes = as_of + datetime.timedelta(days=WASH_SALE_WINDOW_DAYS)
    return HarvestReport(
        schema=SCHEMA, name=name, tax_year=year, created=today.isoformat(), projected=projected_start(result),
        as_of=as_of.isoformat(), as_of_source=as_of_source,
        planned_purchases_through=None if planned_through is None else planned_through.isoformat(),
        window_closes=window_closes.isoformat(),
        sale_valid_through=_sale_valid_through(
            as_of, year, sold, planned_through=planned_through,
            later_purchase=_first_later_purchase(sold, txns, window_closes, classifications),
            covered_through=_latest_covered_sale(coverage, history_gap, as_of, today),
            order_matters=priced.order_matters,
        ).isoformat(),
        no_buy_tickers=_no_buy_tickers(sold, classifications),
        free_from=free_from, ira_takes=ira_takes,
        filing_status=filing_status, anchor=anchor,
        lots=sorted_lots, eligible_lot_ids=[l.id for l in eligible],
        planned_sale_lot_ids=planned_sales,
        st_loss_harvested=st_loss, lt_loss_harvested=lt_loss,
        total_loss_harvested=total_loss, wash_sale_blocked_loss=blocked_loss,
        tax_advantaged_loss=tax_advantaged_loss, spouse_loss=spouse_loss,
        spouse_excluded=spouse_excluded,
        unplanned_loss=unplanned_loss,
        baseline_net_st_gain=round(base_st, 2),
        baseline_net_lt_gain=round(base_lt, 2),
        new_net_st_gain=round(new_st, 2),
        new_net_lt_gain=round(new_lt, 2),
        baseline_capital_loss_used_against_ordinary=round(baseline_loss_deduction, 2),
        capital_loss_used_against_ordinary=round(harvested_loss_deduction, 2),
        capital_loss_carryforward=carryforward["after"]["total"],
        baseline_fed_tax=start_tax, harvested_fed_tax=harvested_anchored,
        fed_savings=fed_savings,
        baseline_niit=baseline_niit, harvested_niit=harvested_niit,
        niit_relief=niit_relief, niit_modeled=niit_modeled,
        state_modeled=state_modeled, state_mtr=state_mtr,
        state_savings=state_savings,
        state_rate_floor_note=state_rate_floor_note, state_repriced=state_effect["modeled"], state_limitations=state_limitations,
        state_refusal=state_refusal,
        state_excise_unpriced=((tax_law.get("state") or {}).get("code") == "WA" and wa_price is None),
        state_excise_note=excise_note,
        total_savings=total_savings, effects=effects,
        fed_ordinary_mtr=ord_mtr, fed_ltcg_mtr=ltcg_mtr,
        state_no_income_tax=no_income_tax,
        state_cache_mismatch=cache_mismatch,
        nonresident_income_warning=(
            _NONRESIDENT_INCOME_WARNING if _nonresident_income_flag(profile)
            else None),
        salt_cap_may_move=(not repriced and salt_cap_may_move(
            result, tax_law, year, filing_status, return_agi,
            [harvested_agi])),
        ctc_refunds=(base_out["ctc_refund"], harv_out["ctc_refund"]),
        medical_floor_may_move=(not repriced and medical_floor_may_move(
            result, return_agi, [harvested_agi])),
        schedule_a_repriced=repriced, schedule_a_held=held_notes,
        replacement_basis_by_order=basis_floor is not None,
        purchase_order_matters=priced.order_matters,
        unverified_loss=unverified_loss,
        transaction_coverage=(None if coverage is None else {
            "accounts": coverage["accounts"], "from": coverage["from"].isoformat(),
            "through": coverage["through"].isoformat()}),
    )


# --------------------------------------------------------------------------
# Serialization + rendering
# --------------------------------------------------------------------------

def _lot_to_dict(l: HoldingLot) -> dict:
    d = dict(l.__dict__)
    d["acquired"] = l.acquired.isoformat()
    return d


def _report_to_dict(r: HarvestReport) -> dict:
    return {
        "schema": r.schema, "name": r.name, "tax_year": r.tax_year,
        "created": r.created, "projected": r.projected, "as_of": r.as_of, "as_of_source": r.as_of_source,
        "planned_purchases_through": r.planned_purchases_through,
        "window_closes": r.window_closes, "sale_valid_through": r.sale_valid_through,
        "no_buy_tickers": r.no_buy_tickers, "free_from": r.free_from, "ira_takes": r.ira_takes, "filing_status": r.filing_status,
        "anchor": r.anchor,
        "lots": [_lot_to_dict(l) for l in r.lots],
        "eligible_lot_ids": r.eligible_lot_ids,
        "planned_sale_lot_ids": r.planned_sale_lot_ids,
        "st_loss_harvested": r.st_loss_harvested,
        "lt_loss_harvested": r.lt_loss_harvested,
        "total_loss_harvested": r.total_loss_harvested,
        "wash_sale_blocked_loss": r.wash_sale_blocked_loss,
        "tax_advantaged_loss": r.tax_advantaged_loss,
        "spouse_loss": r.spouse_loss,
        "unplanned_loss": r.unplanned_loss,
        "baseline_net_st_gain": r.baseline_net_st_gain,
        "baseline_net_lt_gain": r.baseline_net_lt_gain,
        "new_net_st_gain": r.new_net_st_gain,
        "new_net_lt_gain": r.new_net_lt_gain,
        "baseline_capital_loss_used_against_ordinary": r.baseline_capital_loss_used_against_ordinary,
        "capital_loss_used_against_ordinary": r.capital_loss_used_against_ordinary,
        "capital_loss_carryforward": r.capital_loss_carryforward,
        "baseline_fed_tax": r.baseline_fed_tax,
        "harvested_fed_tax": r.harvested_fed_tax,
        "fed_savings": r.fed_savings,
        "baseline_niit": r.baseline_niit, "harvested_niit": r.harvested_niit,
        "niit_relief": r.niit_relief, "niit_modeled": r.niit_modeled,
        "state_modeled": r.state_modeled, "state_mtr": r.state_mtr,
        "state_savings": r.state_savings, "total_savings": r.total_savings,
        "effects": r.effects,
        "state_rate_floor_note": r.state_rate_floor_note,
        "state_repriced": r.state_repriced, "state_refusal": r.state_refusal,
        "state_limitations": list(r.state_limitations),
        "state_excise_unpriced": r.state_excise_unpriced,
        "state_excise_note": r.state_excise_note,
        "fed_ordinary_mtr": r.fed_ordinary_mtr, "fed_ltcg_mtr": r.fed_ltcg_mtr,
        "state_no_income_tax": r.state_no_income_tax,
        "state_cache_mismatch": r.state_cache_mismatch,
        "nonresident_income_warning": r.nonresident_income_warning,
        "salt_cap_may_move": r.salt_cap_may_move,
        "medical_floor_may_move": r.medical_floor_may_move,
        "ctc_refunds": list(r.ctc_refunds),
        "schedule_a_repriced": r.schedule_a_repriced,
        "replacement_basis_by_order": r.replacement_basis_by_order,
        "purchase_order_matters": r.purchase_order_matters,
        "schedule_a_held": r.schedule_a_held,
        "unverified_loss": r.unverified_loss,
        "transaction_coverage": r.transaction_coverage,
    }


def _pct(v) -> str:
    return "—" if v is None else f"{v:.1%}"


def _free_sale_line(lot: HoldingLot, r: HarvestReport) -> str:
    first, last, unreviewed, confirmed = (r.free_from[lot.id][key] for key in ("first", "last", "unreviewed", "confirmed"))
    return (f"- **{lot.id}: the first day to sell is {first}{f', and the last is {last}' if last else ''}** by the purchases in `holdings.json`. "
            "If the exchange is closed that day for another reason, do not take the day beside it: write the next open day in `as_of` and run this again."
            + ("" if confirmed and last and last <= confirmed else
               f" **A sale{f' after {confirmed}' if confirmed else ''} is free only if nobody buys {lot.ticker} or the like from now until 30 days after it**, "
               "also not with dividends, in a 401(k), or as shares from work: `planned_purchases_through` does not cover that.")
            + (f" The loss then counts for {first[:4]}, not for {r.tax_year}." if first[:4] != str(r.tax_year) else
               " A sale after December 31 counts for the next year." if not last or last[:4] != first[:4] else "")
            + (f" This counts {', '.join(unreviewed)} as a replacement. If it is not substantially identical to {lot.ticker}, "
               "write that in `wash_sale_classifications`: the days can change." if unreviewed else ""))


def render_markdown(r: HarvestReport) -> str:
    lines = [f"# Tax-Loss Harvest \"{r.name}\" — TY{r.tax_year}", "", *projection_banner(r.projected)]

    source = ("`holdings.json` `as_of`" if r.as_of_source == "holdings"
              else "today's date, as `holdings.json` gives no `as_of`")
    planned = (f"**{r.planned_purchases_through}**" if r.planned_purchases_through
               else "not stated (`planned_purchases_through`), so no later sale is cleared")
    held_for = (f"a sale on **{r.as_of}** only" if r.sale_valid_through == r.as_of
                else f"a sale from {r.as_of} through **{r.sale_valid_through}**")
    lines += ["## What this models", "",
              f"- Sale (trade) date: **{r.as_of}**, from {source}",
              f"- Planned purchases listed through: {planned}",
              f"- These figures hold for {held_for}. The last such date is the earliest of "
              "December 31; 30 days before the date planned purchases are listed through "
              "(the sale date, when none is stated); 31 days before the first purchase listed "
              "after the sale's 30 days that may replace it; the last sale date the transaction "
              "history confirms; the last day a matched purchase stays in the window; and the "
              "last short-term day of a short-term lot. A basis transfer between planned sales, "
              "or a figure that changes with an order the file leaves open (same-day purchases "
              "or sales), restricts pricing to the modeled date. For another date, set `as_of` to its trade date and re-run.",
              f"- Filing status: {r.filing_status or 'unknown'}",
              f"- Federal ordinary marginal rate: **{_pct(r.fed_ordinary_mtr)}**; "
              f"LTCG rate at current income: **{_pct(r.fed_ltcg_mtr)}**",
              f"- Federal tax at each plan is **anchored** to "
              f"{"your projection's" if r.projected else 'your real `result.json`'} line 24 "
              f"({_money(r.anchor['line_24'])}); only the "
              "marginal effect of harvesting is computed.", ""]

    held = [l for l in r.lots if l.held_back]
    # The history hold is one answer for the whole file; the review hold is per
    # lot. Each banner states only the loss its own reason holds back.
    history_held = [l for l in held if l.history_gap]
    review_held = [l for l in held if l.classification_gaps]
    held_title = "Held back for wash-sale review" if review_held else _HELD_BACK
    if history_held:
        lines += [f"> **⚠ Wash-sale history not confirmed — "
                  f"{_money(sum(l.allowed_loss for l in history_held))} of losses held "
                  "back.** A purchase of the same security in the 30 days "
                  "before or after a sale, in your accounts, your spouse's or an IRA, can "
                  "disallow the loss (§1091), and this file does not confirm that history: "
                  f"{history_held[0].history_gap}. The lots under \"{held_title}\" are not "
                  "in the plan or the savings until `holdings.json` fixes that and the scan "
                  "re-runs.", ""]
    if review_held:
        amount = sum(l.allowed_loss for l in review_held)
        lines += [f"> **⚠ Wash-sale review incomplete — "
                  f"{f'{_money(amount)} of losses' if amount else 'the plan is'} held "
                  "back.** Each lot under "
                  f"\"{held_title}\" names its reason: a purchase of another ticker that "
                  "needs a reviewed decision in `wash_sale_classifications`; an order the file "
                  "leaves open (same-day purchases, sales of lots acquired the same day) that "
                  "changes the result, or more such orders than the scanner prices; shares of "
                  "one lot with different basis that go to different places; part of the "
                  "shares one account bought the same day when they belong to more than one "
                  "holding, one sold later; shares bought the same day beside another "
                  "owner's lot; a missing acquisition quantity; "
                  "or another sale held in the same `planned_sales` set. "
                  "These losses are not in the plan or the savings.", ""]
    if r.nonresident_income_warning:
        lines += [f"> **⚠ Nonresident income exposure:** "
                  f"{r.nonresident_income_warning}", ""]
    if r.state_rate_floor_note:
        lines += [f"> **State rate is a floor:** {r.state_rate_floor_note}", ""]
    if r.state_cache_mismatch:
        # A known cache-vs-resident mismatch always wins over any stale claim
        # the cache makes (mirrors /tax-project's precedence rule) — never
        # print "$0 — correct and complete" for the wrong state's cache.
        lines += [f"> **⚠ State cache mismatch:** {r.state_cache_mismatch}.", ""]
    elif not r.state_modeled:
        if r.state_refusal:
            lines += [f"> **State savings are not counted:** {r.state_refusal}", ""]
        elif r.state_no_income_tax and r.nonresident_income_warning:
            # Codex round-23 P2: with nonresident source-state exposure the
            # resident-state no-tax fact still holds, but "complete" does
            # NOT — the source state's unmodeled tax can change the value
            # and ranking of harvested lots.
            lines += ["> **State savings: $0 for the RESIDENT state (no "
                      "individual income tax) — NOT the complete picture.** "
                      "`flags.has_nonresident_source_income` is set: another "
                      "state's tax on this income is not modeled here, so "
                      "the fed_savings figure alone understates what a "
                      "harvest decision should weigh.", ""]
        elif r.state_excise_unpriced:
            lines += ["> **WA excise savings not modeled:** there is no individual wage income tax. Only qualifying long-term gains/losses affect the separate excise; this scanner reports federal savings and does not price WA excise savings.", ""]
        elif r.state_no_income_tax:
            lines += ["> **State savings: $0 — correct and complete.** This "
                      "state levies no individual income tax "
                      "(`tax_law.state.type = \"none\"`), so there are no "
                      "state-side savings to model; the fed_savings figure "
                      "is the complete picture.", ""]
        else:
            lines += ["> **State savings not modeled** — `tax_law.state.brackets` is empty "
                      "(no income tax, or `/tax-setup` did not fetch state brackets). The "
                      "fed_savings figure is correct, but a state-tax taxpayer is leaving "
                      "additional savings on the table. Run `/tax-setup` to fetch them.", ""]
    if r.state_excise_note:
        lines += [f"> **WA excise:** {r.state_excise_note}", ""]
    if not r.niit_modeled:
        lines += [f"> **⚠ NIIT NOT MODELED** — no `federal.niit.threshold` in "
                  f"`tax_law_{r.tax_year}.json`. The 3.8% surtax (§1411) is **excluded "
                  "from fed_savings**; a high-income taxpayer above the NIIT threshold "
                  "is missing up to 3.8% × harvested loss of additional relief. Run "
                  "`/tax-setup` to fetch the threshold.", ""]

    # The inventory includes kept lots. The replacement-basis amounts below
    # are limited to the trades in this plan.
    total_unrealized = round(sum(lot.unrealized_loss for lot in r.lots), 2)
    held_row = [f"| {held_title} | {_money(r.unverified_loss)} |"] if held else []
    spouse_row = ([f"| Spouse's lots excluded from this return | {_money(r.spouse_loss)} |"]
                  if r.spouse_loss else [])
    kept_row = [f"| Losses on lots kept | {_money(r.unplanned_loss)} |"] if r.unplanned_loss else []
    lines += ["## Bottom line", "",
              "| Item | Amount |", "|---|---:|",
              f"| Total unrealized losses (all lots) | "
              f"{_money(total_unrealized)} |",
              f"| Wash-sale exposure (§1091) | {_money(r.wash_sale_blocked_loss)} |",
              *held_row,
              f"| Tax-advantaged accounts (not deductible) | "
              f"{_money(r.tax_advantaged_loss)} |",
              *spouse_row,
              *kept_row,
              f"| **Eligible to harvest this year** | "
              f"**{_money(r.total_loss_harvested)}** |",
              f"|   of which short-term | {_money(r.st_loss_harvested)} |",
              f"|   of which long-term | {_money(r.lt_loss_harvested)} |"]
    # When NIIT applies (modeled + the harvest actually moves the surtax), show
    # the regular-tax-relief vs NIIT-relief breakdown so the user sees exactly
    # where the savings came from. When NIIT_relief is $0 (below threshold or
    # not modeled), collapse to the single `Federal tax savings` row to keep
    # the table tight.
    regular_tax_relief = round(r.fed_savings - r.niit_relief, 2)
    if r.niit_modeled and r.niit_relief != 0:
        lines += [
            f"| Federal regular-tax relief | {_money(regular_tax_relief)} |",
            f"| Federal NIIT relief (§1411, 3.8%) | {_money(r.niit_relief)} |",
            f"| **Federal tax savings (total)** | **{_money(r.fed_savings)}** |",
        ]
    else:
        lines.append(f"| Federal tax savings | **{_money(r.fed_savings)}** |")
    if r.state_modeled:
        state_savings_suffix = ""
    elif r.state_no_income_tax:
        state_savings_suffix = " (no state income tax)"
    else:
        state_savings_suffix = " (not modeled)"
    carryforward = r.effects["carryforward"]
    added = carryforward["added"]
    basis = r.effects["replacement_basis"]
    lines += [f"| State tax savings (est.) | "
              f"{_money(r.state_savings)}"
              f"{state_savings_suffix} |",
              f"| **Total savings this year** | **{_money(r.total_savings)}** |",
              f"| Capital-loss carryforward to next year | "
              f"{_money(r.capital_loss_carryforward)} |",
              f"| Capital-loss carryforward added | {_money(added['total'])} |"]
    if added["short_term"] is not None and added["long_term"] is not None:
        lines += [f"| Short-term capital-loss carryforward added | {_money(added['short_term'])} |",
                  f"| Long-term capital-loss carryforward added | {_money(added['long_term'])} |"]
    lines += [f"| Wash-sale loss deferred into replacement basis | {_money(basis['deferred'])} |",
              f"| Loss this plan loses for good (an IRA bought the replacement) | {_money(basis['permanent'])} |",
              f"| Wash-sale loss with unresolved replacement basis | {_money(basis['unresolved'])} |",
              ""]
    if r.replacement_basis_by_order:
        lines += ["The order of same-day purchases decides which replacement takes the "
                  "disallowed loss. The deferred and permanent rows show what every order "
                  "agrees on; the rest is unresolved.", ""]
    reasons = carryforward["lower_bound_reasons"]
    if "taxable_income" in reasons:
        lines += ["Taxable income may be below $0 after the harvest, and the IRS worksheet then "
                  "uses less of the capital-loss deduction. The carryforward figures are lower "
                  "bounds, and the carryforward added is not split by term.", ""]
    if carryforward["gains_source"] != "by_term" and carryforward["after"]["total"] > 0:
        lines += ["The return has no Schedule D short- and long-term detail, so the "
                  "carryforward is not split by term.", ""]
    if "line_7_capped" in reasons:
        lines += ["Form 1040 line 7 caps a net capital loss, so the carryforward figures "
                  "are lower bounds.", ""]

    lines += ["## Schedule D after harvest", "",
              "| | Baseline | After harvest |", "|---|---:|---:|",
              f"| Net short-term gain/(loss) | "
              f"{_money(r.baseline_net_st_gain)} | {_money(r.new_net_st_gain)} |",
              f"| Net long-term gain/(loss) | "
              f"{_money(r.baseline_net_lt_gain)} | {_money(r.new_net_lt_gain)} |",
              f"| Capital-loss deduction (Schedule D line 21) | "
              f"{_money(r.baseline_capital_loss_used_against_ordinary)} | "
              f"{_money(r.capital_loss_used_against_ordinary)} |", ""]

    lots_by_id = {lot.id: lot for lot in r.lots}
    sold = [lots_by_id[lot_id] for lot_id in r.planned_sale_lot_ids]
    sold_ids = set(r.planned_sale_lot_ids)
    lines += ["## Harvest plan (sale order)", "",
              "Sell the oldest acquisitions first. Lots acquired on the same date can be sold "
              "in any order: the figures are the lowest any order allows.", ""]
    if not sold:
        lines.append(f"- No lot is cleared to harvest. See \"{held_title}\" below." if held
                     else "- No eligible losing lots — nothing to harvest.")
    else:
        lines += ["| Lot | Ticker | Account | Held | Allowed loss | "
                  "Disallowed (§1091) | Est. $ saved/$ | Sell with |",
                  "|---|---|---|---|---:|---:|---:|---|"]
        for l in sold:
            disallowed_cell = (_money(l.disallowed_loss)
                               if l.disallowed_loss > 0
                               else "—")
            term = ("SHORT / LONG" if l.short_term_loss and l.long_term_loss else
                    "LONG" if l.long_term_loss else "SHORT" if l.short_term_loss else "—")
            lines.append(
                f"| {l.id} | {l.ticker} | {l.account} | "
                f"{term} | {_money(l.allowed_loss)} | "
                f"{disallowed_cell} | {_pct(l.est_value_per_dollar)} | "
                f"{', '.join(l.sell_with) or '—'} |")
        if any(l.sell_with for l in sold):
            lines += ["",
                      "_**Sell with:** the priced loss relies on the named earlier sales. "
                      "Those sales use replacement shares or transfer basis into this lot._"]
        # Partial-block footnote — only render when there's anything partial to footnote.
        partials = [l for l in sold if l.wash_sale_status == "partial"]
        if partials:
            lines += ["",
                      "_**Partial wash-sale blocks** (lots with `Disallowed` populated): "
                      "a replacement buy in the ±30-day §1091 window matches part of the "
                      "sold quantity. Per IRC §1091, only the matched share count is "
                      "disallowed; the rest of the loss is fully harvestable. The disallowed "
                      "portion may shift to taxable replacement basis; an IRA/Roth replacement "
                      "loses it permanently. See the replacement basis plan._"]
    lines.append("")

    if held:
        lines += [f"## {held_title}", "",
                  "| Lot | Ticker | Account | Held | Loss held back | Review needed |",
                  "|---|---|---|---|---:|---|"]
        for l in held:
            reasons = ([l.history_gap] if l.history_gap else []) + l.classification_gaps
            reason = "<br>".join(reason.replace("|", r"\|") for reason in reasons)
            account = l.account.replace("|", r"\|")
            lines.append(f"| {l.id} | {l.ticker} | {account} | {l.holding_period.upper()} | "
                         f"{_money(l.allowed_loss)} | {reason} |")
        lines.append("")

    adjustments = [(lot, a) for lot in r.lots for a in lot.wash_sale_adjustments]
    if adjustments:
        lines += ["## Wash-sale replacement basis plan", "",
                  "These adjustments show how replacement shares match each losing lot. "
                  "Replacement-basis totals cover amounts still deferred after the planned "
                  "sales and losses permanently disallowed or unresolved. Reconcile the plan "
                  "with broker records after the trades.", "",
                  *(["> **⚠ Same-day purchase order:** the file gives no time of day, and the "
                     "order of same-day purchases changes which replacement takes which loss. "
                     "This table shows one order; the totals above show only what every order "
                     "agrees on. Use the broker's trade times.", ""]
                    if r.purchase_order_matters else []),
                  "| Losing lot | Replacement ticker | Replacement date | Account | Shares | Basis increase | Permanent loss |",
                  "|---|---|---|---|---:|---:|---:|"]
        for lot, a in adjustments:
            increase = "Unresolved" if a["basis_increase"] is None else _money(a["basis_increase"])
            if a["applied_to_later_sale"]:
                increase += f" (applied to sale of {a['replacement_lot_id']})"
            permanent = "Unresolved" if a["permanent_loss"] is None else _money(a["permanent_loss"])
            lot_label = lot.id if lot.id in sold_ids else f"{lot.id} (not sold by this plan)"
            lines.append(f"| {lot_label} | {a['replacement_ticker']} | {a['replacement_acquired']} | {a['replacement_account']} | "
                         f"{a['matched_quantity']:g} | {increase} | {permanent} |")
        if any(not a["complete"] for _, a in adjustments):
            lines += ["", "> **⚠ Replacement basis is unresolved:** supply actual purchase quantities "
                      "and account types, and confirm ownership of IRA replacements. "
                      "Other tax-advantaged accounts require manual treatment."]
        lines.append("")

    blocked = [l for l in r.lots if l.wash_sale_status == "fully_blocked" and l.id not in sold_ids]
    if blocked:
        # The loss comes back only through newer shares that are sold this year in a taxable account, on the same return.
        freed = [l.id for l in blocked if l.wash_sale_adjustments and r.ira_takes[l.id] == "none"
                 and all(a["complete"] and not a["permanent_loss"] and a["basis_increase"]
                         and l.acquired.isoformat() <= a["replacement_acquired"] <= f"{r.tax_year}-12-31"
                         and (not r.spouse_excluded or a["owner_is_taxpayer"] is not False) for a in l.wash_sale_adjustments)]
        lost, perhaps = ([l.id for l in blocked if r.ira_takes[l.id] == takes] for takes in ("all", "open"))
        lines += ["## Fully wash-sale blocked lots", "",
                  *([f"_**Do not sell {', '.join(lost)} on {r.as_of}: an IRA bought the replacement, so the loss would be gone for good.**_", ""]
                    if lost else []),
                  *([f"_**Do not sell {', '.join(perhaps)} on {r.as_of} before you know which purchase takes the loss.** One was made in an IRA, or the file does not "
                     "say what kind of account made it. If an IRA takes the loss, yours or your spouse's, it would be gone for good. Which one does depends on the order of one "
                     "day's purchases and on your other sales. Where it is missing, add `account_type` and `owner_is_taxpayer` to the purchase._", ""] if perhaps else []),
                  "_The loss can count again for a sale 31 days or more after the last purchase of these or substantially identical shares, "
                  "in any of the accounts, with no such purchase for 30 days after the sale. In which year it counts follows that sale._", "",
                  *(_free_sale_line(lot, r) for lot in blocked if lot.id in r.free_from), "",
                  "_These lots have replacement purchases matching at least the lot's "
                  "share count in the ±30-day §1091 window. Selling one calls for "
                  "repricing the plan with its lot ID included._", "",
                  *([] if len(lost) == len(blocked) else [
                  "_**For taxable replacements, the disallowed loss is DEFERRED, not lost** (§1091(d)): it is added "
                  "to the cost basis of the replacement shares, and the original holding "
                  "period tacks on (§1223), so the tax benefit is recovered when those "
                  "replacement shares are later sold in a non-wash transaction. This "
                  "basis plan above records the adjustment where its inputs are known. "
                  "Future-year tax savings depend on later trades. **Exception:** if the replacement was bought inside the "
                  "seller's own IRA/Roth (Rev. Rul. 2008-5), the loss is PERMANENTLY lost — an IRA has "
                  "no adjustable basis to absorb it._", ""]),
                  *([f"_**Lots {', '.join(freed)}, if you can sell the replacement shares too:** sell all of them, old and new, this year, after "
                     "the new ones came in, and buy none for 30 days. Then the loss can count this year. To price it, list the new shares "
                     "as a lot (one lot for the shares of one day), set `as_of` to that sale and name both lots in `planned_sales`. New shares "
                     "at a gain cannot be named: their gain comes off the loss._", ""] if freed else []),
                  "| Lot | Ticker | Account | Loss | Blocked by |",
                  "|---|---|---|---:|---|"]
        for l in blocked:
            # A sale a default plan keeps out says why (`_price_plan`'s kept_out).
            why = "<br>".join(part.replace("|", r"\|") for part in
                              [l.wash_sale_reason or "", *l.classification_gaps] if part)
            lines.append(
                f"| {l.id} | {l.ticker} | {l.account} | "
                f"{_money(l.unrealized_loss)} | {why or '—'} |")
        lines.append("")

    # Tax-advantaged account losses — listed separately so the user sees them
    # but knows the skill is NOT recommending a sell-for-tax-savings (no §165
    # capital-loss deduction inside IRA/401(k)/HSA/Roth). Surfacing them as
    # a discrete section is more honest than silently dropping the lot.
    tax_adv = [l for l in r.lots
               if l.tax_advantaged and l.unrealized_loss > 0
               and not (r.spouse_excluded and l.owner == "spouse")]
    if tax_adv:
        lines += ["## Tax-advantaged account positions (no deductible loss)", "",
                  "_These positions are at an unrealized loss inside a tax-advantaged "
                  "account (IRA, 401(k), HSA, Roth). §165 does not allow a capital-loss "
                  "deduction for sales inside such accounts, so harvesting here would "
                  "yield $0 in tax savings. Listed for portfolio-management visibility "
                  "only. Per Rev. Rul. 2008-5, buys in these accounts STILL trigger "
                  "§1091 on harvests in your taxable accounts._", "",
                  "| Lot | Ticker | Account | Held | Unrealized loss |",
                  "|---|---|---|---|---:|"]
        for l in tax_adv:
            lines.append(
                f"| {l.id} | {l.ticker} | {l.account} | "
                f"{l.holding_period.upper()} | {_money(l.unrealized_loss)} |")
        lines.append("")

    # Gain lots — for visibility (no action recommended this year)
    gains = [l for l in r.lots if l.unrealized_loss == 0 and l.id not in sold_ids and not l.held_back]
    if gains:
        lines += ["## Positions at a gain (no harvest action)", "",
                  "| Lot | Ticker | Account | Held | Unrealized gain |",
                  "|---|---|---|---|---:|"]
        for l in gains:
            unr_gain = round(l.current_value - l.cost_basis, 2)
            lines.append(
                f"| {l.id} | {l.ticker} | {l.account} | "
                f"{l.holding_period.upper()} | {_money(unr_gain)} |")
        lines.append("")

    # §1091's window runs 30 days BEFORE the sale too: a buy between today and a
    # later trade date the report clears replaces the sale just as one after it.
    no_buy = ([f"- From today until 30 days after your trade date ({r.window_closes} for a "
               f"sale on {r.as_of}), do not buy {', '.join(r.no_buy_tickers)}, or any "
               "substantially identical security, or acquire one in a fully taxable trade, "
               "or a contract or option to buy one, in any account the file pools: your "
               "IRAs, your spouse's accounts and a corporation you control included."]
              if r.no_buy_tickers else [])
    # A caution that cannot concern this plan hides the ones that do.
    matching = bool(adjustments or held or blocked or any(lot.sell_with for lot in sold))
    sale = datetime.date.fromisoformat(r.as_of)
    # A replacement also takes over the days of the lot that it replaces.
    near_a_year = bool(adjustments) or any(abs((sale - lot.acquired).days - 365) <= 3 for lot in r.lots)
    lines += ["## Caveats",
              *(["- **Wash-sale matching uses the plan's sale order.** Each sale matches "
                 "substantially identical acquisitions within 30 days before or after it, "
                 "earliest acquisition first. Each replacement share counts once. A lot's "
                 "own shares are excluded from its sale's match. Accounts are matched by "
                 "trimmed, case-insensitive labels. A purchase without a quantity, the only "
                 "buy at its ticker, date and account, holds the sale of each lot there its "
                 "owner may hold until it states one. Beside another buy, and for other "
                 "sales, it is a replacement of unknown size. The file has no time of day, "
                 "so purchases on one date and sales of lots acquired the same day are "
                 "priced in every order that can change the result. A sale taking part of the shares one account bought the "
                 "same day, when more than one holding owns them and one is sold later, is "
                 "held, since which shares are whose is not settled. The order allowing "
                 "the least loss is used when it is lowest in both short- and long-term "
                 "loss; otherwise the plan is held. When the shares of one lot carry "
                 "different basis or holding periods and go to different places (allowed, or "
                 "different replacements), which shares go where is not settled: an explicit "
                 "plan is held, and a default plan keeps the earlier sales that pass basis into "
                 "that lot.",
                 "- **Basis can follow a later sale in the plan.** Matched loss and holding "
                 "period carry into the corresponding shares of a linked taxable lot sold "
                 "later. A replacement sold earlier in the plan is treated as deferred. "
                 "Known taxable shares outside the plan carry basis into their eventual "
                 "sale. The seller's own IRA or Roth IRA permanently loses the matched "
                 "loss. Missing purchase facts can leave replacement basis unresolved."] if matching else []),
              *no_buy,
              *(["- **Tax-advantaged-account lots are excluded from harvest** (`tax_advantaged: "
                 "true` per lot in `holdings.json`). §165 does not allow Schedule D capital "
                 "losses for sales inside IRA/401(k)/HSA/Roth accounts — harvesting there yields "
                 "$0 tax savings. However, per **Rev. Rul. 2008-5**, BUY transactions in those "
                 "accounts STILL trigger §1091 on harvests in your taxable accounts, and the "
                 "disallowed loss in that case is **permanently lost** (the IRA has no basis to "
                 "absorb it). Include IRA accounts in `holdings.json` so the matching pool is "
                 "correct, but mark the lots `tax_advantaged: true`."] if any(lot.tax_advantaged for lot in r.lots) else [
                 "- **A purchase inside an IRA, a 401(k) or an HSA counts too.** An IRA takes the loss away forever (Rev. Rul. 2008-5). List "
                 "these accounts in `holdings.json`, their lots with `tax_advantaged: true`."]),
              "- **Different tickers require a reviewed decision.** Record each pair in "
              "`wash_sale_classifications`. An unresolved in-window purchase holds "
              "back the remaining loss.",
              "- **Accounts are pooled across the holdings file.** The user controls which "
              "accounts to include — to model §1091's spouse/IRA reach, include those "
              "accounts' transactions. A lot is cleared only against a "
              "`transaction_coverage` statement that names every account the file names "
              "and spans 30 days before the sale through as much of the 30 days after it "
              "as has passed; otherwise every taxable loss is held back, not read as "
              "clear. Purchases still to come fall in that window too — dividend "
              "reinvestment, automatic investments, RSU vests, ESPP purchases: list them "
              "as planned buys, or stop them.",
              *(["- **State savings:** the state tax of the start, worked again at the lower income.",
                 *(f"- {note}" for note in r.state_limitations)] if r.state_repriced else
                ["- **Federal only on the anchored side.** State savings is a simplified "
                 "estimate (the federal taxable-income reduction through the state's ordinary brackets); "
                 "states with preferential capital-gains treatment or non-conformity may "
                 "differ. Degrades to $0 when state brackets aren't fetched.",
                 *(f"- Why the state tax is not worked out again: {note}" for note in r.state_limitations)]),
              *(["- **Holding period uses fixed 365-day comparison** (>365 = long). Leap-year "
                 "boundary cases within 1–2 days of one year may differ from a calendar-month "
                 "calculation."] if near_a_year else []),
              "- **Use TRADE dates, not settlement dates** (IRS Pub. 550). A sale on December 31 counts for this year even though "
              "the cash settles in January. Exception: the closing leg of a short sale uses its settlement date (§1233).",
              *(["- A loss over the yearly limit ($3,000, or $1,500 for married filing separately) moves to next year's Schedule D."]
                if r.capital_loss_carryforward > 0 else []),
              *(["- **NIIT relief (§1411, 3.8%)** is part of the federal "
                 "savings. A high-MAGI taxpayer harvesting capital losses gets relief "
                 "both from a lower NII base AND from MAGI dropping further below (or even "
                 "below) the §1411 threshold; both are reflected. Net investment income "
                 "is interest, ordinary dividends and the Schedule D net: short-term "
                 "gains included, a net loss up to the yearly limit. For a filer who "
                 "excludes foreign earned income, §1411 adds the exclusion back to MAGI "
                 "and this report does not, so the relief can be more than shown."] if r.niit_relief or r.baseline_niit else [] if not r.niit_modeled else [
                 "- The 3.8% tax on investment income (NIIT) changes nothing here. For a filer who excludes foreign earned income, "
                 "that income is not added back, so there can be more saving than shown."]),
              "- OBBBA Schedule 1-A (line 13b) deductions are held at the baseline "
              "amount: a harvest that lowers MAGI through a phase-out restores "
              "deduction this report does not, so it may save more than shown."]
    lines += ["- The earned income credit is not counted, so a change of income that changes it costs or saves more than shown."]
    lines += child_refund_caveat(r.tax_year, *r.ctc_refunds)
    lines += schedule_a_caveat(r.schedule_a_repriced, r.schedule_a_held)
    if r.schedule_a_repriced and r.state_modeled and not r.state_repriced:
        lines += ["- The state estimate keeps the held deduction: it prices the "
                  "federal taxable-income change at a state rate, and the "
                  "re-priced Schedule A is federal. Where the harvest lowers the "
                  "medical floor or raises the SALT cap, it may save more than "
                  "shown."]
    lines += salt_phasedown_caveat(
        r.salt_cap_may_move, "a harvest that lowers modified AGI while it is above the "
        "threshold can save more than shown.")
    lines += medical_floor_caveat(
        r.medical_floor_may_move, "a harvest can save more than shown.")
    lines += ["- This is a planning estimate, not a filed return. Confirm with your broker's "
              "realized lot reports before executing trades.", ""]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _main(argv: list) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="agents.lib.loss_harvest")
    parser.add_argument("--result", required=True, help="path to result.json")
    add_workspace_argument(parser)
    parser.add_argument("--year", required=True, help="current tax year")
    parser.add_argument("--holdings", required=True,
                        help="path to holdings.json (must live under workspace)")
    parser.add_argument("--name", default="harvest",
                        help="scenario name (single path segment, default: harvest)")
    parser.add_argument("--today", default=None,
                        help="override today's date YYYY-MM-DD (testing only: never use it to make an old history fit)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of markdown")
    parser.add_argument("--no-save", action="store_true",
                        help="do not write scenarios/<name>.json")
    args = parser.parse_args(argv)

    try:
        year = _validate_year_arg(args.year)
        workspace = resolve_workspace(args.workspace).resolve()
        result_path = _resolve_under(args.result, workspace)
        result = _read_json(result_path)
        read_tax_year(result, year, projection_allowed=True)

        profile = whole_interview(_read_json(workspace / "taxpayer_profile.json"))
        tax_law_path = workspace / f"tax_law_{year}.json"
        tax_law = _read_json(tax_law_path) if tax_law_path.exists() else {}

        holdings_path = _resolve_under(args.holdings, workspace)
        holdings = _read_json(holdings_path)

        name = _validate_name(args.name)
        today = (datetime.date.fromisoformat(args.today) if args.today
                 else datetime.date.today())
    except (WorkspaceError, LossHarvestError, ScenarioError, RolloverError,
            ProjectionError, ValueError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    try:
        report = build_harvest(result, profile, tax_law, holdings, year,
                               name=name, today=today)
    except (LossHarvestError, ScenarioError, ProjectionError, ValueError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    data = _report_to_dict(report)
    if not args.no_save:
        try:
            out = save_scenario(workspace, name, data)
            print(f"# Saved {redact(out)}", file=sys.stderr)
        except (ScenarioError, RolloverError) as e:
            print(f"ERROR: {redact(e)}", file=sys.stderr)
            return 1

    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
