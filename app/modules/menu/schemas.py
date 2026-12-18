from typing import List, Optional

from pydantic import BaseModel, Field


class MenuItemResponse(BaseModel):
    key: str
    label: str
    type: str = "item"
    path: Optional[str] = None
    icon: Optional[str] = None
    order: int = 0
    children: List["MenuItemResponse"] = Field(default_factory=list)


class MenuResponse(BaseModel):
    items: List[MenuItemResponse]
