from __future__ import annotations

__all__ = ["Storage"]


def __getattr__(name: str):
    if name == "Storage":
        from .storage import Storage
        return Storage
    raise AttributeError(name)
