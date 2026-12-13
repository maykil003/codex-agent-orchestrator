"""The live web dashboard package."""

from __future__ import annotations

from .server import DashboardServer, serve, serve_in_thread

__all__ = ["DashboardServer", "serve", "serve_in_thread"]