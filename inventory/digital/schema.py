"""Digital holding wire contracts. The domain service still validates every field and rule."""
from typing import Literal

from pydantic import Field, JsonValue

from inventory.schema import OperationRequest, WireModel
from .rules import CYCLES, GROUPS, IMPACTS, KINDS, PAYERS, PAYMENTS, STATUSES, USERS


def accepted(table):
    """Codes, plus their Chinese labels on input; responses always carry codes."""
    return Literal[tuple(table) + tuple(table.values())]


Kind = accepted(KINDS)
Group = accepted(GROUPS)
Cycle = accepted(CYCLES)
Status = accepted(STATUSES)
Impact = accepted(IMPACTS)
UsedBy = accepted(USERS)
PaidBy = accepted(PAYERS)
Payment = accepted(PAYMENTS)
Amount = str | int | float
MASK = 'Masked to the last four digits unless a browser list/detail read passes reveal=1.'


class Evidence(WireModel):
    file: str | None = None
    email_date: str | None = None
    sender: str | None = None


class PhoneInput(WireModel):
    number: str | None = Field(None, description='International format such as +852…; 11-digit mainland numbers '
                                                 'gain +86. Blank or null records the line before its number is known.')
    carrier: str | None = None
    purpose: str | None = None
    payment: Payment | None = None
    last_topup_on: str | None = None
    bound_accounts: list[str] | None = None


class HoldingChanges(WireModel):
    name: str | None = None
    kind: Kind | None = None
    group: Group | None = None
    amount: Amount | None = Field(None, description='Per-cycle total already including quantity; null when unknown.')
    currency: str | None = None
    cycle: Cycle | None = None
    cycle_years: int | None = None
    quantity: int | None = None
    last_charged_on: str | None = None
    next_charge_on: str | None = None
    channel: str | None = Field(None, description='Card tail, Apple, Alipay, WeChat, platform balance… never a full card number.')
    used_by: UsedBy | None = None
    paid_by: PaidBy | None = None
    ends_on: str | None = None
    impact: Impact | None = None
    notes: str | None = None
    evidence: list[Evidence] | None = None
    item_id: str | None = None
    phone: PhoneInput | None = None


class CreateHolding(HoldingChanges, OperationRequest):
    id: str | None = None
    name: str
    cycle: Cycle
    status: Status | None = None
    reason: str | None = None


class UpdateHolding(OperationRequest):
    version: int
    reason: str
    changes: HoldingChanges


class ChangeStatus(OperationRequest):
    version: int
    reason: str
    status: Status
    ends_on: str | None = None


class RecordCharge(OperationRequest):
    charge_id: str | None = None
    charged_on: str
    amount: Amount
    currency: str | None = None
    source: str | None = None
    reason: str | None = None


class PhoneView(WireModel):
    number: str | None = Field(description=MASK + ' null while the number is still to be filled in.')
    number_masked: bool
    number_tail: str | None
    carrier: str
    purpose: str
    payment: str
    last_topup_on: str | None
    bound_accounts: list[str]


class ImportSource(WireModel):
    source: str
    source_id: str


class EvidenceView(WireModel):
    file: str
    email_date: str | None
    sender: str


class HoldingView(WireModel):
    id: str
    name: str
    kind: str
    group: str
    amount: str | None
    currency: str
    cycle: str
    cycle_years: int | None
    quantity: int
    last_charged_on: str | None
    next_charge_on: str | None = Field(description='The saved next charge date only; never an inferred value.')
    next_charge_inferred_on: str | None = Field(
        description='Inferred from the cycle anchor when the holding is active with a fixed cycle and no saved '
                    'date today or later; read-only, never write it back.')
    next_charge_is_inferred: bool
    cycle_anchor_on: str | None = Field(
        description='Read-only billing anchor: every expected date is this date plus whole cycles, month ends '
                    'truncated (1-31 → 2-28 → 3-31).')
    channel: str
    used_by: str
    paid_by: str
    reimbursable: bool
    status: str
    ends_on: str | None
    impact: str
    notes: str
    evidence: list[EvidenceView]
    item_id: str | None
    phone: PhoneView | None
    labels: dict[str, str]
    monthly_amount: str | None
    monthly_note: str | None
    import_source: ImportSource | None
    version: int
    created_at: str
    updated_at: str


