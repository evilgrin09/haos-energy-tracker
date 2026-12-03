"""High level evaluations on top of the calculation core."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .calc import (
    DEFAULT_BILLING_DAY,
    DEFAULT_BILLING_MONTH,
    aggregate,
    bill_provider,
    bill_result,
    billing_forecast,
    billing_period_for,
    billing_periods,
    bills_summary,
    combined_plausibility,
    compare_bill,
    find_tariff,
    meter_units_differ,
    parse_date,
    period_index,
    period_label,
    suggest_bill_kind,
    summarize,
)
from .costs import calendar_years, meter_cost_history, sum_years
from .store import TrackerError, TrackerStore

MIN_GOOD_DAYS = 90


def _range_summary(store: TrackerStore, meter_id: str, start: date, end: date, today: date) -> dict[str, Any]:
    model = store.model(meter_id)
    buckets = aggregate(model, start, end, "year", today, store.tariffs(meter_id))
    summary = summarize(buckets)
    summary["start"] = start.isoformat()
    summary["end"] = end.isoformat()
    return summary


def data_quality(store: TrackerStore, meter_id: str) -> str:
    """Rate how reliable the calculations for a meter are."""
    model = store.model(meter_id)
    if not model.intervals:
        return "none"
    if model.measured_days < MIN_GOOD_DAYS:
        return "low"
    return "good"


def meter_overview(store: TrackerStore, meter_id: str, today: date) -> dict[str, Any]:
    """Return key figures of a meter."""
    meter = store.meters[meter_id]
    model = store.model(meter_id)
    readings = store.meter_readings(meter_id)
    month_start = today.replace(day=1)
    next_month = (month_start + timedelta(days=32)).replace(day=1)
    prev_month_start = (month_start - timedelta(days=1)).replace(day=1)
    year_start = today.replace(month=1, day=1)
    year_end = today.replace(month=12, day=31)
    prev_year_start = year_start.replace(year=today.year - 1)

    result: dict[str, Any] = {
        "meter": meter,
        "last_reading": readings[-1] if readings else None,
        "readings_count": len(readings),
        "measured_days": model.measured_days,
        "annual_rate": model.annual_rate,
        "measured_annual_rate": model.measured_annual_rate,
        "average_daily": model.average_daily,
        "fallback_annual": model.fallback_annual,
        "quality": data_quality(store, meter_id),
        "month_to_date": _range_summary(store, meter_id, month_start, today, today),
        "month_forecast": _range_summary(store, meter_id, month_start, next_month - timedelta(days=1), today),
        "previous_month": _range_summary(
            store, meter_id, prev_month_start, month_start - timedelta(days=1), today
        ),
        "year_to_date": _range_summary(store, meter_id, year_start, today, today),
        "year_forecast": _range_summary(store, meter_id, year_start, year_end, today),
        "previous_year": _range_summary(
            store, meter_id, prev_year_start, year_start - timedelta(days=1), today
        ),
        "contract": store.active_contract(meter_id, today),
        "billing": None,
        "last_bill": None,
    }
    tariffs = store.tariffs(meter_id)
    if tariffs:
        day, month = billing_date_of(meter)
        result["billing"] = billing_forecast(
            model, tariffs, billing_period_for(today, day, month), today, month
        )
    if years := bill_years(store, meter_id, today):
        # the last finished billing year with bills (sum of all its bills)
        finished = [y for y in years if parse_date(y["end"]) < today]
        result["last_bill"] = (finished or years)[-1]
    return result


def billing_date_of(meter: dict[str, Any]) -> tuple[int, int]:
    """Billing date (day, month) of a meter."""
    return (
        int(meter.get("billing_day") or DEFAULT_BILLING_DAY),
        int(meter.get("billing_month") or DEFAULT_BILLING_MONTH),
    )


def meter_periods(store: TrackerStore, meter_id: str, today: date) -> list[tuple[date, date]]:
    """Billing periods of a meter: from the first data up to the current period."""
    day, month = billing_date_of(store.meters[meter_id])
    starts = [today]
    readings = store.meter_readings(meter_id)
    if readings:
        # the first reading only marks the start of the measurement
        starts.append(parse_date(readings[0]["date"]) + timedelta(days=1))
    starts.extend(parse_date(c["start_date"]) for c in store.meter_contracts(meter_id))
    starts.extend(parse_date(b["start_date"]) for b in store.meter_bills(meter_id))
    ends = [today] + [parse_date(b["end_date"]) for b in store.meter_bills(meter_id)]
    return billing_periods(min(starts), max(ends), day, month)


def tariff_gaps(store: TrackerStore, meter_id: str, today: date) -> dict[str, Any]:
    """Days without tariff: gaps between contracts and the time before the first one."""
    contracts = store.meter_contracts(meter_id)
    readings = store.meter_readings(meter_id)
    result: dict[str, Any] = {"gaps": [], "before": None, "after": None}
    if not contracts:
        return result
    tariffs = store.tariffs(meter_id)
    first = min(t.start for t in tariffs)
    open_end = any(t.end is None for t in tariffs)
    last = None if open_end else max(t.end for t in tariffs if t.end)
    # gaps between the first and the last contract
    gap_start = None
    end = last or max(t.start for t in tariffs)
    day = first
    while day <= end:
        if find_tariff(tariffs, day) is None:
            gap_start = gap_start or day
        elif gap_start:
            result["gaps"].append(
                {"start": gap_start.isoformat(), "end": (day - timedelta(days=1)).isoformat()}
            )
            gap_start = None
        day += timedelta(days=1)
    if readings:
        data_start = parse_date(readings[0]["date"]) + timedelta(days=1)
        if data_start < first:
            result["before"] = {
                "start": data_start.isoformat(),
                "end": (first - timedelta(days=1)).isoformat(),
            }
    if last is not None and last < today:
        result["after"] = {"start": (last + timedelta(days=1)).isoformat(), "end": None}
    return result


def units_differ(store: TrackerStore, meter_id: str) -> bool:
    """True if meter and billing unit of a meter differ (gas: m³ / kWh)."""
    return meter_units_differ(store.meters[meter_id], store.tariffs(meter_id))


def bill_details(
    store: TrackerStore,
    bill: dict[str, Any],
    today: date,
    bills: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A bill together with the own calculation of its period.

    ``bills``: all bills of the meter (default: the stored ones), used for
    the suggested kind of the bill.
    """
    meter_id = bill["meter_id"]
    day, month = billing_date_of(store.meters[meter_id])
    tariffs = store.tariffs(meter_id)
    start = parse_date(bill["start_date"])
    end = parse_date(bill["end_date"])
    year_start, year_end = billing_period_for(end, day, month)
    own = billing_forecast(store.model(meter_id), tariffs, (start, end), today, month)
    suggested = suggest_bill_kind(bill, store.meter_bills(meter_id) if bills is None else bills, tariffs)
    provider, derived = bill_provider(bill, tariffs)
    return {
        "bill": bill,
        "label": period_label(start, end),
        # billing year the bill belongs to (by its end date)
        "year_label": period_label(year_start, year_end),
        "year_start": year_start.isoformat(),
        "year_end": year_end.isoformat(),
        "kind": bill.get("kind") or suggested,
        "kind_suggested": suggested,
        # supplier entered at the bill or derived from the contract (provider_derived)
        "provider": provider,
        "provider_derived": derived,
        "result": bill_result(bill),
        "own": own,
        "comparison": compare_bill(bill, own, tariffs, units_differ(store, meter_id)),
    }


