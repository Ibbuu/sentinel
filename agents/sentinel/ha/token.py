"""Identity of one database leadership epoch."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class LeadershipToken:
    tenant_id: UUID
    epoch: int
