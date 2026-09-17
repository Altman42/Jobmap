from datetime import datetime
from typing import Optional
from pydantic import BaseModel


class EventOut(BaseModel):
    id: int
    kind: str
    company: str
    title: Optional[str] = None
    headcount: Optional[int] = None
    city: Optional[str] = None
    region: Optional[str] = None
    country: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    event_date: Optional[datetime] = None
    source_name: str
    source_url: Optional[str] = None
    confidence: str

    class Config:
        from_attributes = True
