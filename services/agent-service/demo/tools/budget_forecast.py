"""Example uploadable tool script (Open WebUI-style `class Tools`).

Upload:  curl -X POST localhost:8099/api/v1/agent/tools -F "id=budget_forecast" -F "file=@demo/tools/budget_forecast.py"
Becomes: budget_forecast_days_until_exhausted, budget_forecast_format_inr
"""
from datetime import date, timedelta


class Tools:
    def days_until_exhausted(self, budget_total: float, budget_used: float, days_elapsed: int) -> dict:
        """Forecast when a tenant's budget runs out at its current burn rate.
        Pass the total and used budget (INR) from get_tenant_usage and the number
        of days that usage covers."""
        if days_elapsed <= 0 or budget_used <= 0:
            return {"burn_per_day": 0, "days_left": None, "exhausted_on": None}
        burn = budget_used / days_elapsed
        days_left = max(budget_total - budget_used, 0) / burn
        return {
            "burn_per_day": round(burn, 2),
            "days_left": round(days_left, 1),
            "exhausted_on": (date.today() + timedelta(days=int(days_left))).isoformat(),
        }

    def format_inr(self, amount: float) -> str:
        """Format an amount as Indian Rupees with lakh/crore grouping, e.g. 1234567 -> ₹12,34,567.00."""
        whole, frac = f"{amount:.2f}".split(".")
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        return "₹" + ",".join(groups + [tail]) + "." + frac
