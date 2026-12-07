"""ETF fills, a reconciled cash ledger and entry-conditioned exit research."""

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from elliottwaver.errors import InputError
from elliottwaver.schemas.index_execution import (
    ExecutionPolicy,
    ExecutionSignal,
    ExitPolicy,
    FeeSchedule,
    ToolArchive,
    ToolQuote,
    USShadowArchive,
    USShadowObservation,
)
from elliottwaver.util import digest

if TYPE_CHECKING:
    from elliottwaver.evaluation.us_shadow import ShadowTape

ZERO = Decimal(0)
BPS = Decimal(10000)
EXIT_POLICIES: tuple[ExitPolicy, ...] = ("FIXED", "STAGNATION", "PARTIAL", "TRAILING")


def _round(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    return (value / step).to_integral_value(rounding=rounding) * step


def _lots(quantity: Decimal | int, lot: int) -> int:
    return max(0, int(quantity) // lot * lot)


def _fees(value: Decimal, rule: FeeSchedule, buy: bool, multiplier: int) -> dict[str, Decimal]:
    tax = rule.buy_tax_bps if buy else rule.sell_tax_bps
    return {
        key: _round(amount * multiplier, rule.cash_tick, ROUND_HALF_UP)
        for key, amount in (
            ("commission", max(rule.minimum_commission, value * rule.commission_bps / BPS)),
            ("exchange_fee", value * rule.exchange_bps / BPS),
            ("tax", value * tax / BPS),
        )
    }


def _price(
    quote: ToolQuote | USShadowObservation,
    rule: FeeSchedule,
    policy: ExecutionPolicy,
    buy: bool,
    multiplier: int,
) -> Decimal:
    reference = quote.ask if buy else quote.bid
    if reference is None:
        assert isinstance(quote, ToolQuote)
        reference = quote.open
    direction = 1 if buy else -1
    adjusted = reference * (1 + direction * policy.slippage_bps * multiplier / BPS)
    return _round(adjusted, rule.tick, ROUND_CEILING if buy else ROUND_FLOOR)


@dataclass
class Position:
    signal: ExecutionSignal
    quantity: int
    initial_quantity: int
    acquired_at: datetime
    sellable_session: int
    entry_price: Decimal
    entry_cost: Decimal
    risk: Decimal
    high_water: Decimal
    last_holding_session: int | None = None
    prior_highs: list[tuple[datetime, datetime, Decimal]] = field(default_factory=list)
    latest_exit_bar: datetime | None = None
    factor: Decimal = Decimal(1)
    dividends_per_original_share: Decimal = ZERO
    proceeds: Decimal = ZERO
    sell_turnover: Decimal = ZERO
    dividends: Decimal = ZERO
    stagnant: int = 0
    partial_done: bool = False
    last_exit: datetime | None = None
    exit_reason: str | None = None
    pending: tuple[str, int] | None = None
    pending_at: datetime | None = None
    complete_sessions: set[date] = field(default_factory=set)
    adjustments: list[tuple[datetime, Decimal, Decimal]] = field(default_factory=list)
    ranges: list[tuple[datetime, datetime, Decimal, Decimal]] = field(default_factory=list)
    matched_sales: list[dict] = field(default_factory=list)

    def observe_range(
        self, high: Decimal, low: Decimal, seen: datetime, *, anchor: datetime, through: datetime
    ):
        factor, dividends = next(
            ((f, d) for effective, f, d in reversed(self.adjustments) if effective <= anchor),
            (Decimal(1), ZERO),
        )
        upper = (high * factor + dividends) / self.entry_price - 1
        lower = 1 - (low * factor + dividends) / self.entry_price
        self.ranges.append((through, seen, upper, lower))

    def excursions(self, progress: Decimal, *, through: datetime | None = None) -> dict:
        peak = adverse = ZERO
        peak_at = adverse_at = progressed_at = None
        for end_at, seen, upper, lower in self.ranges:
            if through is not None and end_at > through:
                continue
            if upper > peak:
                peak, peak_at = upper, seen
            if lower > adverse:
                adverse, adverse_at = lower, seen
            if upper >= progress and (progressed_at is None or seen < progressed_at):
                progressed_at = seen
        return {
            "mfe": peak,
            "mfe_observable_at": peak_at,
            "mae": adverse,
            "mae_observable_at": adverse_at,
            "first_progress_seconds": (progressed_at - self.acquired_at).total_seconds()
            if progressed_at
            else None,
        }

    def result(self, progress: Decimal) -> dict:
        closed = self.quantity == 0
        entry_value = self.entry_price * self.initial_quantity
        gross_return = (self.sell_turnover + self.dividends - entry_value) / entry_value
        excursions = self.excursions(progress)
        matched = []
        for sale in self.matched_sales:
            observed = self.excursions(progress, through=sale["exit_at"])
            ratio = sale["gross_return"] / observed["mfe"] if observed["mfe"] else None
            matched.append({**sale, **observed, "capture_ratio": ratio})
        return {
            "signal_key": self.signal.key,
            "origin_digest": self.signal.origin_digest,
            "evidence_id": self.signal.evidence_id,
            "horizon": self.signal.horizon,
            "entry_at": self.acquired_at,
            "entry_price": self.entry_price,
            "quantity": self.initial_quantity,
            "open_quantity": self.quantity,
            "exit_at": self.last_exit,
            "exit_reason": self.exit_reason,
            "holding_seconds": (self.last_exit - self.acquired_at).total_seconds()
            if closed and self.last_exit
            else None,
            "entry_cost": self.entry_cost,
            "sell_proceeds": self.proceeds,
            "entitled_dividends": self.dividends,
            "turnover": entry_value + self.sell_turnover,
            "net_pnl": self.proceeds + self.dividends - self.entry_cost if closed else None,
            "gross_return": gross_return if closed else None,
            **excursions,
            "matched_sales": matched,
            "capture_ratio": gross_return / excursions["mfe"]
            if closed and excursions["mfe"]
            else None,
            "status": "CLOSED" if closed else "RIGHT_CENSORED",
        }


def _close_instruction(
    position: Position,
    quote: ToolQuote,
    policy: ExecutionPolicy,
    alternative: ExitPolicy,
    optimistic: bool,
    lot: int,
    *,
    count_stagnation: bool = True,
) -> tuple[tuple[str, int] | None, bool]:
    stop = position.entry_price * (1 - policy.stop_pct)
    if alternative == "TRAILING":
        prior_high = max(
            (
                high
                for end, seen, high in position.prior_highs
                if end <= quote.start_at and seen <= quote.start_at
            ),
            default=position.entry_price,
        )
        stop = max(stop, prior_high * (1 - policy.trailing_pct))
    target = position.entry_price * (1 + policy.target_pct)
    high = quote.high * position.factor + position.dividends_per_original_share
    low = quote.low * position.factor + position.dividends_per_original_share
    hit_stop, hit_target = low <= stop, high >= target
    ambiguous = hit_stop and hit_target
    if alternative == "TRAILING":
        position.prior_highs.append((quote.end_at, quote.observed_at, high))
    if count_stagnation:
        advanced = high >= position.high_water * (1 + policy.progress_pct)
        position.stagnant = 0 if advanced else position.stagnant + 1
        position.high_water = max(position.high_water, high)
    if hit_stop and (not ambiguous or not optimistic or position.partial_done):
        return ("AMBIGUOUS_STOP_FIRST" if ambiguous else "STOP", position.quantity), ambiguous
    if hit_target and alternative in ("FIXED", "PARTIAL") and not position.partial_done:
        if alternative == "PARTIAL":
            quantity = _lots(position.quantity * policy.partial_fraction, lot)
            return (("PARTIAL_TARGET", quantity) if quantity else None), ambiguous
        return ("AMBIGUOUS_TARGET_FIRST" if ambiguous else "TARGET", position.quantity), ambiguous
    if hit_stop:
        return ("AMBIGUOUS_STOP_FIRST" if ambiguous else "STOP", position.quantity), ambiguous
    if (
        count_stagnation
        and alternative == "STAGNATION"
        and position.stagnant >= policy.stagnant_sessions
    ):
        return ("STAGNATION", position.quantity), ambiguous
    return None, ambiguous


def replay_execution(
    archive: ToolArchive | USShadowArchive,
    rules: Sequence[FeeSchedule],
    policy: ExecutionPolicy,
    signals: Sequence[ExecutionSignal],
    *,
    alternative: ExitPolicy = "FIXED",
    optimistic: bool = False,
    target_first: bool = False,
    cost_multiplier: int = 1,
    execution_delay: int = 0,
    enforce_receipts: bool = False,
    hold_only: bool = False,
    fixed_entries: dict[str, tuple[str, int]] | None = None,
    session_opens: Sequence[tuple[date, datetime]] | None = None,
    shadow_tape: "ShadowTape | None" = None,
    shadow_proxy: bool = False,
) -> dict:
    """Process fills at witnessed openings and exit instructions on completed observations."""
    unique: dict[str, ExecutionSignal] = {}
    for signal in signals:
        if unique.setdefault(signal.key, signal) != signal:
            raise InputError(f"Conflicting repeat execution signal {signal.key}")
    priority = {name: i for i, name in enumerate(policy.allocation_priority)}
    signals = sorted(unique.values(), key=lambda s: (s.available_at, priority[s.horizon], s.key))
    delayed_buys, delayed_sells = Counter(), Counter()
    cash = policy.capital
    receivables = ZERO
    positions: dict[str, Position] = {}
    orders, ledger, nav, ambiguities = [], [], [], []
    intraday_marks = []
    states = {}
    shadow = isinstance(archive, USShadowArchive)
    if shadow != (shadow_tape is not None) or shadow_proxy and not shadow:
        raise InputError("A shadow archive requires its validated tape")
    quotes = archive.price_bars if shadow else archive.quotes
    if shadow_proxy and (archive.evidence == "RECEIVED" or archive.book_observations):
        raise InputError("OHLC proxies require a separate non-received, book-free archive")
    # Snapshot account quantities at the valuation close, separately from price receipt.
    events = []
    valuation_accounts = {}
    nav_schedule = dict(shadow_tape.nav_slots) if shadow_tape is not None else {}
    allowed = defaultdict(list)
    if shadow_proxy:
        for day, start, end, _ in shadow_tape.execution_windows:
            allowed[day].append((start, end))
    observed_nav = set()
    for quote in quotes:
        events.extend(
            [
                (quote.end_at, -1 if shadow else 3, quote.quote_id, quote),
                (quote.observed_at, 4, quote.quote_id, quote),
            ]
        )
        if shadow and quote.tradable and quote.end_at == nav_schedule.get(quote.session):
            observed_nav.add(quote.session)
        if (
            not shadow
            or shadow_proxy
            and any(start <= quote.start_at < end for start, end in allowed[quote.session])
        ):
            events.append((quote.start_at, 5 if shadow else 2, quote.quote_id, quote))
    if shadow_tape is not None:
        for day, close in shadow_tape.nav_slots:
            if day not in observed_nav and archive.capture_started_at <= close <= archive.cutoff:
                events.append((close, -1, f"no-mark:{day}", day))
        events.extend(
            (p.observation.observed_at, 5, p.observation.observation_id, p.observation)
            for p in shadow_tape.points
            if p.status == "OBSERVABLE_BOOK"
        )
    for action in archive.actions:
        if action.effective_at <= archive.cutoff:
            events.append((action.effective_at, 0, action.action_id, action))
        if action.pay_at and action.pay_at <= archive.cutoff:
            events.append((action.pay_at, 1, action.action_id, action))
    schedule = (
        shadow_tape.session_opens
        if shadow_tape is not None
        else (session_opens or [(q.session, q.start_at) for q in quotes])
    )
    index_by_session = {day: i for i, (day, _) in enumerate(schedule)}
    opening_times = [opened for _, opened in schedule]
    first_slot = {s.key: bisect_right(opening_times, s.available_at) for s in signals}
    if shadow_tape is not None:
        window_ends = [end for _, _, end, _ in shadow_tape.execution_windows]
        for signal in signals:
            index = bisect_right(window_ends, signal.available_at)
            first_slot[signal.key] = (
                index_by_session[shadow_tape.execution_windows[index][0]]
                if index < len(window_ends)
                else len(schedule)
            )
    active_rules = {}
    used_sessions = {quote.session for quote in quotes}
    if shadow_tape is not None:
        used_sessions.update(
            p.observation.session for p in shadow_tape.points if p.status == "OBSERVABLE_BOOK"
        )
    for day in used_sessions:
        valid = [rule for rule in rules if rule.effective_from <= day]
        if not valid:
            raise InputError(f"No execution rule effective for {day}")
        active_rules[day] = max(valid, key=lambda rule: rule.effective_from)
    if 2 * policy.slippage_bps >= BPS:
        raise InputError("doubled slippage must keep modeled bid prices positive")
    last_price, last_mark = None, None
    unpaid = defaultdict(lambda: ZERO)
    owned = set()
    latest_fill = None
    ready = []
    signal_cursor = 0
    ranges_by_session = defaultdict(dict)

    def nav_row(day, at, stamp, balances, price, *, quote_id=None):
        marked_cash, marked_receivables, marked_quantity = balances
        value = (
            marked_quantity * price if price is not None else ZERO if not marked_quantity else None
        )
        return {
            "session": day,
            "at": at,
            "mark_at": stamp,
            "cash": marked_cash,
            "market_value": value,
            "receivables": marked_receivables,
            "net_value": marked_cash + value + marked_receivables if value is not None else None,
            "quantity": marked_quantity,
            **(
                {
                    "status": "OBSERVED_MARK"
                    if price is not None
                    else "CASH_ONLY"
                    if not marked_quantity
                    else "PRICE_UNAVAILABLE",
                    "quote_id": quote_id,
                }
                if shadow
                else {}
            ),
        }

    def transact(now, quote, quote_id, rule, signal, side, quantity, price, reason):
        nonlocal cash, latest_fill
        fees = _fees(quantity * price, rule, side == "BUY", cost_multiplier)
        change = quantity * price
        cash_delta = (change if side == "SELL" else -change) - sum(fees.values())
        cash += cash_delta
        latest_fill = now
        ledger.append(
            {
                "fill_id": digest([signal.key, quote_id, side]),
                "at": now,
                "session": quote.session,
                "quote_id": quote_id,
                "rule": rule.version,
                "tool": archive.mapping.tool_symbol,
                "signal_key": signal.key,
                "side": side,
                "quantity": quantity,
                "price": price,
                "fees": fees,
                "cash_delta": cash_delta,
                "cash": cash,
                "reason": reason,
                "price_evidence": "OBSERVED_BOOK"
                if isinstance(quote, USShadowObservation)
                else (
                    "SHADOW_OHLC_PROXY"
                    if shadow
                    else "OPENING_BID_ASK"
                    if quote.bid
                    else "OPEN_PROXY"
                ),
                **(
                    {
                        "quote_source_at": quote.source_at,
                        "phase": quote.phase,
                        "quote_receipt_sha256": quote.response_sha256,
                        "venue": quote.ask_venue if side == "BUY" else quote.bid_venue,
                    }
                    if isinstance(quote, USShadowObservation)
                    else {}
                ),
            }
        )
        return cash_delta

    for now, event, identity, record in sorted(events, key=lambda item: item[:3]):
        if event in {-1, 3}:
            balances = (cash, receivables, sum(positions[key].quantity for key in owned))
            if isinstance(record, date):
                nav.append(
                    nav_row(record, archive.cutoff if balances[2] else now, now, balances, None)
                )
            else:
                valuation_accounts[identity] = balances
            continue
        if event == 0:
            for key in sorted(owned):
                position = positions[key]
                if record.kind == "SPLIT":
                    shares = position.quantity * record.amount
                    if shares != int(shares):
                        raise InputError(f"Split {identity} requires a fractional-share settlement")
                    original = position.quantity
                    position.quantity = int(shares)
                    position.factor *= record.amount
                    if position.pending:
                        reason, qty = position.pending
                        position.pending = reason, min(position.quantity, int(qty * record.amount))
                    ledger.append(
                        {
                            "at": now,
                            "action_id": identity,
                            "signal_key": key,
                            "side": "SPLIT",
                            "quantity_before": original,
                            "quantity": position.quantity,
                            "cash_delta": ZERO,
                            "cash": cash,
                        }
                    )
                else:
                    value = position.quantity * record.amount
                    receivables += value
                    unpaid[identity] += value
                    position.dividends += value
                    position.dividends_per_original_share += record.amount * position.factor
                    ledger.append(
                        {
                            "at": now,
                            "action_id": identity,
                            "signal_key": key,
                            "side": "DIVIDEND_ENTITLEMENT",
                            "receivable": value,
                            "cash_delta": ZERO,
                            "cash": cash,
                        }
                    )
                position.adjustments.append(
                    (now, position.factor, position.dividends_per_original_share)
                )
            if record.kind == "SPLIT" and last_price is not None:
                last_price /= record.amount
            if record.kind == "DIVIDEND" and last_price is not None:
                last_price = max(ZERO, last_price - record.amount)
            continue
        if event == 1:
            value = unpaid.pop(identity, ZERO)
            cash += value
            receivables -= value
            ledger.append(
                {
                    "at": now,
                    "action_id": identity,
                    "side": "DIVIDEND_PAYMENT",
                    "cash_delta": value,
                    "cash": cash,
                }
            )
            continue
        quote = record
        rule = active_rules[quote.session]
        session_index = index_by_session[quote.session]
        if event == 4:
            if shadow and alternative == "STAGNATION" and quote.tradable:
                ranges_by_session[quote.session][(quote.start_at, quote.end_at)] = quote.high
            for key, position in positions.items():
                if (
                    not quote.tradable
                    or (position.signal.label_by and now > position.signal.label_by)
                    or quote.start_at < position.acquired_at
                    or (key not in owned and position.last_exit < quote.end_at)
                ):
                    continue
                position.observe_range(
                    quote.high, quote.low, now, anchor=quote.start_at, through=quote.end_at
                )
                if (
                    hold_only
                    or key not in owned
                    or (position.adjustments and position.adjustments[-1][0] > quote.start_at)
                ):
                    continue
                if (
                    alternative == "STAGNATION"
                    and position.latest_exit_bar is not None
                    and quote.end_at < position.latest_exit_bar
                ):
                    continue
                position.latest_exit_bar = max(
                    quote.end_at, position.latest_exit_bar or quote.end_at
                )
                instruction, ambiguous = _close_instruction(
                    position,
                    quote,
                    policy,
                    alternative,
                    target_first,
                    rule.lot,
                    count_stagnation=not shadow,
                )
                if shadow and alternative == "STAGNATION" and not instruction:
                    observed = ranges_by_session[quote.session]
                    needed = [
                        slot
                        for slot in shadow_tape.price_intervals[quote.session]
                        if slot[0] >= position.acquired_at
                    ]
                    if (
                        needed
                        and quote.session not in position.complete_sessions
                        and all(slot in observed for slot in needed)
                    ):
                        most_recent = max(position.complete_sessions, default=date.min)
                        position.complete_sessions.add(quote.session)
                        if quote.session > most_recent:
                            high = max(
                                observed[slot] * factor + dividend
                                for slot in needed
                                for factor, dividend in [
                                    next(
                                        (
                                            (f, d)
                                            for at, f, d in reversed(position.adjustments)
                                            if at <= slot[0]
                                        ),
                                        (Decimal(1), ZERO),
                                    )
                                ]
                            )
                            progressed = high >= position.high_water * (1 + policy.progress_pct)
                            position.stagnant = 0 if progressed else position.stagnant + 1
                            position.high_water = max(position.high_water, high)
                            if position.stagnant >= policy.stagnant_sessions:
                                instruction = ("STAGNATION", position.quantity)
                if ambiguous:
                    ambiguities.append(
                        {"signal_key": key, "quote_id": identity, "observed_at": now}
                    )
                if instruction and (
                    position.pending is None
                    or (
                        position.pending[0] == "PARTIAL_TARGET"
                        and instruction[0] != "PARTIAL_TARGET"
                    )
                ):
                    position.pending = instruction
                    position.pending_at = now
            if (not shadow or quote.tradable) and (last_mark is None or quote.end_at > last_mark):
                last_price, last_mark = quote.close, quote.end_at
                for action in sorted(archive.actions, key=lambda row: row.effective_at):
                    if (
                        quote.end_at < action.effective_at
                        or shadow
                        and quote.end_at == action.effective_at
                    ) and action.effective_at <= now:
                        if action.kind == "SPLIT":
                            last_price /= action.amount
                        else:
                            last_price = max(ZERO, last_price - action.amount)
            balances = valuation_accounts.pop(identity)
            if not shadow or quote.tradable:
                row = nav_row(
                    quote.session, now, quote.end_at, balances, quote.close, quote_id=identity
                )
                if not shadow or quote.end_at == nav_schedule.get(quote.session):
                    nav.append(row)
                else:
                    intraday_marks.append(row)
            continue

        book_point = isinstance(quote, USShadowObservation)
        source_at = quote.source_at if book_point else quote.start_at
        lower, upper = (None, None) if book_point else (quote.lower_limit, quote.upper_limit)
        if book_point:
            receipt_ok = executable = True
            buy_capacity = _lots(quote.ask_size * policy.max_open_participation, rule.lot)
            sell_capacity = _lots(quote.bid_size * policy.max_open_participation, rule.lot)
        elif shadow_proxy:
            receipt_ok = True
            executable = quote.tradable
            buy_capacity = sell_capacity = _lots(policy.quantity, rule.lot)
        else:
            receipt_ok = quote.opening_observed_at == now or (
                quote.opening_observed_at is None and not enforce_receipts
            )
            executable = quote.tradable and receipt_ok and (quote.bid is not None or optimistic)
            buy_capacity = sell_capacity = _lots(
                (quote.opening_volume or 0) * policy.max_open_participation,
                rule.lot,
            )
            if quote.opening_volume is None and optimistic and not enforce_receipts:
                buy_capacity = sell_capacity = policy.quantity
        for key in sorted(owned):
            position = positions[key]
            signal = position.signal
            if signal.label_by and now > signal.label_by:
                continue
            forced = (
                "INDEX_EXIT"
                if signal.cancel_at and signal.cancel_at < now
                else "HOLDING_DEADLINE"
                if (
                    session_index > position.last_holding_session
                    if position.last_holding_session is not None
                    else signal.due_at < now
                )
                else None
            )
            instruction = (forced, position.quantity) if forced else position.pending
            if not instruction:
                continue
            if shadow:
                # A delayed book event does not attest liquidity after the instruction.
                known = (
                    signal.cancel_at
                    if forced == "INDEX_EXIT"
                    else signal.due_at
                    if forced and position.last_holding_session is None
                    else position.pending_at
                    if not forced
                    else None
                )
                if source_at <= position.acquired_at or known is not None and source_at <= known:
                    continue
            reason, requested = instruction
            price = (
                ZERO
                if book_point and quote.bid is None
                else _price(quote, rule, policy, False, cost_multiplier)
            )
            # A complete liquidation can sell the odd lot created by a split.
            quantity = (
                position.quantity
                if requested >= position.quantity and sell_capacity >= position.quantity
                else _lots(min(requested, position.quantity, sell_capacity), rule.lot)
            )
            if (
                not executable
                or price <= 0
                or (lower and price < lower)
                or (upper and price > upper)
                or session_index < position.sellable_session
                or not quantity
                or quantity * price
                < sum(_fees(quantity * price, rule, False, cost_multiplier).values())
            ):
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "SELL",
                        "status": "DEFERRED",
                        "reason": reason,
                    }
                )
                continue
            delay_key = (key, reason)
            if delayed_sells[delay_key] < execution_delay:
                delayed_sells[delay_key] += 1
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "SELL",
                        "status": "DELAY_STRESS",
                        "reason": reason,
                    }
                )
                continue
            position.observe_range(price, price, now, anchor=now, through=now)
            net_sale = transact(now, quote, identity, rule, signal, "SELL", quantity, price, reason)
            equivalent = quantity / position.factor
            original_value = equivalent * position.entry_price
            allocated_cost = position.entry_cost * equivalent / position.initial_quantity
            sale_value = quantity * price
            entitled = equivalent * position.dividends_per_original_share
            position.matched_sales.append(
                {
                    "exit_at": now,
                    "sell_fill_id": ledger[-1]["fill_id"],
                    "quantity": quantity,
                    "reason": reason,
                    "entry_cost": allocated_cost,
                    "entitled_dividends": entitled,
                    "net_pnl": net_sale + entitled - allocated_cost,
                    "gross_return": (sale_value + entitled - original_value) / original_value,
                }
            )
            position.proceeds += net_sale
            position.sell_turnover += sale_value
            position.quantity -= quantity
            available_risk = position.risk * position.quantity / (position.quantity + quantity)
            position.risk = available_risk
            position.last_exit, position.exit_reason = now, reason
            sell_capacity -= quantity
            if not shadow:
                buy_capacity = sell_capacity
            if reason == "PARTIAL_TARGET" and quantity == requested:
                position.partial_done, position.pending = True, None
            else:
                position.pending = (reason, min(position.quantity, requested - quantity))
                position.pending_at = now
            if not position.quantity:
                owned.remove(key)

        if shadow:
            while signal_cursor < len(signals) and signals[signal_cursor].available_at < now:
                ready.append(signals[signal_cursor])
                signal_cursor += 1
            ready = [s for s in ready if s.key not in states]
        eligible = sorted(
            (
                s
                for s in (ready if shadow else signals)
                if s.key not in states and s.available_at < now
            ),
            key=lambda s: (priority[s.horizon], s.available_at, s.key),
        )
        for signal in eligible:
            key = signal.key
            entry_boundary = (
                signal.label_by if signal.holding_sessions is not None else signal.due_at
            )
            if (entry_boundary and entry_boundary <= now) or (
                signal.cancel_at and signal.cancel_at <= now
            ):
                states[key] = (
                    "INDEX_EXIT_BEFORE_ENTRY"
                    if signal.cancel_at and signal.cancel_at <= now
                    else "NO_ENTRY_BEFORE_DEADLINE"
                )
                continue
            if session_index - first_slot[key] >= policy.entry_sessions + (
                0 if shadow else execution_delay
            ):
                states[key] = "ENTRY_WINDOW_EXPIRED"
                continue
            if shadow and (source_at <= signal.available_at or session_index < first_slot[key]):
                continue
            if fixed_entries is not None and (
                key not in fixed_entries or identity != fixed_entries[key][0]
            ):
                continue
            if not executable:
                status = (
                    "NO_OPENING_EVIDENCE"
                    if not receipt_ok or (quote.bid is None and not optimistic)
                    else "HALTED"
                )
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "BUY",
                        "status": status,
                    }
                )
                continue
            if shadow and not buy_capacity:
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "BUY",
                        "status": "NO_VOLUME",
                    }
                )
                continue
            price = _price(quote, rule, policy, True, cost_multiplier)
            exceeds_chase = price > policy.max_entry_price
            chase_reason = "TOOL_CHASE_LIMIT" if shadow else "ETF_CHASE_LIMIT"
            if exceeds_chase:
                states[key] = chase_reason
            if (
                exceeds_chase
                or price <= 0
                or (lower and price < lower)
                or (upper and price > upper)
            ):
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "BUY",
                        "status": chase_reason if exceeds_chase else "PRICE_LIMIT",
                    }
                )
                continue
            requested = fixed_entries[key][1] if fixed_entries is not None else policy.quantity
            remaining_risk = policy.risk_budget - sum(positions[k].risk for k in owned)
            high, low = _lots(min(requested, buy_capacity), rule.lot) // rule.lot, 0
            risk_per_share = price * policy.stop_pct
            exit_price = max(rule.tick, price * (1 - policy.stop_pct))
            while low < high:
                lots = (low + high + 1) // 2
                size = lots * rule.lot
                purchase = size * price
                commission = sum(_fees(purchase, rule, True, cost_multiplier).values())
                exit_fees = sum(_fees(size * exit_price, rule, False, cost_multiplier).values())
                if (
                    purchase + commission <= cash
                    and size * risk_per_share + commission + exit_fees <= remaining_risk
                ):
                    low = lots
                else:
                    high = lots - 1
            quantity = low * rule.lot
            if fixed_entries is not None and quantity != requested:
                states[key] = "PAIRED_ENTRY_UNAVAILABLE"
                continue
            if not quantity:
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "BUY",
                        "status": "NO_VOLUME" if not buy_capacity else "CASH_OR_RISK_LIMIT",
                    }
                )
                continue
            if delayed_buys[key] < execution_delay:
                delayed_buys[key] += 1
                orders.append(
                    {
                        "signal_key": key,
                        "at": now,
                        "quote_id": identity,
                        "side": "BUY",
                        "status": "DELAY_STRESS",
                    }
                )
                continue
            cost = -transact(
                now,
                quote,
                identity,
                rule,
                signal,
                "BUY",
                quantity,
                price,
                "SIGNAL_ACTIVATION" if shadow else "INDEX_ACTIVATION",
            )
            risk = (
                quantity * risk_per_share
                + cost
                - quantity * price
                + sum(_fees(quantity * exit_price, rule, False, cost_multiplier).values())
            )
            positions[key] = Position(
                signal,
                quantity,
                quantity,
                now,
                session_index + rule.sell_lag_sessions,
                price,
                cost,
                risk,
                price,
                last_holding_session=(
                    session_index + signal.holding_sessions - 1
                    if signal.holding_sessions is not None
                    else None
                ),
            )
            owned.add(key)
            states[key] = "FILLED" if requested == quantity else "PARTIALLY_FILLED"
            buy_capacity -= quantity
    # Apply already received payments after the final mark without relabeling their receipt date.
    quantity = sum(positions[key].quantity for key in owned)
    market_value = (
        None
        if shadow and quantity and (last_mark is None or latest_fill > last_mark)
        else quantity * last_price
        if quantity
        else ZERO
    )
    return {
        "policy": alternative,
        "opening_model": (
            "SHADOW_OHLC_PROXY"
            if shadow_proxy
            else "OBSERVED_BOOK"
            if shadow
            else "OPEN_PROXY_WHEN_MISSING"
            if optimistic
            else "BID_ASK_ONLY"
        ),
        "same_bar_model": "TARGET_FIRST" if target_first else "STOP_FIRST",
        "orders": orders,
        "fills_and_actions": ledger,
        "trade_paths": [position.result(policy.progress_pct) for position in positions.values()],
        "signal_status": [
            {
                "signal_key": s.key,
                "origin_digest": s.origin_digest,
                "status": states.get(
                    s.key,
                    "PAIR_NOT_SELECTED"
                    if fixed_entries is not None and s.key not in fixed_entries
                    else "RIGHT_CENSORED"
                    if archive.cutoff < s.due_at
                    else "UNFILLED",
                ),
            }
            for s in signals
        ],
        "same_bar_conflicts": ambiguities,
        "nav": sorted(nav, key=lambda row: row["session"]),
        **(
            {
                "intraday_marks": sorted(intraday_marks, key=lambda row: row["mark_at"]),
                "book_admission": dict(Counter(point.status for point in shadow_tape.points)),
            }
            if shadow
            else {}
        ),
        "final": {
            "cash": cash,
            "market_value": market_value,
            "receivables": receivables,
            "net_value": cash + market_value + receivables if market_value is not None else None,
            "quantity": quantity,
            **({"mark_at": last_mark if market_value is not None else None} if shadow else {}),
        },
    }


def matched_entries(book: dict) -> dict[str, tuple[str, int]]:
    return {
        row["signal_key"]: (row["quote_id"], row["quantity"])
        for row in book["fills_and_actions"]
        if row["side"] == "BUY"
    }
