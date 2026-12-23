"""Sample custom Python tool: calls a public HTTP API with httpx (an allowed package).

Network calls go through the platform's egress proxy when one is configured.
"""

from typing import Literal

import httpx

_CITIES = {
    "Bengaluru": (12.97, 77.59),
    "Delhi": (28.61, 77.21),
    "Mumbai": (19.08, 72.88),
}


class Tools:
    def __init__(self):
        self.timeout_s = 10

    async def current_weather(self, city: Literal["Bengaluru", "Delhi", "Mumbai"]) -> dict:
        """The current temperature and wind speed in a city, from Open-Meteo.

        :param city: One of the supported cities.
        """
        lat, lon = _CITIES[city]
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            resp = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={"latitude": lat, "longitude": lon, "current_weather": "true"},
            )
            resp.raise_for_status()
        current = resp.json()["current_weather"]
        return {"city": city, "temperature_c": current["temperature"], "wind_kmh": current["windspeed"]}
