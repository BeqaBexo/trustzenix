"""The port every source adapter implements (ADR-0025). Adapters never touch the database."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from control_plane.sources.domain import Offer, Query


@dataclass(frozen=True)
class FieldSpec:
    """A connection setting the person fills in. A `secret` is write-only (only the last 4 come back)."""

    key: str
    type: str  # text | secret | choice
    required: bool = True
    environments: tuple[str, ...] = ()  # empty = every environment
    pattern: str | None = None
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Provider:
    """What a provider needs: its environments (the first is the safe default) and its fields."""

    code: str
    environments: tuple[str, ...]
    fields: tuple[FieldSpec, ...] = field(default_factory=tuple)
    docs_url: str = ""
    test_environments: frozenset[str] = frozenset()
    configurable: bool = False  # the adapter row's config_json describes the source (ADR-0028 §A)

    def fields_for(self, environment: str) -> list[FieldSpec]:
        return [f for f in self.fields if not f.environments or environment in f.environments]


class SourcePort(Protocol):
    async def search(self, query: Query) -> list[Offer]: ...

    async def fetch(self, external_ref: str) -> Offer | None:
        """The offer as it is now (re-validation before paying); None = gone or sold."""
        ...

    async def check(self) -> None:
        """Raises SourceError when the connection does not work (the "Test connection" button)."""
        ...
