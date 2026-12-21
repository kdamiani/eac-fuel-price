"""The two calls to Home Assistant's REST API this tool needs: read a number helper, set it."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

ENTITY = re.compile(r"(input_number|number)\.[a-z0-9_]+")


class HomeAssistantError(Exception):
    """Home Assistant did not answer as expected."""


class HomeAssistant:
    def __init__(self, url: str, token: str, timeout: float = 30) -> None:
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise HomeAssistantError(f"Home Assistant URL must start with http:// or https://: {url!r}")
        self._base = url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def _call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(  # noqa: S310
            self._base + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + self._token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                return json.load(response)
        except urllib.error.HTTPError as error:
            hint = " (create the helper first)" if error.code == 404 else ""
            raise HomeAssistantError(f"Home Assistant answered HTTP {error.code} for {path}{hint}") from error
        except (OSError, ValueError) as error:
            raise HomeAssistantError(f"calling Home Assistant failed: {type(error).__name__}: {error}") from error

    @staticmethod
    def _check(entity: str) -> None:
        if not ENTITY.fullmatch(entity):
            raise HomeAssistantError(f"entity must be an input_number or number entity, got {entity!r}")

    def get_number(self, entity: str) -> float | None:
        """The helper's current value, or None while it is unknown or unavailable."""
        self._check(entity)
        state = self._call("/api/states/" + entity).get("state")
        if state in ("unknown", "unavailable"):
            return None
        try:
            return float(state)
        except (TypeError, ValueError) as error:
            raise HomeAssistantError(f"{entity} has the state {state!r}, not a number") from error

    def set_number(self, entity: str, value: float) -> None:
        self._check(entity)
        domain = entity.split(".", 1)[0]
        self._call(f"/api/services/{domain}/set_value", {"entity_id": entity, "value": value})
