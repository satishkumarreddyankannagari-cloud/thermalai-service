from typing import Literal
from uuid import UUID

from pydantic import BaseModel

SearchType = Literal["ticket", "report", "asset"]


class SearchHit(BaseModel):
    type: SearchType
    id: UUID
    title: str
    reference: str | None = None
    subtitle: str | None = None
    status: str | None = None
    client_id: UUID | None = None
    client_name: str | None = None
    site_id: UUID | None = None
    site_name: str | None = None


class FacetBucket(BaseModel):
    value: str
    label: str
    count: int


class SearchFacets(BaseModel):
    types: list[FacetBucket] = []
    statuses: list[FacetBucket] = []
    customers: list[FacetBucket] = []
    sites: list[FacetBucket] = []


class SearchResponse(BaseModel):
    query: str
    items: list[SearchHit]
    total: int
    page: int
    page_size: int
    facets: SearchFacets
    # Record types this user is allowed to search (drives the Type filter).
    searchable_types: list[SearchType]
