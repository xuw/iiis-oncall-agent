"""
Tests for database operations
"""
import pytest
from datetime import datetime


@pytest.mark.asyncio
async def test_create_ticket(test_db):
    """Test ticket creation"""
    import database as db
    
    ticket_id = await db.create_ticket(
        category="litellm",
        title="Test ticket",
        description="Test description",
        user_email="test@iiis.edu.cn"
    )
    
    assert ticket_id > 0
    
    # Verify ticket was created
    ticket = await db.get_ticket(ticket_id)
    assert ticket is not None
    assert ticket["category"] == "litellm"
    assert ticket["title"] == "Test ticket"
    assert ticket["description"] == "Test description"
    assert ticket["user_email"] == "test@iiis.edu.cn"
    assert ticket["status"] == "open"


@pytest.mark.asyncio
async def test_get_ticket(test_db):
    """Test fetching a ticket by ID"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "cluster", "K8s node down", "Node n05 is NotReady", "admin@iiis.edu.cn"
    )
    
    ticket = await db.get_ticket(ticket_id)
    assert ticket["id"] == ticket_id
    assert ticket["category"] == "cluster"
    assert ticket["title"] == "K8s node down"


@pytest.mark.asyncio
async def test_get_ticket_not_found(test_db):
    """Test fetching non-existent ticket"""
    import database as db
    
    ticket = await db.get_ticket(99999)
    assert ticket is None


@pytest.mark.asyncio
async def test_update_ticket_status(test_db):
    """Test updating ticket status"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "model_error", "GPT-5 timeout", "Model call timeout", "user@iiis.edu.cn"
    )
    
    await db.update_ticket_status(ticket_id, "investigating")
    ticket = await db.get_ticket(ticket_id)
    assert ticket["status"] == "investigating"
    
    await db.update_ticket_status(ticket_id, "resolved", "Issue fixed")
    ticket = await db.get_ticket(ticket_id)
    assert ticket["status"] == "resolved"
    assert ticket["result"] == "Issue fixed"
    assert ticket["resolved_at"] is not None


@pytest.mark.asyncio
async def test_add_event(test_db):
    """Test adding events to a ticket"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "deployment", "Pod CrashLoopBackOff", "Pod won't start", "dev@iiis.edu.cn"
    )
    
    await db.add_event(
        ticket_id,
        actor="agent",
        event_type="diagnosis",
        content="Checking pod logs...",
        metadata={"tool": "check_k8s_pod_logs", "pod": "test-pod"}
    )
    
    events = await db.get_events(ticket_id)
    # Should have 2 events: 'created' + our new one
    assert len(events) >= 2
    
    agent_event = [e for e in events if e["actor"] == "agent"][0]
    assert agent_event["type"] == "diagnosis"
    assert agent_event["content"] == "Checking pod logs..."
    assert agent_event["metadata"]["tool"] == "check_k8s_pod_logs"


@pytest.mark.asyncio
async def test_get_events(test_db):
    """Test retrieving all events for a ticket"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "other", "Test ticket", "Test", "test@iiis.edu.cn"
    )
    
    # Add multiple events
    await db.add_event(ticket_id, "agent", "diagnosis", "Step 1")
    await db.add_event(ticket_id, "agent", "action", "Step 2")
    await db.add_event(ticket_id, "agent", "result", "Done")
    
    events = await db.get_events(ticket_id)
    # 1 created + 3 added = 4 total
    assert len(events) == 4
    assert events[0]["type"] == "created"
    assert events[1]["content"] == "Step 1"
    assert events[2]["content"] == "Step 2"
    assert events[3]["content"] == "Done"


@pytest.mark.asyncio
async def test_find_recent_candidates(test_db):
    """Test finding recent tickets for duplicate detection"""
    import database as db
    
    # Create several tickets in the same category
    t1 = await db.create_ticket(
        "litellm", "502 error", "LiteLLM returning 502", "user1@iiis.edu.cn"
    )
    t2 = await db.create_ticket(
        "litellm", "502 gateway timeout", "Getting 502", "user2@iiis.edu.cn"
    )
    t3 = await db.create_ticket(
        "cluster", "Node down", "Different category", "user3@iiis.edu.cn"
    )
    
    # Find candidates in litellm category
    candidates = await db.find_recent_candidates("litellm", minutes=10)
    
    # Should find t1 and t2, but not t3 (different category)
    candidate_ids = [c["id"] for c in candidates]
    assert t1 in candidate_ids
    assert t2 in candidate_ids
    assert t3 not in candidate_ids


@pytest.mark.asyncio
async def test_mark_duplicate(test_db):
    """Test marking a ticket as duplicate"""
    import database as db
    
    original = await db.create_ticket(
        "model_error", "Claude timeout", "Model times out", "user@iiis.edu.cn"
    )
    
    duplicate = await db.create_ticket(
        "model_error", "Claude not responding", "Same issue", "user@iiis.edu.cn"
    )
    
    await db.mark_duplicate(duplicate, original)
    
    dup_ticket = await db.get_ticket(duplicate)
    assert dup_ticket["status"] == "duplicate"
    assert dup_ticket["duplicate_of"] == original
    assert "重复" in dup_ticket["result"]


