"""The Usage Viewer report PDF: ReportData → HTML template → PDF (AI4IDS-3278).

1. report_context() turns ReportData into the template's data contract:
   pre-formatted strings, plus *_width numbers (0–100) for bar widths.
   Empty values arrive already worded (see formatting): "0", "—" or
   "Not available".
2. render_report_html() renders app/templates/reports/usage_report.html
   with Jinja (autoescaped, so an institution named "<b>…" stays text).
3. render_report_pdf() converts that HTML to one A4 page with WeasyPrint.

The template owns the design and can be restyled without touching this
file, as long as it keeps to the context keys below.

WeasyPrint needs Pango at runtime (see the service Dockerfile). Its URL
fetcher is limited to data: URIs, so rendering never reads local files or
calls out to the network, whatever the template contains.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from app.core.config import settings
from app.services.usage_report import collector, formatting as fmt
from app.services.usage_report.collector import ReportData
from app.utils.usage_period import IST

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates" / "reports"
_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(default=True, default_for_string=True),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)

TEMPLATE = "usage_report.html"
MAX_TASK_ROWS = 8
NO_MODEL_TRAFFIC = "No model traffic in this period"
NO_INSTITUTION_TRAFFIC = "No institution traffic in this period"
NO_SPEND = "No spend in this period"
NOT_PER_DAY = "Not calculated for periods under a day"
NO_USAGE_RECORDED = "Usage not recorded for this period"
# A stacked-bar segment narrower than this (% of the bar) has no room for its
# count; the legend still gives it.
MIN_LABELLED_SEGMENT = 8.0


def _width(value: Optional[float], peak: Optional[float] = 100.0) -> float:
    """A bar's % of its track, clamped to 0–100."""
    if value is None or not peak:
        return 0.0
    return round(max(0.0, min(100.0, value / peak * 100)), 1)


def _share_of(part: Optional[float], whole: Optional[float]) -> str:
    """part as a % of whole: "Not available" when either is unknown, "—" when
    whole is 0 (nothing to divide by)."""
    if part is None or whole is None:
        return fmt.NA
    return fmt.share(part / whole * 100 if whole else None)


def _active_share(active: Optional[int], total: Optional[int]) -> str:
    """"42% active", "Active: —" (none registered) or "Active: Not available"."""
    share = _share_of(active, total)
    return f"{share} active" if share.endswith("%") else f"Active: {share}"


def _segments(parts: list[tuple[int, str, str]]) -> tuple[list[dict], list[dict]]:
    """(bar segments, legend items) for a stacked bar of (count, css, label)
    parts. Every part is in the legend, zeros too; only non-zero parts get a
    segment, sized by its share of the total."""
    total = sum(n for n, _, _ in parts)
    segments = []
    for n, css, _ in parts:
        if total and n > 0:
            width = _width(n, total)
            segments.append({"count": fmt.count(n) if width >= MIN_LABELLED_SEGMENT else "",
                             "css": css, "width": width})
    legend = [{"css": css, "text": f"{fmt.count(n)} {label}"} for n, css, label in parts]
    return segments, legend


def _card(label: str, value: str, note: str = "", unit: str = "") -> dict:
    """A KPI card. ``unit`` follows the value ("/day") unless it is missing;
    a Lakh/Crore suffix joins it, set smaller, so the amount fits the card."""
    muted = value in (fmt.NA, fmt.NO_RATE)
    if muted:
        unit = ""
    for suffix in (" L", " Cr"):
        if value.endswith(suffix):
            value, unit = value[:-len(suffix)], suffix + unit
    return {"label": label, "value": value, "unit": unit, "note": note, "muted": muted}


def _empty(loaded: bool, message: str) -> str:
    """What an empty Top 5 card says: nothing happened, or the figure is missing."""
    return message if loaded else fmt.NA


def _health(d: ReportData) -> dict:
    """The Platform Health cards, one row: label and value, and under
    availability its change from the previous period (``change``, None
    without a comparison, and on the other cards). ``since`` is a caption for
    a period in which response times and fallbacks began being recorded
    (average latency and fallback rate cover only the days since); None
    otherwise."""
    h = d.platform_health
    v = fmt.platform_health(h)
    since = None
    if h is not None and h.tracked_from is not None and h.tracked_from > d.period.start:
        since = f"Average latency and fallback rate are recorded from {h.tracked_from.astimezone(IST):%d %b %Y}."
    change = d.availability_change
    cards = [
        {**_card("Availability", fmt.availability(d.availability_pct)),
         "change": fmt.signed_points(change) if change is not None else None,
         "change_up": change is not None and change >= 0},
        _card("Avg latency", v["avg_latency"]),
        _card("Error rate", v["error_rate"]),
        _card("Fallback rate", v["fallback_rate"]),
    ]
    return {
        "cards": [{"change": None, "change_up": False, **c} for c in cards],
        "since": since,
        "vs_phrase": d.period.vs_phrase,
    }


