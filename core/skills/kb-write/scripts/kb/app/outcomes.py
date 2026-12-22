from dataclasses import dataclass


@dataclass(frozen=True)
class Published:
    """The note is active on disk; ``indexed`` is false while search-index work is queued."""
    path: str
    version: int
    indexed: bool
    superseded: str | None = None
    index_queue: int = 0
    index_error: str | None = None


@dataclass(frozen=True)
class Synced:
    resumed: tuple[str, ...]
    index_queue: int
    index_error: str | None = None


@dataclass(frozen=True)
class Rejected:
    errors: tuple[str, ...]


@dataclass(frozen=True)
class Degraded:
    reason: str


@dataclass(frozen=True)
class LegacyPlan:
    path: str
    updating: bool
    resumes_approval: bool
    errors: tuple[str, ...]


@dataclass(frozen=True)
class MigrationPlanned:
    """Dry run: nothing was written."""
    proposals: tuple[LegacyPlan, ...]


@dataclass(frozen=True)
class Migrated:
    published: tuple[str, ...]
    rejected: tuple[LegacyPlan, ...]
    index_queue: int
    index_error: str | None = None
