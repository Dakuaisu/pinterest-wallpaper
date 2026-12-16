"""Dispatch internal worker invocations before the normal CLI starts."""

from __future__ import annotations


def dispatch(args: list[str]) -> int | None:
    if args == ["--refresh-worker"]:
        import wallpaper_refresh

        wallpaper_refresh._worker()
        return 0
    if args == ["--orientation-worker"]:
        import wallpaper_orientation

        wallpaper_orientation._worker()
        return 0
    return None
