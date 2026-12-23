"""Sample custom Python tool: budget forecasting with the standard library only.

Register it as a tool server with source_type "custom_python" (Tools > Register
tool server > Python script, or POST /api/v1/tool-servers with
"python_code"). It becomes two draft tools: days_until_exhausted and format_inr.
"""

from datetime import date, timedelta


class Tools:
    def days_until_exhausted(self, budget_total: float, budget_used: float, days_elapsed: int) -> dict:
        """Forecast when a budget runs out at its current burn rate.

        :param budget_total: The whole budget, in INR.
        :param budget_used: How much of it is spent, in INR.
        :param days_elapsed: The number of days that spending covers.
        """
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
        """Format an amount as Indian Rupees with lakh/crore grouping, e.g. 1234567 -> ₹12,34,567.00.

        :param amount: The amount in rupees.
        """
        whole, frac = f"{amount:.2f}".split(".")
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        return "₹" + ",".join(groups + [tail]) + "." + frac

    def _not_a_tool(self) -> None:
        # Methods starting with _ are helpers: the model never sees them.
        pass
