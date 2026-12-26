"""Structured extraction and OpenRouter transport."""


class ExtractionError(Exception):
    """Safe error code without request headers or raw provider output."""
