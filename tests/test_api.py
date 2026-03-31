"""
Tests for API endpoints
"""
import pytest
from unittest.mock import patch, AsyncMock
import json


@pytest.mark.asyncio
async def test_health_check(client):
    """Test /api/health endpoint"""
    response = await client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert data["status"] == "ok"


@pytest.mark.asyncio
async def test_create_ticket_unauthorized(client):
    """Test creating ticket without authentication"""
    response = await client.post("/api/tickets", json={
        "category": "litellm",
        "title": "Test ticket",
        "description": "Test description",
        "user_email": "test@iiis.edu.cn"
    })
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_create_ticket_authorized(client, mock_auth_user, test_db):
    """Test creating ticket with valid authentication"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.check_duplicate_with_llm', return_value=None):
            response = await client.post(
                "/api/tickets",
                json={
                    "category": "litellm",
                    "title": "LiteLLM 502 error",
                    "description": "Getting 502 errors from LiteLLM router",
                    "user_email": "test@iiis.edu.cn"
                },
                headers={"Authorization": "Bearer test-token"}
            )
            
            assert response.status_code == 200
            data = response.json()
            assert "id" in data
            assert data["category"] == "litellm"
            assert data["title"] == "LiteLLM 502 error"
            assert data["status"] == "open"
            assert "queue_position" in data


@pytest.mark.asyncio
async def test_create_ticket_duplicate_detected(client, mock_auth_user, test_db):
    """Test duplicate detection when creating ticket"""
    import database as db
    
    # Create original ticket
    original_id = await db.create_ticket(
        "model_error",
        "Claude timeout",
        "Model call timing out",
        "user1@iiis.edu.cn"
    )
    original = await db.get_ticket(original_id)
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        with patch('app.check_duplicate_with_llm', return_value=original):
            response = await client.post(
                "/api/tickets",
                json={
                    "category": "model_error",
                    "title": "Claude not responding",
                    "description": "Same issue with Claude",
                    "user_email": "test@iiis.edu.cn"
                },
                headers={"Authorization": "Bearer test-token"}
            )
            
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "duplicate"
            assert data["duplicate_of"] == original_id
            assert data["queue_position"] == 0  # Not queued


@pytest.mark.asyncio
async def test_get_my_tickets(client, mock_auth_user, test_db):
    """Test retrieving user's tickets"""
    import database as db
    
    # Create tickets for this user
    user_email = mock_auth_user["email"]
    await db.create_ticket("litellm", "Ticket 1", "Desc 1", user_email)
    await db.create_ticket("cluster", "Ticket 2", "Desc 2", user_email)
    
    # Create ticket for different user
    await db.create_ticket("other", "Other ticket", "Desc", "other@iiis.edu.cn")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            "/api/my/tickets",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 200
        tickets = response.json()
        assert len(tickets) == 2
        assert all(t["user_email"] == user_email for t in tickets)


@pytest.mark.asyncio
async def test_get_my_ticket_detail_owner(client, mock_auth_user, test_db):
    """Test user accessing their own ticket detail"""
    import database as db
    
    user_email = mock_auth_user["email"]
    ticket_id = await db.create_ticket(
        "deployment", "My ticket", "Description", user_email
    )
    await db.add_event(ticket_id, "agent", "diagnosis", "Checking...")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            f"/api/my/tickets/{ticket_id}",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 200
        data = response.json()
        assert data["ticket"]["id"] == ticket_id
        assert len(data["events"]) >= 2  # created + diagnosis


