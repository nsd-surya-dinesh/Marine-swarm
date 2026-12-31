"""Read-only operator-facing GCS service layer.

This package contains no HTTP server and no command endpoint.  Importing it
does not import FastAPI, uvicorn, the legacy hackathon server or any vehicle
adapter.
"""

from .model import (
    ConnectionView,
    DomainView,
    GCSSnapshot,
    MissionStatusView,
    PluginView,
    SafetyView,
    SourceView,
    TelemetryView,
    VehicleView,
)
from .service import (
    COMMAND_ENDPOINT,
    HAS_COMMAND_ENDPOINT,
    SERVER_REQUIRED,
    GCSService,
)

__all__ = [
    "COMMAND_ENDPOINT",
    "HAS_COMMAND_ENDPOINT",
    "SERVER_REQUIRED",
    "ConnectionView",
    "DomainView",
    "GCSService",
    "GCSSnapshot",
    "MissionStatusView",
    "PluginView",
    "SafetyView",
    "SourceView",
    "TelemetryView",
    "VehicleView",
]
