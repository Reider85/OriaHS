"""OriaHS hybrid search backend (internal package).

PS-12: single source of truth for the distribution version. ``pyproject.toml``
reads this value via hatchling dynamic versioning; ``app.main`` and release
tags must match ``__version__``.
"""

__version__ = "0.1.0"