@pytest.mark.asyncio
async def test_get_my_ticket_detail_forbidden(client, mock_auth_user, test_db):
    """Test user cannot access other user's ticket"""
    import database as db
    
    # Create ticket for different user
    ticket_id = await db.create_ticket(
        "cluster", "Other's ticket", "Desc", "other@iiis.edu.cn"
    )
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            f"/api/my/tickets/{ticket_id}",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_admin_list_tickets(client, mock_auth_admin, test_db):
    """Test admin listing all tickets"""
    import database as db
    
    await db.create_ticket("litellm", "T1", "D1", "u1@iiis.edu.cn")
    await db.create_ticket("cluster", "T2", "D2", "u2@iiis.edu.cn")
    
    with patch('app.get_current_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/tickets",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 200
        tickets = response.json()
        assert len(tickets) == 2


@pytest.mark.asyncio
async def test_admin_list_tickets_with_filter(client, mock_auth_admin, test_db):
    """Test admin filtering tickets by status"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "Open", "Desc", "u1@iiis.edu.cn")
    t2 = await db.create_ticket("cluster", "To resolve", "Desc", "u2@iiis.edu.cn")
    await db.update_ticket_status(t2, "resolved")
    
    with patch('app.get_current_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/tickets?status=open",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 200
        tickets = response.json()
        assert len(tickets) == 1
        assert tickets[0]["status"] == "open"


@pytest.mark.asyncio
async def test_admin_get_ticket_detail(client, mock_auth_admin, test_db):
    """Test admin accessing any ticket detail"""
    import database as db
    
    ticket_id = await db.create_ticket(
        "model_error", "Test", "Desc", "user@iiis.edu.cn"
    )
    
    with patch('app.get_current_user', return_value=mock_auth_admin):
        response = await client.get(
            f"/api/admin/tickets/{ticket_id}",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 200
        data = response.json()
        assert data["ticket"]["id"] == ticket_id


@pytest.mark.asyncio
async def test_admin_get_stats(client, mock_auth_admin, test_db):
    """Test admin retrieving statistics"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "T1", "D", "u@iiis.edu.cn")
    await db.update_ticket_status(t1, "resolved")
    
    t2 = await db.create_ticket("cluster", "T2", "D", "u@iiis.edu.cn")
    await db.update_ticket_status(t2, "escalated")
    
    with patch('app.get_current_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/stats",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 200
        stats = response.json()
        assert stats["total_tickets"] == 2
        assert stats["resolved_count"] == 1
        assert stats["escalated_count"] == 1


@pytest.mark.asyncio
async def test_sso_config(client):
    """Test SSO configuration endpoint"""
    response = await client.get("/api/sso/config")
    assert response.status_code == 200
    config = response.json()
    assert "issuer" in config
    assert "authorization_endpoint" in config
    assert "token_endpoint" in config
    assert "client_id" in config


@pytest.mark.asyncio
async def test_legacy_login_success(client, mock_settings):
    """Test legacy admin login with correct password"""
    response = await client.post(
        "/api/login",
        json={"password": mock_settings.auth_password}
    )
    
    assert response.status_code == 200
    data = response.json()
    assert "session_id" in data


@pytest.mark.asyncio
async def test_legacy_login_failure(client):
    """Test legacy admin login with wrong password"""
    response = await client.post(
        "/api/login",
        json={"password": "wrong-password"}
    )
    
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_get_queue_position(client, mock_auth_user, test_db):
    """Test getting ticket queue position"""
    import database as db
    
    t1 = await db.create_ticket("litellm", "T1", "D", "u1@iiis.edu.cn")
    t2 = await db.create_ticket("cluster", "T2", "D", "u2@iiis.edu.cn")
    
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.get(
            f"/api/tickets/{t2}/queue",
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 200
        data = response.json()
        assert data["position"] == 2
        assert data["total_in_queue"] == 2


@pytest.mark.asyncio
async def test_create_ticket_invalid_category(client, mock_auth_user):
    """Test creating ticket with invalid category"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.post(
            "/api/tickets",
            json={
                "category": "invalid_category",
                "title": "Test",
                "description": "Desc",
                "user_email": "user@iiis.edu.cn"
            },
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 422  # Validation error


@pytest.mark.asyncio
async def test_create_ticket_missing_fields(client, mock_auth_user):
    """Test creating ticket with missing required fields"""
    with patch('app.get_current_user', return_value=mock_auth_user):
        response = await client.post(
            "/api/tickets",
            json={
                "category": "litellm",
                "title": "Test"
                # Missing description and user_email
            },
            headers={"Authorization": "Bearer test-token"}
        )
        
        assert response.status_code == 422


@pytest.mark.asyncio
async def test_get_ticket_not_found(client, mock_auth_admin):
    """Test accessing non-existent ticket"""
    with patch('app.get_current_user', return_value=mock_auth_admin):
        response = await client.get(
            "/api/admin/tickets/99999",
            headers={"Authorization": "Bearer admin-token"}
        )
        
        assert response.status_code == 404
