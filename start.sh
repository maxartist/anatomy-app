#!/data/data/com.termux/files/usr/bin/bash
# ── Start the A&P app ─────────────────────────────────────────
APP_DIR="$HOME/anatomy"
cd "$APP_DIR"

# Pull latest code — progress.json / progress.db are local user data, never overwritten
git rm --cached progress.json 2>/dev/null || true
git pull origin main --quiet 2>/dev/null || true

export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

echo ""
echo "========================================="
echo "  Anatomy & Physiology Study App"
echo "  http://localhost:5001"
echo "  Open that URL in Chrome on this phone"
echo "  Press Ctrl+C to stop"
echo "========================================="
echo ""

python web_app.py
