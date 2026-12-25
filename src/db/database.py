"""
Compatibility re-exports.

Keep existing imports (from db.database import ...) working while the DB module is split
into migrations + queries.
"""

from __future__ import annotations

from db.migrations import *
from db.queries import *
