from pydantic import BaseModel, EmailStr, Field
from datetime import datetime
from typing import Optional, Literal
from enum import Enum


class TicketCategory(str, Enum):
    LITELLM = "litellm"
    MODEL_ERROR = "model_error"
    CLUSTER = "cluster"
    DEPLOYMENT = "deployment"
    OTHER = "other"


class TicketStatus(str, Enum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    ESCALATED = "escalated"
    DUPLICATE = "duplicate"


class EventType(str, Enum):
    CREATED = "created"
    DIAGNOSIS = "diagnosis"
    ACTION = "action"
    RESULT = "result"
    ESCALATE = "escalate"


class EventActor(str, Enum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


# Request/Response models
class TicketCreate(BaseModel):
    category: TicketCategory
    title: str = Field(..., max_length=200)
    description: str = Field(..., max_length=2000)
    user_email: EmailStr


class TicketResponse(BaseModel):
    id: int
    category: str
    title: str
    description: str
    user_email: str
    status: str
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime]
    result: Optional[str]
    duplicate_of: Optional[int] = None


class EventResponse(BaseModel):
    id: int
    ticket_id: int
    actor: str
    type: str
    content: str
    metadata: Optional[dict]
    created_at: datetime


class TicketDetailResponse(BaseModel):
    ticket: TicketResponse
    events: list[EventResponse]


class AdminStats(BaseModel):
    total_tickets: int
    resolved_count: int
    escalated_count: int
    avg_resolution_time_minutes: Optional[float]
    categories: dict[str, int]