def _models(d: ReportData) -> dict:
    active, inactive = d.active_models, d.inactive_models
    known = active is not None and inactive is not None
    return {
        "total": fmt.count(d.total_models),
        "active": f"{fmt.count(active)} active" if known else f"Active: {fmt.NA}",
        "inactive": f"{fmt.count(inactive)} inactive" if known else f"Inactive: {fmt.NA}",
        "active_width": _width(active, active + inactive) if known and (active + inactive) > 0 else None,
        "top": [
            # Bar length is the model's share of all requests: the % printed beside it.
            {"name": m.name, "task": m.task, "share": fmt.share(m.share_pct), "width": _width(m.share_pct)}
            for m in d.top_models
        ],
        "top_empty": _empty(active is not None, NO_MODEL_TRAFFIC),
        "by_task": [
            {"name": k, "count": fmt.count(v)} for k, v in sorted(d.models_by_task.items(), key=lambda x: (-x[1], x[0]))
        ],
    }


def _adoption(d: ReportData) -> dict:
    institution_segments: list[dict] = []
    institution_legend: list[dict] = []
    if d.active_institutions is not None and d.total_institutions is not None:
        active = min(d.active_institutions, d.total_institutions)
        dormant = d.dormant_institutions
        parts = [(active, "seg-active", "active"),
                 (max(0, d.total_institutions - active - (dormant or 0)), "seg-other", "not active this period")]
        if dormant is not None:
            parts.append((dormant, "seg-dormant", "dormant"))
        institution_segments, institution_legend = _segments(parts)
    application_segments: list[dict] = []
    application_legend: list[dict] = []
    if d.active_applications is not None and d.total_applications is not None:
        active = min(d.active_applications, d.total_applications)
        application_segments, application_legend = _segments(
            [(active, "seg-active", "active"), (d.total_applications - active, "seg-other", "inactive")]
        )

    rows = list(d.requests_by_task)
    if len(rows) > MAX_TASK_ROWS:
        rows = rows[:MAX_TASK_ROWS - 1] + [("Others", sum(n for _, n in rows[MAX_TASK_ROWS - 1:]))]
    task_total = sum(n for _, n in rows)
    change = d.requests_change_pct
    avg = d.avg_daily_requests
    return {
        "institutions_total": fmt.count(d.total_institutions),
        "institutions_new": d.new_institutions,
        "institutions_active_pct": _active_share(d.active_institutions, d.total_institutions),
        "institution_segments": institution_segments,
        "institution_legend": institution_legend,
        "dormant_tracked": d.dormant_institutions is not None,
        "applications_total": fmt.count(d.total_applications),
        "applications_active_pct": _active_share(d.active_applications, d.total_applications),
        "application_segments": application_segments,
        "application_legend": application_legend,
        "requests": fmt.count(d.total_requests),
        "requests_change": fmt.signed_pct(change) if change is not None else None,
        "requests_change_up": change is not None and change >= 0,
        "vs_phrase": d.period.vs_phrase,
        **_avg_daily(d.total_requests, avg),
        # Bar length is the task's share of all requests.
        "tasks": [{"name": name, "count": fmt.count(n), "width": _width(n, task_total)} for name, n in rows],
        "top_institutions": [
            {"name": i.name, "tasks": ", ".join(i.main_tasks), "share": fmt.share(i.share_pct),
             "width": _width(i.share_pct)}
            for i in d.top_institutions
        ],
        "top_empty": _empty("institution_usage" not in d.failed, NO_INSTITUTION_TRAFFIC),
    }


def _avg_daily(total: Optional[int], avg: Optional[float]) -> dict:
    """Average inferences per day, and its caption. A period under a day has
    no per-day figure: dividing by one day would just repeat the total."""
    if total is None:
        value, note = fmt.NA, ""
    elif avg is None:
        value, note = fmt.NO_RATE, NOT_PER_DAY
    else:
        value, note = fmt.count(avg), "Per day in this period"
    return {"avg_daily": value, "avg_daily_note": note, "avg_daily_muted": value in (fmt.NA, fmt.NO_RATE)}


def _since(ps: collector.PeriodSpend) -> str:
    return f" (recorded since {ps.since.astimezone(IST):%d %b %H:%M})" if ps.since else ""


