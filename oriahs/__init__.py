"""OriaHS public API facade (PS-13).

``oriahs.*`` is the stable public contract for library users. ``app.*`` remains
an internal implementation detail and may change without a major release.
"""

from app import __version__
from app.api.auth import AuthContext
from app.api.schemas import IndexRequest, IndexResponse, SearchRequest, SearchResponse
from app.config import AppConfig, get_settings
from app.main import create_app

__all__ = [
    "AppConfig",
    "AuthContext",
    "IndexRequest",
    "IndexResponse",
    "SearchRequest",
    "SearchResponse",
    "__version__",
    "create_app",
    "get_settings",
]
