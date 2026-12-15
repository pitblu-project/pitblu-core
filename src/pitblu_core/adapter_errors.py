"""Shared adapter errors without importing the physical adapter package."""


class AdapterError(RuntimeError):
    """Base class for safe device-adapter failures."""
