"""OMEGA AUTONOMOUS application package.

Import all SQLAlchemy model modules so Base.metadata is complete regardless of
which service or test module is imported first.
"""

from omega_autonomous.models import Base
from omega_autonomous import dependency_models as _dependency_models

__all__ = ["Base"]
