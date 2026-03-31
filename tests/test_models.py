"""
Tests for Pydantic models
"""
import pytest
from pydantic import ValidationError
from datetime import datetime


def test_ticket_create_valid():
    """Test valid TicketCreate model"""
    from models import TicketCreate, TicketCategory
    
    ticket = TicketCreate(
        category=TicketCategory.LITELLM,
        title="Test ticket",
        description="This is a test description",
        user_email="test@iiis.edu.cn"
    )
    
    assert ticket.category == TicketCategory.LITELLM
    assert ticket.title == "Test ticket"
    assert ticket.description == "This is a test description"
    assert ticket.user_email == "test@iiis.edu.cn"


def test_ticket_create_invalid_email():
    """Test TicketCreate with invalid email"""
    from models import TicketCreate, TicketCategory
    
    with pytest.raises(ValidationError):
        TicketCreate(
            category=TicketCategory.CLUSTER,
            title="Test",
            description="Desc",
            user_email="not-an-email"
        )


def test_ticket_create_title_too_long():
    """Test TicketCreate with title exceeding max length"""
    from models import TicketCreate, TicketCategory
    
    with pytest.raises(ValidationError):
        TicketCreate(
            category=TicketCategory.MODEL_ERROR,
            title="x" * 201,  # Max is 200
            description="Valid description",
            user_email="user@iiis.edu.cn"
        )


def test_ticket_create_description_too_long():
    """Test TicketCreate with description exceeding max length"""
    from models import TicketCreate, TicketCategory
    
    with pytest.raises(ValidationError):
        TicketCreate(
            category=TicketCategory.DEPLOYMENT,
            title="Valid title",
            description="x" * 2001,  # Max is 2000
            user_email="user@iiis.edu.cn"
        )


def test_ticket_category_enum():
    """Test TicketCategory enum values"""
    from models import TicketCategory
    
    assert TicketCategory.LITELLM.value == "litellm"
    assert TicketCategory.MODEL_ERROR.value == "model_error"
    assert TicketCategory.CLUSTER.value == "cluster"
    assert TicketCategory.DEPLOYMENT.value == "deployment"
    assert TicketCategory.OTHER.value == "other"


def test_ticket_status_enum():
    """Test TicketStatus enum values"""
    from models import TicketStatus
    
    assert TicketStatus.OPEN.value == "open"
    assert TicketStatus.INVESTIGATING.value == "investigating"
    assert TicketStatus.RESOLVED.value == "resolved"
    assert TicketStatus.ESCALATED.value == "escalated"
    assert TicketStatus.DUPLICATE.value == "duplicate"


def test_event_type_enum():
    """Test EventType enum values"""
    from models import EventType
    
    assert EventType.CREATED.value == "created"
    assert EventType.DIAGNOSIS.value == "diagnosis"
    assert EventType.ACTION.value == "action"
    assert EventType.RESULT.value == "result"
    assert EventType.ESCALATE.value == "escalate"


def test_event_actor_enum():
    """Test EventActor enum values"""
    from models import EventActor
    
    assert EventActor.USER.value == "user"
    assert EventActor.AGENT.value == "agent"
    assert EventActor.SYSTEM.value == "system"


def test_ticket_response_model():
    """Test TicketResponse model"""
    from models import TicketResponse
    
    now = datetime.now()
    
    ticket = TicketResponse(
        id=123,
        category="litellm",
        title="Test ticket",
        description="Description",
        user_email="user@iiis.edu.cn",
        status="open",
        created_at=now,
        updated_at=now,
        resolved_at=None,
        result=None,
        duplicate_of=None
    )
    
    assert ticket.id == 123
    assert ticket.category == "litellm"
    assert ticket.status == "open"
    assert ticket.resolved_at is None
    assert ticket.duplicate_of is None


def test_ticket_response_with_duplicate():
    """Test TicketResponse with duplicate_of field"""
    from models import TicketResponse
    
    now = datetime.now()
    
    ticket = TicketResponse(
        id=456,
        category="cluster",
        title="Duplicate ticket",
        description="Description",
        user_email="user@iiis.edu.cn",
        status="duplicate",
        created_at=now,
        updated_at=now,
        resolved_at=None,
        result="此工单与 #123 重复",
        duplicate_of=123
    )
    
    assert ticket.status == "duplicate"
    assert ticket.duplicate_of == 123
    assert "重复" in ticket.result