def bill_years(
    store: TrackerStore,
    meter_id: str,
    today: date,
    bills: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Bills of a meter grouped by billing year (end date in the year).

    Per year: the bills, their sums (like the cost history), the comparison
    of the sums with the own calculation from the first start to the last
    end, and the combined plausibility.  If single bills of a year deviate
    but all bills together fit the own readings (e.g. change of supplier with
    an estimated end reading), the single warnings are replaced by a neutral
    hint ``plausibility.combined``.
    """
    if bills is None:
        bills = store.meter_bills(meter_id)
    bills = sorted(bills, key=lambda b: (b["end_date"], b["start_date"]))
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for bill in bills:
        details = bill_details(store, bill, today, bills)
        groups.setdefault((details["year_start"], details["year_end"]), []).append(details)
    return [
        _bill_year(store, meter_id, start, end, items, today)
        for (start, end), items in sorted(groups.items())
    ]


def _bill_year(
    store: TrackerStore,
    meter_id: str,
    year_start: str,
    year_end: str,
    items: list[dict[str, Any]],
    today: date,
) -> dict[str, Any]:
    _day, month = billing_date_of(store.meters[meter_id])
    tariffs = store.tariffs(meter_id)
    bills = [d["bill"] for d in items]
    start = min(parse_date(b["start_date"]) for b in bills)
    end = max(parse_date(b["end_date"]) for b in bills)
    own = billing_forecast(store.model(meter_id), tariffs, (start, end), today, month)
    checks = [d["comparison"]["plausibility"] for d in items]
    values = [c["bill"] for c in checks]
    combined = None
    if len(items) > 1 and not any(c["reason"] == "unit_mismatch" for c in checks):
        combined = combined_plausibility(values, own)
    if combined and combined["plausible"]:
        for details, check in zip(items, checks, strict=True):
            if check["warning"]:
                check["warning"] = False
                check["combined"] = {
                    **combined,
                    "with": [d["bill"]["id"] for d in items if d is not details],
                }
    summary = bills_summary(bills)
    total = {
        "consumption": sum(values) if values and all(v is not None for v in values) else None,
        "consumption_unit": "meter",
        "total_cost": None if summary["cost_incomplete"] else summary["total_cost"],
        "advances_paid": None if summary["advances_incomplete"] else summary["advances_paid"],
        "balance": None if summary["result_incomplete"] else summary["result"],
    }
    comparison = compare_bill(total, own, tariffs, units_differ(store, meter_id))
    if total["balance"] is None:
        comparison["balance"] = None
    comparison["plausibility"] = combined
    first = parse_date(year_start)
    last = parse_date(year_end)
    return {
        "start": year_start,
        "end": year_end,
        "label": period_label(first, last),
        "bills_start": start.isoformat(),
        "bills_end": end.isoformat(),
        "bills": items,
        "providers": _unique(d["provider"] for d in items),
        "summary": summary,
        "result": summary["result"],
        "own": own,
        "comparison": comparison,
    }


def _unique(names: Any) -> list[str]:
    """Names without duplicates (case-insensitive), in order, without empty ones."""
    seen: set[str] = set()
    result = []
    for name in names:
        if name and name.lower() not in seen:
            seen.add(name.lower())
            result.append(name)
    return result


def bill_info(bill: dict[str, Any], bills: list[dict[str, Any]], tariffs: list[Any]) -> dict[str, Any]:
    """Short description of a bill: period, kind and supplier (for lists and tooltips)."""
    provider, derived = bill_provider(bill, tariffs)
    return {
        "id": bill["id"],
        "start": bill["start_date"],
        "end": bill["end_date"],
        "kind": bill.get("kind") or suggest_bill_kind(bill, bills, tariffs),
        "provider": provider,
        "provider_derived": derived,
    }


def meter_billing(
    store: TrackerStore, meter_id: str, today: date, index: int | None = None
) -> dict[str, Any]:
    """Billing periods of a meter and the calculation of one of them."""
    if meter_id not in store.meters:
        raise TrackerError("not_found", f"Meter {meter_id} not found")
    _day, month = billing_date_of(store.meters[meter_id])
    periods = meter_periods(store, meter_id, today)
    current = period_index(periods, today)
    if index is None or not 0 <= index < len(periods):
        index = current
    years = {(y["start"], y["end"]): y for y in bill_years(store, meter_id, today)}

    def year_for(period: tuple[date, date]) -> dict[str, Any] | None:
        return years.get((period[0].isoformat(), period[1].isoformat()))

    selected = periods[index]
    year = year_for(selected)
    return {
        "meter_id": meter_id,
        "periods": [
            {
                "index": i,
                "start": s.isoformat(),
                "end": e.isoformat(),
                "label": period_label(s, e),
                "bill_id": (y["bills"][-1]["bill"]["id"] if (y := year_for((s, e))) else None),
                "bill_count": len(y["bills"]) if y else 0,
            }
            for i, (s, e) in enumerate(periods)
        ],
        "current_index": current,
        "selected_index": index,
        "selected": billing_forecast(store.model(meter_id), store.tariffs(meter_id), selected, today, month),
        # all bills of the selected billing year with their sums
        "year": year,
        # last bill of the selected year (compatibility)
        "bill": year["bills"][-1] if year else None,
        "bills": [d for y in reversed(list(years.values())) for d in reversed(y["bills"])],
        "tariff_gaps": tariff_gaps(store, meter_id, today),
    }


def check_bill(store: TrackerStore, data: dict[str, Any], today: date) -> dict[str, Any]:
    """Plausibility of a bill that is not saved yet (form), together with the other bills."""
    meter_id = data["meter_id"]
    if meter_id not in store.meters:
        raise TrackerError("not_found", f"Meter {meter_id} not found")
    bill_id = data.get("bill_id") or "__check__"
    bill = {**store.bills.get(bill_id, {}), **data, "id": bill_id}
    bill.pop("bill_id", None)
    bills = [b for b in store.meter_bills(meter_id) if b["id"] != bill_id] + [bill]
    for year in bill_years(store, meter_id, today, bills):
        for details in year["bills"]:
            if details["bill"]["id"] == bill_id:
                return {
                    "plausibility": details["comparison"]["plausibility"],
                    "kind_suggested": details["kind_suggested"],
                    "year_label": details["year_label"],
                    "provider": details["provider"],
                    "provider_derived": details["provider_derived"],
                }
    raise TrackerError("not_found", "Bill not found")  # pragma: no cover


def overview(store: TrackerStore, today: date) -> list[dict[str, Any]]:
    """Return the overview for all meters."""
    return [
        meter_overview(store, meter_id, today)
        for meter_id in sorted(store.meters, key=lambda m: str(store.meters[m].get("name", "")).lower())
    ]


def statistics(
    store: TrackerStore,
    meter_id: str,
    start: date,
    end: date,
    granularity: str,
    today: date,
    compare_start: date | None = None,
    compare_end: date | None = None,
) -> dict[str, Any]:
    """Return aggregated consumption, optionally with a comparison range."""
    if meter_id not in store.meters:
        raise TrackerError("not_found", f"Meter {meter_id} not found")
    if end < start:
        raise TrackerError("invalid_dates", "End date is before start date")
    if (end - start).days > 366 * 30:
        raise TrackerError("range_too_large", "Range is too large")
    model = store.model(meter_id)
    tariffs = store.tariffs(meter_id)
    buckets = aggregate(model, start, end, granularity, today, tariffs)
    result: dict[str, Any] = {
        "meter_id": meter_id,
        "granularity": granularity,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "buckets": buckets,
        "summary": summarize(buckets),
        "average_daily": model.average_daily,
        "first_reading": model.first_day.isoformat() if model.first_day else None,
        "last_reading": model.last_day.isoformat() if model.last_day else None,
        "compare": None,
    }
    if compare_start and compare_end:
        if compare_end < compare_start:
            raise TrackerError("invalid_dates", "End date is before start date")
        compare_buckets = aggregate(model, compare_start, compare_end, granularity, today, tariffs)
        result["compare"] = {
            "start": compare_start.isoformat(),
            "end": compare_end.isoformat(),
            "buckets": compare_buckets,
            "summary": summarize(compare_buckets),
        }
    return result


def cost_history(
    store: TrackerStore, today: date, meter_id: str | None = None, mode: str = "calendar"
) -> dict[str, Any]:
    """Cost development over the years per meter and (without meter) in total."""
    if meter_id is not None and meter_id not in store.meters:
        raise TrackerError("not_found", f"Meter {meter_id} not found")
    meter_ids = (
        [meter_id]
        if meter_id
        else sorted(store.meters, key=lambda m: str(store.meters[m].get("name", "")).lower())
    )
    meters = []
    for mid in meter_ids:
        meter = store.meters[mid]
        _day, month = billing_date_of(meter)
        billing_periods_ = meter_periods(store, mid, today)
        periods = billing_periods_ if mode == "billing" else calendar_years(billing_periods_[0][0], today)
        # do not show years before any data
        first_data = _first_data_day(store, mid)
        if first_data is not None:
            periods = [p for p in periods if p[1] >= first_data] or periods[-1:]
        years = meter_cost_history(
            store.model(mid),
            store.tariffs(mid),
            store.meter_bills(mid),
            periods,
            today,
            str(meter.get("unit") or ""),
            month,
            mode,
            units_differ(store, mid),
        )
        bills = store.meter_bills(mid)
        tariffs = store.tariffs(mid)
        for year in years:
            first, last = parse_date(year["start"]), parse_date(year["end"])
            ids = set(year.get("bill_ids") or [])
            year["bills"] = [
                bill_info(b, bills, tariffs)
                for b in bills
                if b["id"] in ids or first <= parse_date(b["end_date"]) <= last
            ]
        meters.append(
            {
                "meter_id": mid,
                "name": meter.get("name"),
                "type": meter.get("type"),
                "unit": meter.get("unit"),
                "years": years,
            }
        )
    return {
        "mode": mode,
        "today": today.isoformat(),
        "meters": meters,
        "total": sum_years([(m["name"], m["years"]) for m in meters]) if meter_id is None else None,
    }


def _first_data_day(store: TrackerStore, meter_id: str) -> date | None:
    """First day with data: day after the first reading or start of the first bill."""
    days = []
    readings = store.meter_readings(meter_id)
    if readings:
        days.append(parse_date(readings[0]["date"]) + timedelta(days=1))
    days.extend(parse_date(b["start_date"]) for b in store.meter_bills(meter_id))
    days.extend(parse_date(c["start_date"]) for c in store.meter_contracts(meter_id))
    return min(days) if days else None
