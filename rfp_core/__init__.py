"""rfp_core - RF Planner Pro core data model (no UI dependency).

Phase 1: persistent, editable sector management.
"""
__version__ = "0.1.0"

from .models import (Antenna, Carrier, DeletedSector, LayoutTemplate, Project, Sector, SectorDefaults, Site,
                     Technology)                                                   # noqa: E402
from .validation import ConfigValidationError, Issue, collect_project_issues      # noqa: E402
from .defaults import new_project, load_sector_defaults                           # noqa: E402
from .antenna_library import AntennaLibrary, LibraryAntenna, LibraryError, missing_antenna_models   # noqa: E402
from .service import SectorService                                                # noqa: E402
from .storage import (SCHEMA_VERSION, UnsupportedSchemaError, load_project, save_project,  # noqa: E402
                      migrate_payload)
from .legacy import load_legacy_zip, project_from_legacy                          # noqa: E402

__all__ = ["AntennaLibrary", "LibraryAntenna", "LibraryError", "missing_antenna_models", "Antenna", "Carrier", "DeletedSector", "LayoutTemplate", "Project", "Sector", "SectorDefaults", "Site",
           "Technology", "ConfigValidationError", "Issue", "collect_project_issues", "new_project",
           "load_sector_defaults", "SectorService", "SCHEMA_VERSION", "UnsupportedSchemaError", "load_project",
           "save_project", "migrate_payload", "load_legacy_zip", "project_from_legacy", "__version__"]