@pytest.mark.asyncio
async def test_get_queue_position(test_db):
    """Test queue position calculation"""
    import database as db
    
    # Create several open tickets
    t1 = await db.create_ticket("litellm", "Issue 1", "Desc 1", "u1@iiis.edu.cn")
    t2 = await db.create_ticket("cluster", "Issue 2", "Desc 2", "u2@iiis.edu.cn")
    t3 = await db.create_ticket("model_error", "Issue 3", "Desc 3", "u3@iiis.edu.cn")
    
    # Check queue positions
    pos1 = await db.get_queue_position(t1)
    pos2 = await db.get_queue_position(t2)
    pos3 = await db.get_queue_position(t3)
    
    assert pos1["position"] == 1  # First in queue
    assert pos2["position"] == 2  # Second
    assert pos3["position"] == 3  # Third
    assert pos1["total_in_queue"] == 3
    
    # Resolve first ticket
    await db.update_ticket_status(t1, "resolved")
    
    # Positions should update
    pos2_new = await db.get_queue_position(t2)
    assert pos2_new["position"] == 1  # Now first
    assert pos2_new["total_in_queue"] == 2


@pytest.mark.asyncio
async def test_get_user_tickets(test_db):
    """Test getting tickets for a specific user"""
    import database as db
    
    user1 = "alice@iiis.edu.cn"
    user2 = "bob@iiis.edu.cn"
    
    t1 = await db.create_ticket("litellm", "Alice ticket 1", "Desc", user1)
    t2 = await db.create_ticket("cluster", "Alice ticket 2", "Desc", user1)
    t3 = await db.create_ticket("other", "Bob ticket", "Desc", user2)
    
    alice_tickets = await db.get_user_tickets(user1)
    assert len(alice_tickets) == 2
    assert all(t["user_email"] == user1 for t in alice_tickets)
    
    bob_tickets = await db.get_user_tickets(user2)
    assert len(bob_tickets) == 1
    assert bob_tickets[0]["user_email"] == user2


@pytest.mark.asyncio
async def test_get_stats(test_db):
    """Test retrieving admin statistics"""
    import database as db
    
    # Create some tickets with different statuses
    t1 = await db.create_ticket("litellm", "T1", "D1", "u1@iiis.edu.cn")
    await db.update_ticket_status(t1, "resolved", "Fixed")
    
    t2 = await db.create_ticket("cluster", "T2", "D2", "u2@iiis.edu.cn")
    await db.update_ticket_status(t2, "resolved", "Fixed")
    
    t3 = await db.create_ticket("model_error", "T3", "D3", "u3@iiis.edu.cn")
    await db.update_ticket_status(t3, "escalated", "Need help")
    
    t4 = await db.create_ticket("litellm", "T4", "D4", "u4@iiis.edu.cn")
    # Leave as open
    
    stats = await db.get_stats()
    
    assert stats["total_tickets"] == 4
    assert stats["resolved_count"] == 2
    assert stats["escalated_count"] == 1
    assert stats["categories"]["litellm"] == 2
    assert stats["categories"]["cluster"] == 1
    assert stats["categories"]["model_error"] == 1


@pytest.mark.asyncio
async def test_get_tickets_with_status_filter(test_db):
    """Test getting tickets filtered by status"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "Open ticket", "Desc", "u1@iiis.edu.cn")
    t2 = await db.create_ticket("cluster", "Another open", "Desc", "u2@iiis.edu.cn")
    t3 = await db.create_ticket("model_error", "To resolve", "Desc", "u3@iiis.edu.cn")
    await db.update_ticket_status(t3, "resolved")
    
    open_tickets = await db.get_tickets(status="open")
    assert len(open_tickets) == 2
    assert all(t["status"] == "open" for t in open_tickets)
    
    resolved_tickets = await db.get_tickets(status="resolved")
    assert len(resolved_tickets) == 1
    assert resolved_tickets[0]["id"] == t3


@pytest.mark.asyncio
async def test_ensure_duplicate_of_column(test_db):
    """Test migration for duplicate_of column"""
    import database as db
    
    # This should run without error (idempotent)
    await db.ensure_duplicate_of_column()
    
    # Verify we can use the column
    t1 = await db.create_ticket("litellm", "Original", "Desc", "u@iiis.edu.cn")
    t2 = await db.create_ticket("litellm", "Duplicate", "Desc", "u@iiis.edu.cn")
    
    await db.mark_duplicate(t2, t1)
    ticket = await db.get_ticket(t2)
    assert ticket["duplicate_of"] == t1
