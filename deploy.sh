#!/bin/bash
set -e

REMOTE_USER="giditalsignage"
REMOTE_HOST="192.168.103.24"
REMOTE_DIR="~/Documents/signage_thumb"

echo "🚀 Deploying test_scraping.py to ${REMOTE_USER}@${REMOTE_HOST}..."
scp test_scraping.py "${REMOTE_USER}@${REMOTE_HOST}:${REMOTE_DIR}/"
echo "✅ Done."
