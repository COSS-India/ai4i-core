"""Sample custom Python tool: calls a public HTTP API with http_request.

Tools run in the platform's Python sandbox, which has no sockets or HTTP
packages. `await http_request(...)` is the way out: the platform sends the
request through its egress guard and returns
{"status": int, "headers": dict, "text": str, "json": parsed body or None}.
A method that calls it must be `async def`.
"""

from typing import Literal

_CITIES = {
    "Bengaluru": (12.97, 77.59),
    "Delhi": (28.61, 77.21),
    "Mumbai": (19.08, 72.88),
}


class Tools:
    async def current_weather(self, city: Literal["Bengaluru", "Delhi", "Mumbai"]) -> dict:
        """The current temperature and wind speed in a city, from Open-Meteo.

        :param city: One of the supported cities.
        """
        lat, lon = _CITIES[city]
        resp = await http_request(
            "GET",
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lon, "current_weather": "true"},
        )
        if resp["status"] != 200:
            raise RuntimeError(f"Open-Meteo answered {resp['status']}: {resp['text'][:200]}")
        current = resp["json"]["current_weather"]
        return {"city": city, "temperature_c": current["temperature"], "wind_kmh": current["windspeed"]}