def test_event_response_model():
    """Test EventResponse model"""
    from models import EventResponse
    
    now = datetime.now()
    
    event = EventResponse(
        id=1,
        ticket_id=123,
        actor="agent",
        type="diagnosis",
        content="Checking health...",
        metadata={"tool": "check_health"},
        created_at=now
    )
    
    assert event.id == 1
    assert event.ticket_id == 123
    assert event.actor == "agent"
    assert event.type == "diagnosis"
    assert event.metadata["tool"] == "check_health"


def test_event_response_without_metadata():
    """Test EventResponse without metadata"""
    from models import EventResponse
    
    now = datetime.now()
    
    event = EventResponse(
        id=2,
        ticket_id=456,
        actor="user",
        type="created",
        content="Ticket created",
        metadata=None,
        created_at=now
    )
    
    assert event.metadata is None


def test_ticket_detail_response_model():
    """Test TicketDetailResponse model"""
    from models import TicketDetailResponse, TicketResponse, EventResponse
    
    now = datetime.now()
    
    ticket = TicketResponse(
        id=123,
        category="litellm",
        title="Test",
        description="Desc",
        user_email="user@iiis.edu.cn",
        status="resolved",
        created_at=now,
        updated_at=now,
        resolved_at=now,
        result="Fixed",
        duplicate_of=None
    )
    
    events = [
        EventResponse(
            id=1,
            ticket_id=123,
            actor="user",
            type="created",
            content="Ticket created",
            metadata=None,
            created_at=now
        ),
        EventResponse(
            id=2,
            ticket_id=123,
            actor="agent",
            type="result",
            content="Issue resolved",
            metadata=None,
            created_at=now
        )
    ]
    
    detail = TicketDetailResponse(
        ticket=ticket,
        events=events
    )
    
    assert detail.ticket.id == 123
    assert len(detail.events) == 2
    assert detail.events[0].type == "created"
    assert detail.events[1].type == "result"


def test_admin_stats_model():
    """Test AdminStats model"""
    from models import AdminStats
    
    stats = AdminStats(
        total_tickets=100,
        resolved_count=75,
        escalated_count=10,
        avg_resolution_time_minutes=5.5,
        categories={
            "litellm": 40,
            "cluster": 30,
            "model_error": 20,
            "deployment": 8,
            "other": 2
        }
    )
    
    assert stats.total_tickets == 100
    assert stats.resolved_count == 75
    assert stats.escalated_count == 10
    assert stats.avg_resolution_time_minutes == 5.5
    assert stats.categories["litellm"] == 40
    assert sum(stats.categories.values()) == 100


def test_admin_stats_optional_avg_time():
    """Test AdminStats with None avg_resolution_time_minutes"""
    from models import AdminStats
    
    stats = AdminStats(
        total_tickets=5,
        resolved_count=0,
        escalated_count=5,
        avg_resolution_time_minutes=None,
        categories={"other": 5}
    )
    
    assert stats.avg_resolution_time_minutes is None


def test_ticket_create_missing_required_field():
    """Test TicketCreate with missing required field"""
    from models import TicketCreate
    
    with pytest.raises(ValidationError):
        TicketCreate(
            category="litellm",
            title="Test",
            # Missing description and user_email
        )


def test_ticket_create_category_string():
    """Test TicketCreate accepts category as string"""
    from models import TicketCreate
    
    ticket = TicketCreate(
        category="cluster",  # String, not enum
        title="Test",
        description="Desc",
        user_email="user@iiis.edu.cn"
    )
    
    assert ticket.category.value == "cluster"


def test_ticket_create_invalid_category():
    """Test TicketCreate with invalid category"""
    from models import TicketCreate
    
    with pytest.raises(ValidationError):
        TicketCreate(
            category="invalid_category",
            title="Test",
            description="Desc",
            user_email="user@iiis.edu.cn"
        )