class HoldingsResult(WireModel):
    holdings: list[HoldingView]


class ItemBrief(WireModel):
    id: str
    name: str


class ChargeView(WireModel):
    id: str
    charged_on: str
    amount: str
    currency: str
    source: str
    created_at: str


class MonthlyCharges(WireModel):
    month: str
    count: int
    totals: dict[str, str]


class HoldingDetail(HoldingView):
    item: ItemBrief | None
    charges: list[ChargeView]
    monthly_charges: list[MonthlyCharges]


class ChargeRecorded(WireModel):
    charge: ChargeView
    holding: HoldingView


class HoldingQuery(WireModel):
    kind: str = ''
    group: str = ''
    status: str = ''
    reveal: str = Field('', description='1/true/yes reveals full numbers for browser reads; ignored for MCP.')
    as_of: str = ''


class DetailQuery(WireModel):
    reveal: str = Field('', description='1/true/yes reveals full numbers for browser reads; ignored for MCP.')
    as_of: str = ''


class AsOfQuery(WireModel):
    as_of: str = Field('', description='YYYY-MM-DD; defaults to the server local date.')


class WindowQuery(AsOfQuery):
    days: str = '30'


class RiskQuery(WindowQuery):
    topup_days: str = Field('60', description='Manual top-up phones older than this many days are listed.')


class SimilarQuery(WireModel):
    name: str = ''
    group: str = ''
    keyword: str = ''


class SummaryRow(WireModel):
    id: str
    name: str
    kind: str
    group: str
    status: str
    used_by: str
    paid_by: str
    amount: str | None
    currency: str
    cycle: str
    cycle_years: int | None
    quantity: int
    monthly_amount: str | None
    monthly_base: str | None


class UnpricedRow(SummaryRow):
    reason: str


class Reimbursable(WireModel):
    monthly_total: str
    holdings: list[SummaryRow]


class Summary(WireModel):
    as_of: str
    base_currency: str
    approximate: bool
    note: str
    rates: dict[str, str]
    counted_status: str
    monthly_total: str
    ai_subtotal: str
    by_used_by: dict[str, str]
    by_paid_by: dict[str, str]
    by_group: dict[str, str]
    by_status: dict[str, str]
    reimbursable: Reimbursable
    holdings: list[SummaryRow]
    unpriced: list[UnpricedRow]
    counts: dict[str, int]


class UpcomingCharge(WireModel):
    date: str
    inferred: bool
    holding: SummaryRow
    amount: str | None
    currency: str
    base_amount: str | None
    channel: str


class Upcoming(WireModel):
    as_of: str
    days: int
    until: str
    base_currency: str
    approximate: bool
    note: str
    charges: list[UpcomingCharge]
    totals: dict[str, str]
    base_total: str
    unpriced: int
    undated: list[SummaryRow] = Field(
        description='Active holdings with a fixed cycle and no charge date to infer from, so they never appear in '
                    'charges; largest monthly equivalent first. Manual top-up phones are left to the risks.')
    undated_monthly_total: str = Field(description='Monthly equivalent of undated in the base currency.')


class RiskItem(WireModel):
    type: Literal['lapse_soon', 'cancelled_ending', 'charge_failed', 'phone_status', 'phone_topup', 'phone_rebind',
                  'phone_number_missing']
    label: str
    reason: str
    date: str | None
    days_left: int | None
    holding: HoldingView
    bound_accounts: list[str] | None = None


class Risks(WireModel):
    as_of: str
    days: int
    topup_days: int
    items: list[RiskItem]
    counts: dict[str, int]


class SimilarMatch(WireModel):
    holding: HoldingView
    reasons: list[str]
    score: int


class Similar(WireModel):
    query: dict[str, JsonValue]
    has_similar: bool
    matches: list[SimilarMatch]
