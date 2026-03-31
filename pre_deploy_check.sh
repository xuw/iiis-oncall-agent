#!/bin/bash
# pre_deploy_check.sh - Pre-deployment validation checklist
#
# Run this script BEFORE deploying to ensure:
# - All required files are present
# - Python syntax is valid
# - Required secrets are prepared
# - AWS access is working
# - Git working directory is clean (or explicitly acknowledged)
#
# Usage: ./pre_deploy_check.sh
#
set -e

echo "📋 OnCall Agent - Pre-Deployment Checklist"
echo "==========================================="
echo ""

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

check() {
    echo -e "${BLUE}▶${NC} $1"
}

pass() {
    echo -e "  ${GREEN}✓${NC} $1"
}

fail() {
    echo -e "  ${RED}✗${NC} $1"
    exit 1
}

warn() {
    echo -e "  ${YELLOW}!${NC} $1"
}

# 1. Code Structure
check "1. Code Structure"
for file in config.py database.py models.py tools.py agent.py app.py; do
    if [ -f "$file" ]; then
        pass "$file exists"
    else
        fail "$file missing!"
    fi
done

# 2. Static Files
check "2. Static Files"
if [ -d "static" ]; then
    if [ -f "static/index.html" ]; then
        pass "User form exists"
    else
        fail "index.html missing!"
    fi
    
    if [ -f "static/admin.html" ]; then
        pass "Admin panel exists"
    else
        fail "admin.html missing!"
    fi
else
    fail "static/ directory missing!"
fi

# 3. Deployment Scripts
check "3. Deployment Scripts"
for file in deploy.sh oncall-agent.service autossh-k8s-tunnel.service; do
    if [ -f "$file" ]; then
        pass "$file exists"
    else
        warn "$file missing (deployment may fail)"
    fi
done

# 4. Documentation
check "4. Documentation"
for file in README.md DESIGN.md .env.example; do
    if [ -f "$file" ]; then
        pass "$file exists"
    else
        warn "$file missing (recommended)"
    fi
done

# 5. Test Scripts
check "5. Test Scripts"
for file in test_structure.sh acceptance_test.sh; do
    if [ -f "$file" ] && [ -x "$file" ]; then
        pass "$file ready"
    else
        warn "$file missing or not executable"
    fi
done

# 6. Python Syntax Check
check "6. Python Syntax Validation"
for file in *.py; do
    if python3 -m py_compile "$file" 2>/dev/null; then
        pass "$file syntax OK"
    else
        fail "$file has syntax errors!"
    fi
done

# 7. Required Secrets
check "7. Required Secrets (Manual Verification)"
echo ""
echo "  Please verify you have these values ready:"
echo ""
echo "  📌 ONCALL_ANTHROPIC_API_KEY"
echo "     → Direct Anthropic API key (NOT through LiteLLM)"
echo ""
echo "  📌 ONCALL_ALERT_CHAT"
echo "     → Feishu chat ID for escalation notifications"
echo ""
echo "  📌 SSH Key: ~/.ssh/iiis_ai"
echo "     → Private key for iiis jump host access"
echo ""
read -p "  Do you have all these values? (y/n): " confirm
if [ "$confirm" != "y" ]; then
    fail "Please prepare required secrets before deploying"
fi
pass "Required secrets confirmed"

# 8. AWS Access
check "8. AWS Japan Access"
echo ""
echo "  Testing SSH to p0.ai.iiis.co..."
if ssh -i ~/.ssh/xuw-aws-jp-2026.pem -o ConnectTimeout=10 ec2-user@13.208.212.186 exit 2>/dev/null; then
    pass "Can connect to AWS Japan"
else
    fail "Cannot connect to AWS Japan (check SSH key and network)"
fi

# 9. Git Status
check "9. Git Status"
if git status --porcelain | grep -q '^'; then
    warn "Uncommitted changes detected:"
    git status --short | sed 's/^/     /'
    echo ""
    read -p "  Continue anyway? (y/n): " confirm
    if [ "$confirm" != "y" ]; then
        fail "Please commit changes before deploying"
    fi
else
    pass "Working directory clean"
fi

# 10. Dependencies Check
check "10. Dependencies in requirements.txt"
required_pkgs=("fastapi" "uvicorn" "anthropic" "asyncssh" "pydantic" "aiosqlite" "httpx")
for pkg in "${required_pkgs[@]}"; do
    if grep -q "^$pkg" requirements.txt; then
        pass "$pkg listed"
    else
        warn "$pkg not in requirements.txt"
    fi
done

echo ""
echo "==========================================="
echo "📊 Pre-Deployment Summary"
echo "==========================================="
echo ""
echo "✅ All critical checks passed!"
echo ""
echo "🚀 Ready to deploy with:"
echo "   ./deploy.sh"
echo ""
echo "📋 Post-deployment steps:"
echo "   1. SSH to AWS: ssh -i ~/.ssh/xuw-aws-jp-2026.pem ec2-user@p0.ai.iiis.co"
echo "   2. Navigate: cd /opt/oncall-agent"
echo "   3. Run acceptance test: ./acceptance_test.sh"
echo "   4. Check logs: sudo journalctl -u oncall-agent -f"
echo "   5. Test UI: https://p0.ai.iiis.co:9445/oncall/"
echo ""
