#!/bin/bash
# deploy.sh - Deploy IIIS OnCall Agent to AWS Japan server
#
# This script:
# 1. Syncs code to remote server via rsync (excluding .env, .db, .git)
# 2. Installs Python dependencies
# 3. Initializes SQLite database
# 4. Installs and restarts systemd services (autossh tunnel + oncall-agent)
#
# Usage: ./deploy.sh
# Prerequisites: SSH key ~/.ssh/xuw-aws-jp-2026.pem with access to 13.208.212.186
#
set -e

echo "🚀 Deploying OnCall Agent to AWS Japan..."

# Configuration
REMOTE_USER="ec2-user"
REMOTE_HOST="13.208.212.186"
SSH_KEY="$HOME/.ssh/xuw-aws-jp-2026.pem"
REMOTE_DIR="/home/ec2-user/oncall-agent"

# Sync code
echo "📦 Syncing code..."
rsync -avz --progress \
    --exclude '.env' \
    --exclude '*.db' \
    --exclude '__pycache__' \
    --exclude '.git' \
    ./ "$REMOTE_USER@$REMOTE_HOST:$REMOTE_DIR/"

# SSH into remote and setup
echo "🔧 Setting up on remote..."
ssh -i "$SSH_KEY" "$REMOTE_USER@$REMOTE_HOST" << 'ENDSSH'
cd ~/oncall-agent

# Install dependencies
echo "📦 Installing Python packages..."
pip3 install --user -r requirements.txt

# Initialize database
echo "🗄️ Initializing database..."
python3 -c "import asyncio; from database import init_db; asyncio.run(init_db())"

# Copy systemd services
echo "⚙️ Installing systemd services..."
sudo cp autossh-k8s-tunnel.service /etc/systemd/system/
sudo cp oncall-agent.service /etc/systemd/system/
sudo systemctl daemon-reload

# Enable and start services
sudo systemctl enable autossh-k8s-tunnel.service
sudo systemctl enable oncall-agent.service

# Restart services
echo "🔄 Restarting services..."
sudo systemctl restart autossh-k8s-tunnel.service
sleep 2
sudo systemctl restart oncall-agent.service

# Check status
echo ""
echo "📊 Service status:"
sudo systemctl status autossh-k8s-tunnel.service --no-pager
echo ""
sudo systemctl status oncall-agent.service --no-pager

echo ""
echo "✅ Deployment complete!"
echo "🌐 OnCall Agent: https://p0.ai.iiis.co:9445"
echo "📋 Logs: journalctl -u oncall-agent.service -f"
ENDSSH

echo ""
echo "🎉 Done! Check logs with:"
echo "  ssh -i $SSH_KEY $REMOTE_USER@$REMOTE_HOST journalctl -u oncall-agent.service -f"
