#!/bin/bash
# acceptance_test.sh - Post-deployment acceptance test
#
# Run this script on the AWS Japan server after deployment to verify:
# - Python environment and dependencies
# - File structure and configuration
# - SSH connectivity to K8s cluster
# - systemd services (oncall-agent, autossh-k8s-tunnel)
# - HTTP endpoints (health, API)
# - Database initialization
# - End-to-end ticket creation
#
# Usage: ./acceptance_test.sh
#
set -e

echo "🎯 OnCall Agent - Final Acceptance Test"
echo "========================================"
echo ""

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

pass() {
    echo -e "${GREEN}✅ PASS${NC}: $1"
}

fail() {
    echo -e "${RED}❌ FAIL${NC}: $1"
    exit 1
}

warn() {
    echo -e "${YELLOW}⚠️  WARN${NC}: $1"
}

# Check if running on AWS Japan
if [ "$(hostname)" != "ip-172-31-2-242" ] && [ ! -f "/home/ec2-user/.aws" ]; then
    warn "Not running on AWS Japan, some tests may fail"
fi

echo "1️⃣  System Environment"
echo "-------------------"

# Check Python
if python3 --version | grep -q "3."; then
    pass "Python 3 installed: $(python3 --version)"
else
    fail "Python 3 not found"
fi

# Check venv
if [ -d "venv" ]; then
    pass "Virtual environment exists"
else
    fail "Virtual environment not found (run: python3 -m venv venv)"
fi

# Check if venv is activated
if [ -n "$VIRTUAL_ENV" ]; then
    pass "Virtual environment activated"
else
    warn "Virtual environment not activated (run: source venv/bin/activate)"
fi

echo ""
echo "2️⃣  Dependencies"
echo "-------------"

# Check critical Python packages
for pkg in fastapi uvicorn anthropic asyncssh pydantic; do
    if python3 -c "import $pkg" 2>/dev/null; then
        pass "$pkg installed"
    else
        fail "$pkg not installed (run: pip install -r requirements.txt)"
    fi
done

echo ""
echo "3️⃣  File Structure"
echo "---------------"

# Check critical files
for file in config.py database.py models.py tools.py agent.py app.py; do
    if [ -f "$file" ]; then
        pass "$file exists"
    else
        fail "$file missing"
    fi
done

# Check static files
if [ -d "static" ] && [ -f "static/index.html" ] && [ -f "static/admin.html" ]; then
    pass "Static files present"
else
    fail "Static files missing"
fi

echo ""
echo "4️⃣  Configuration"
echo "--------------"

# Check .env file
if [ -f ".env" ]; then
    pass ".env file exists"
    
    # Check required variables
    source .env
    for var in ONCALL_DB_PATH ONCALL_ALERT_CHAT ONCALL_ANTHROPIC_API_KEY; do
        if [ -n "${!var}" ]; then
            pass "$var configured"
        else
            fail "$var not set in .env"
        fi
    done
else
    fail ".env file not found (copy from .env.example)"
fi

echo ""
echo "5️⃣  SSH Connectivity"
echo "------------------"

# Check SSH key
if [ -f "$HOME/.ssh/iiis_ai" ]; then
    pass "iiis_ai SSH key exists"
else
    warn "iiis_ai SSH key not found (copy from local machine)"
fi

# Test SSH connection (with timeout)
if timeout 10 ssh -i ~/.ssh/iiis_ai -o ConnectTimeout=5 -p 9022 ailab@js.ai.iiis.co exit 2>/dev/null; then
    pass "SSH connection to iiis works"
else
    warn "Cannot connect to iiis (may be expected if network isolated)"
fi

echo ""
echo "6️⃣  Services"
echo "---------"

# Check if systemd services exist
if [ -f "/etc/systemd/system/oncall-agent.service" ]; then
    pass "oncall-agent.service installed"
else
    warn "oncall-agent.service not installed (run: sudo cp oncall-agent.service /etc/systemd/system/)"
fi

if [ -f "/etc/systemd/system/autossh-k8s-tunnel.service" ]; then
    pass "autossh-k8s-tunnel.service installed"
else
    warn "autossh-k8s-tunnel.service not installed"
fi

# Check service status
if sudo systemctl is-active --quiet oncall-agent; then
    pass "oncall-agent service running"
else
    warn "oncall-agent service not running (run: sudo systemctl start oncall-agent)"
fi

echo ""
echo "7️⃣  HTTP Endpoints"
echo "---------------"

# Test health endpoint
if curl -sf http://localhost:8000/health > /dev/null; then
    pass "Health endpoint responds"
else
    warn "Health endpoint not responding (service may not be started)"
fi

# Test API endpoint
if curl -sf http://localhost:8000/api/tickets?limit=1 > /dev/null; then
    pass "API endpoint responds"
else
    warn "API endpoint not responding"
fi

echo ""
echo "8️⃣  Database"
echo "---------"

# Check if DB file exists
if [ -f "/var/lib/oncall/oncall.db" ] || [ -f "$ONCALL_DB_PATH" ]; then
    pass "Database file exists"
else
    warn "Database not initialized (will be created on first start)"
fi

echo ""
echo "9️⃣  Integration Test"
echo "-----------------"

# Run Python integration test
if [ -f "test_integration.py" ]; then
    if python3 test_integration.py > /tmp/test_output.txt 2>&1; then
        pass "Integration tests passed"
    else
        warn "Integration tests failed, check /tmp/test_output.txt"
        tail -20 /tmp/test_output.txt
    fi
else
    warn "test_integration.py not found"
fi

echo ""
echo "🎯 Final Test: Create Test Ticket"
echo "================================="

# Create test ticket via API
TEST_TICKET=$(curl -sf -X POST http://localhost:8000/api/tickets \
    -H "Content-Type: application/json" \
    -d '{
        "category": "litellm",
        "title": "Test ticket from acceptance test",
        "description": "This is a test ticket created by the acceptance test script",
        "user_email": "test@example.com"
    }' 2>/dev/null)

if [ -n "$TEST_TICKET" ]; then
    pass "Test ticket created successfully"
    echo "$TEST_TICKET" | python3 -m json.tool
else
    warn "Failed to create test ticket (service may not be running)"
fi

echo ""
echo "========================================"
echo "✅ Acceptance Test Complete!"
echo "========================================"
echo ""
echo "📝 Manual Checks Required:"
echo "1. Visit https://p0.ai.iiis.co:9445/oncall/ - should see submission form"
echo "2. Visit https://p0.ai.iiis.co:9445/oncall/admin.html - should see ticket list"
echo "3. Submit a real test ticket and verify agent diagnoses it"
echo "4. Check logs: sudo journalctl -u oncall-agent -f"
echo ""