def _period_spend_card(d: ReportData) -> dict:
    """Spend in the report period, under Spending Activity."""
    ps = d.period_spend
    if ps is None:
        return _card("Spend in period", fmt.NA, "" if "period_spend" in d.failed else NO_USAGE_RECORDED)
    phrase = d.period.in_phrase
    return _card("Spend in period", fmt.inr(ps.amount), f"{phrase[0].upper()}{phrase[1:]}{_since(ps)}")


def _as_of(when) -> str:
    """With the date: a monthly report's period ends at 00:00, which alone
    doesn't say which day."""
    return f"{when.astimezone(IST):%-d %b %H:%M} IST"


def _institutions(n: Optional[int]) -> dict:
    """A risk card's count and the word after it; no word after "Not available"."""
    if n is None:
        return {"count": fmt.NA, "unit": ""}
    return {"count": fmt.count(n), "unit": "institution" if n == 1 else "institutions"}


def _burn_rate_card(d: ReportData) -> dict:
    """The daily burn rate: spend in the 24 hours before the period's end,
    whatever the period's length."""
    ps = d.trailing_spend
    as_of = f"as of {_as_of(d.period.end)}"
    if ps is None:
        note = "" if "burn_rate" in d.failed else "Usage not recorded in the last 24 hours"
        return _card("Daily burn rate", fmt.NA, note)
    return _card("Daily burn rate", fmt.inr(ps.amount), f"Trailing 24 hours · {as_of}{_since(ps)}", unit="/day")


def _meter(b: Optional[collector.BudgetSummary]) -> dict:
    """The spent-to-date meter: its fill, and the spent/remaining labels."""
    if b is None:
        return {"used_width": None, "used_pct": fmt.NA, "remaining_pct": fmt.NA}
    used = b.used_pct
    if used is None:  # nothing allocated to measure against
        return {"used_width": None, "used_pct": fmt.NO_RATE, "remaining_pct": fmt.NO_RATE}
    return {"used_width": _width(used), "used_pct": fmt.share(used), "remaining_pct": fmt.share(max(0.0, 100 - used))}


def _budget(d: ReportData) -> dict:
    """Current budget status (balances as the report is generated, whatever
    the period), the risk counts and burn rate, then Spending Activity
    (spend in the report period)."""
    b = d.budget
    if b is None:
        allocated = spent = remaining = fmt.NA
    else:
        allocated, spent, remaining = fmt.inr(b.allocated), fmt.inr(b.spent), fmt.inr(b.remaining)
    peak = d.top_by_spend[0].spent if d.top_by_spend else None
    return {
        "status_as_of": f"As of {_as_of(d.generated_at)}",
        "status_cards": [
            _card("Allocated", allocated, "Across all institutions"),
            _card("Spent to date", spent, "Against current allocations"),
            _card("Remaining", remaining, "Available budget balance"),
        ],
        **_meter(b),
        "exhausted": _institutions(b.exhausted if b else None),
        "nearing": _institutions(b.nearing_limit if b else None),
        "nearing_range": f"{fmt.share(collector.NEARING_LIMIT_PCT)}–<{fmt.share(collector.EXHAUSTED_PCT)}",
        "burn": _burn_rate_card(d),
        "period_span": d.period.date_span,
        "period_spend": _period_spend_card(d),
        # Bar length is relative to the top spender; the % is the share of all spend in the period.
        "top_spend": [
            {"name": s.name, "spent": fmt.inr(s.spent), "share": fmt.share(s.share_pct),
             "width": _width(float(s.spent), float(peak))}
            for s in d.top_by_spend
        ],
        "top_spend_empty": _empty(d.period_spend is not None and "top_by_spend" not in d.failed, NO_SPEND),
    }


def report_context(data: ReportData) -> dict:
    """The template's data contract (see the template's header comment)."""
    return {
        "report_title": settings.get_usage_report_title(),
        "period_label": data.period.label,
        "frequency": data.period.title,
        "date_span": data.period.date_span,
        "generated_at": f"{data.generated_at.astimezone(IST):%d %b %Y %H:%M} IST",
        "health": _health(data),
        "models": _models(data),
        "adoption": _adoption(data),
        "budget": _budget(data),
    }


def render_report_html(data: ReportData) -> str:
    return _env.get_template(TEMPLATE).render(**report_context(data))


def render_report_pdf(data: ReportData) -> bytes:
    # Imported here: WeasyPrint loads Pango when imported, and only this step needs it.
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

    fetcher = URLFetcher(allowed_protocols=("data",))
    return HTML(string=render_report_html(data), url_fetcher=fetcher).write_pdf()
