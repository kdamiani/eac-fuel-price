"""The base of every error this tool raises on purpose, so that the command line can tell them from real bugs."""

from __future__ import annotations


class EacFuelPriceError(Exception):
    """A problem the user can act on: a page, a file, a setting or Home Assistant is not what the tool expects."""
