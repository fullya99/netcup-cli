"""netcup_api — client library + CLI for the netcup SCP REST API.

Public surface:
    from netcup_api import NetcupClient, TokenManager, load_spec
"""

from __future__ import annotations

from .auth import AuthError, TokenManager
from .client import NetcupAPIError, NetcupClient
from .spec import Endpoint, Spec
from .spec import load as load_spec

__version__ = "0.1.0"

__all__ = [
    "NetcupClient",
    "NetcupAPIError",
    "TokenManager",
    "AuthError",
    "Spec",
    "Endpoint",
    "load_spec",
    "__version__",
]
