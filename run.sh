#!/data/data/com.termux/files/usr/bin/bash
# ═══════════════════════════════════════════════════════════
#  A&P Study App — Android Shortcut Launcher
#  Works as: bash ~/anatomy/run.sh
#  Also works as a Termux:Widget shortcut
# ═══════════════════════════════════════════════════════════

APP_DIR="$HOME/anatomy"
PORT=5001
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1

# ── Kill any existing instance on port ───────────────────────
OLD=$(lsof -ti :$PORT 2>/dev/null || true)
if [ -n "$OLD" ]; then
  kill -9 $OLD 2>/dev/null || true
  sleep 1
fi

# ── Find app dir (handles flat unzip or normal structure) ─────
if [ ! -f "$APP_DIR/web_app.py" ]; then
  # Try one level deeper
  FOUND=$(find "$APP_DIR" -maxdepth 2 -name "web_app.py" 2>/dev/null | head -1)
  if [ -n "$FOUND" ]; then
    APP_DIR=$(dirname "$FOUND")
  else
    echo "ERROR: web_app.py not found in ~/anatomy"
    echo "Re-run the setup."
    exit 1
  fi
fi

cd "$APP_DIR"

# ── Fix folder structure if files are flat ────────────────────
if [ -f "login.html" ] && [ ! -f "templates/login.html" ]; then
  echo "Fixing folder structure..."
  mkdir -p templates static/images summaries
  mv base.html chapters.html diagrams.html home.html login.html \
     mastered.html prequiz.html quiz.html results.html setup.html \
     stats.html summary.html templates/ 2>/dev/null || true
  mv summary_ch*.json summaries/ 2>/dev/null || true
  mv *.jpeg *.png static/images/ 2>/dev/null || true
  echo "Done."
fi

# ── Install flask if missing ──────────────────────────────────
python -c "import flask" 2>/dev/null || pip install flask --quiet

# ── Open browser automatically ────────────────────────────────
(sleep 2 && am start -a android.intent.action.VIEW \
  -d "http://localhost:$PORT" 2>/dev/null) &

# ── Start server ─────────────────────────────────────────────
echo ""
echo "════════════════════════════════"
echo "  A&P Study App  →  port $PORT"
echo "  http://localhost:$PORT"
echo "  Ctrl+C to stop"
echo "════════════════════════════════"
echo ""

python web_app.py
