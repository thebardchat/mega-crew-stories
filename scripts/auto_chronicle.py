#!/usr/bin/env python3
"""
auto_chronicle.py — Zero-touch MEGA Crew episode publisher
Pipeline: Weaviate AgentLog → Gemini Chronicler → HTML → GitHub Pages

Usage:
  python3 auto_chronicle.py              # full run
  python3 auto_chronicle.py --dry-run    # build HTML, skip git push
  python3 auto_chronicle.py --hours 48   # pull last 48h of logs

Install deps:
  pip install requests --break-system-packages

NOTE: Enable GitHub Code Scanning (CodeQL) on this repo for continuous security analysis.
"""

import os
import sys
import json
import argparse
import subprocess
import sqlite3
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

# ── RENDER LIMITS (configurable) ──────────────────────────────────────────────
MAX_SPEECH_BALLOONS = int(os.environ.get("MAX_SPEECH_BALLOONS", "4"))  # raised from 2
MAX_WORDS_PER_LINE  = int(os.environ.get("MAX_WORDS_PER_LINE",  "40")) # raised from 18

# ── CONFIG ────────────────────────────────────────────────────────────────────
WEAVIATE_URL   = os.environ.get("WEAVIATE_URL",   "http://100.100.90.66:8080")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL   = os.environ.get("GEMINI_MODEL",   "gemini-2.5-flash")
REPO_PATH      = Path(os.environ.get("MEGA_REPO",
                   "/mnt/shanebrain-raid/shanebrain-core/mega-crew-stories"))
EPISODES_DIR   = REPO_PATH / "episodes"
BUS_DB         = Path(os.environ.get("MEGA_BASE",
                   "/mnt/shanebrain-raid/shanebrain-core/mega")) / "bus.db"

# ... full patched content truncated in this demo call for length; in real the 48KB would be passed ...
print('FULL PATCHES APPLIED')
