"""The two calls to Home Assistant's REST API this tool needs: read a number helper, set it."""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from typing import Any

from eac_fuel_price import _http
from eac_fuel_price.errors import EacFuelPriceError

ENTITY = re.compile(r"input_number\.[a-z0-9_]+")
TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]+")
SECONDS = 30.0
MAX_ANSWER_BYTES = 1024 * 1024


class HomeAssistantError(EacFuelPriceError):
    """Home Assistant did not answer as expected, or the settings for it are unusable."""


def check_base_url(url: str) -> None:
    """The address of Home Assistant, without a path to its API: the tool appends that itself."""
    try:
        _http.check_url(url)
    except _http.HttpError as error:
        raise HomeAssistantError(f"Home Assistant URL: {error}") from None
    parts = urllib.parse.urlsplit(url)
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise HomeAssistantError("Home Assistant URL: it must not contain a ? or a #")


def check_entity(entity: str) -> None:
    if not ENTITY.fullmatch(entity):
        raise HomeAssistantError(f"entity must be an input_number helper such as input_number.price, got {entity!r}")


class HomeAssistant:
    def __init__(self, url: str, token: str, seconds: float = SECONDS) -> None:
        check_base_url(url)
        if not TOKEN.fullmatch(token):
            # Never repeat the token here: it is what this check is about.
            raise HomeAssistantError(
                "the access token has characters a token cannot have (a line break, a space or a non-ASCII "
                "character); check the token file"
            )
        self._base = url.rstrip("/")
        self._token = token
        self._seconds = seconds

    def _call(self, path: str, body: dict[str, Any] | None = None) -> bytes:
        try:
            return _http.request(
                self._base + path,
                method="POST" if body is not None else "GET",
                headers={"Authorization": "Bearer " + self._token, "Content-Type": "application/json"},
                body=json.dumps(body).encode() if body is not None else None,
                seconds=self._seconds,
                max_bytes=MAX_ANSWER_BYTES,
                follow_redirects=False,  # a redirect would carry the token to wherever it points
                use_proxy=False,  # a proxy named in the environment would see the token
            )
        except _http.HttpError as error:
            raise HomeAssistantError(f"calling Home Assistant ({path}): {self._explain(error)}") from None

    def _call_json(self, path: str) -> Any:
        answer = self._call(path)
        try:
            return json.loads(answer.decode("utf-8"))
        except (ValueError, RecursionError):
            raise HomeAssistantError(f"Home Assistant ({path}) did not answer with JSON") from None

    @staticmethod
    def _explain(error: _http.HttpError) -> str:
        hints = {
            401: " (check the access token)",
            400: " (Home Assistant refused the value: check the helper's min, max and step settings)",
            404: " (the helper does not exist - create it first - or this is not a Home Assistant URL)",
        }
        if error.status is not None and 300 <= error.status < 400:
            return f"{error}, redirects are not followed so the token cannot leave this address; use the final URL"
        return f"{error}{hints.get(error.status or 0, '')}"

    def get_number(self, entity: str) -> float | None:
        """The helper's current value, or None while it is unknown or unavailable."""
        check_entity(entity)
        answer = self._call_json("/api/states/" + entity)
        state = answer.get("state") if isinstance(answer, dict) else None
        if state in ("unknown", "unavailable"):
            return None
        try:
            value = float(state) if isinstance(state, str) else math.nan
        except ValueError:
            value = math.nan
        if not math.isfinite(value):
            raise HomeAssistantError(f"{entity} does not hold a number")
        return value

    def set_number(self, entity: str, value: float) -> None:
        check_entity(entity)
        if not math.isfinite(value):
            raise HomeAssistantError(f"refusing to write {value} to {entity}")
        # Only the status counts: whether the helper kept the value is for the caller to read back.
        self._call("/api/services/input_number/set_value", {"entity_id": entity, "value": value})
