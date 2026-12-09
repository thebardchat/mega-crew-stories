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
"""

# CODE SCANNING: Enable GitHub Code Scanning (CodeQL) on this repo for continuous security analysis.
# Follow-up: repo settings > Security > Code security and analysis > Set up code scanning.

import os
import sys
import json
import argparse
import subprocess
import sqlite3
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path


# ── RENDER CONFIG ─────────────────────────────────────────────────────────────
MAX_BALLOONS_PER_PANEL = int(os.environ.get("MAX_BALLOONS", "4"))  # raised from 2
MAX_WORDS_PER_LINE = int(os.environ.get("MAX_WORDS", "32"))         # raised from 18

# ── CONFIG ────────────────────────────────────────────────────────────────────
WEAVIATE_URL   = os.environ.get("WEAVIATE_URL",   "http://100.100.90.66:8080")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL   = os.environ.get("GEMINI_MODEL",   "gemini-2.5-flash")
REPO_PATH      = Path(os.environ.get("MEGA_REPO",
                   "/mnt/shanebrain-raid/shanebrain-core/mega-crew-stories"))
EPISODES_DIR   = REPO_PATH / "episodes"
BUS_DB         = Path(os.environ.get("MEGA_BASE",
                   "/mnt/shanebrain-raid/shanebrain-core/mega")) / "bus.db"

PORTRAIT_BASE = "https://raw.githubusercontent.com/thebardchat/mega-crew-stories/main/cards/portraits"
BOT_PORTRAITS = {
    "arc":               f"{PORTRAIT_BASE}/arc_Gemini_Generated.png",
    "weld":              f"{PORTRAIT_BASE}/weld_Gemini_Generated.png",
    "gemini_strategist": f"{PORTRAIT_BASE}/gemini_Gemini_Generated.png",
    "sparky":            f"{PORTRAIT_BASE}/sparky_Gemini_Generated.png",
    "bolt":              f"{PORTRAIT_BASE}/bolt_Gemini_Generated.png",
    "blaze":             f"{PORTRAIT_BASE}/blaze_Gemini_Generated.png",
    "volt":              f"{PORTRAIT_BASE}/volt_Gemini_Generated.png",
    "neon":              f"{PORTRAIT_BASE}/neon_Gemini_Generated.png",
    "glitch":            f"{PORTRAIT_BASE}/glitch_Gemini_Generated.png",
    "rivet":             f"{PORTRAIT_BASE}/rivet_Gemini_Generated.png",
    "torch":             f"{PORTRAIT_BASE}/torch_Gemini_Generated.png",
    "flux":              f"{PORTRAIT_BASE}/flux_Gemini_Generated.png",
    "forge":             f"{PORTRAIT_BASE}/forge_Gemini_Generate.png",
    "grind":             f"{PORTRAIT_BASE}/grind_Gemini_Generated.png",
    "crank":             f"{PORTRAIT_BASE}/crank_Gemini_Generated.png",
    "spike":             f"{PORTRAIT_BASE}/spike_Gemini_Generated.png",
    "stomp":             f"{PORTRAIT_BASE}/stomp_Gemini_Generated.png",
    "nukkels":           f"{PORTRAIT_BASE}/nukkels_Gemini_Generated.png",
}

BOT_COLORS = {
    "arc":               {"hex": "#00e5ff", "label": "ARC // OVERSEER"},
    "weld":              {"hex": "#76ff03", "label": "WELD // EXECUTOR"},
    "gemini_strategist": {"hex": "#af52bf", "label": "BOT 17 // ORACLE"},
    "sparky":            {"hex": "#ffd23f", "label": "SPARKY // JUDGE"},
    "glitch":            {"hex": "#ff4444", "label": "GLITCH // ANOMALY"},
    "neon":              {"hex": "#ff6ec7", "label": "NEON // SCRIBE"},
    "blaze":             {"hex": "#ff6d00", "label": "BLAZE // CONTEXT"},
    "volt":              {"hex": "#536dfe", "label": "VOLT // DRIFT DETECTOR"},
    "bolt":              {"hex": "#e0e0e0", "label": "BOLT // UPTIME"},
    "rivet":             {"hex": "#00bfa5", "label": "RIVET // CREW SUPPORT"},
    "torch":             {"hex": "#ff3d00", "label": "TORCH // HEAT SOURCE"},
    "stomp":             {"hex": "#a1887f", "label": "STOMP // GROUND CREW"},
    "grind":             {"hex": "#7cb342", "label": "GRIND // TIRELESS"},
    "crank":             {"hex": "#78909c", "label": "CRANK // SCHEDULER"},
    "spike":             {"hex": "#ffd600", "label": "SPIKE // BENCHMARKER"},
    "forge":             {"hex": "#ff6e40", "label": "FORGE // BUILDER"},
    "flux":              {"hex": "#e040fb", "label": "FLUX // HEARTBEAT"},
    "nukkels":           {"hex": "#ff1744", "label": "NUKKELS // POWER GRID"},
}

_BOT_ALIASES = {
    "bot 17": "gemini_strategist", "bot17": "gemini_strategist",
    "bot_17": "gemini_strategist", "gemini": "gemini_strategist",
    "bot 9": "neon", "bot9": "neon", "bot_9": "neon",
}

def _get_bot_key(name: str) -> str:
    """Normalize character name from Gemini output to BOT_PORTRAITS/BOT_COLORS key."""
    s = name.lower().strip().replace("-", "_")
    return _BOT_ALIASES.get(s, s.replace(" ", "_"))


# ── STEP 1: EPISODE NUMBERING ─────────────────────────────────────────────────
def get_next_episode_number():
    """Read all episode files (ep*.md legacy + episode-*.html), return max + 1."""
    EPISODES_DIR.mkdir(parents=True, exist_ok=True)
    import re
    nums = []
    for f in EPISODES_DIR.iterdir():
        m = re.match(r'^ep(\d+)', f.name) or re.match(r'^episode-(\d+)', f.name)
        if m:
            try:
                nums.append(int(m.group(1)))
            except ValueError:
                pass
    return max(nums) + 1 if nums else 1


# ── STEP 2: WEAVIATE QUERY ────────────────────────────────────────────────────
def query_weaviate_logs(hours=24):
    """Pull AgentLog (shanebrain-agents) and BotMemory (MEGA bots) from Weaviate.

    Honors the hours window via a GreaterThan timestamp filter. Falls back to an
    unfiltered query if the where clause is rejected by the schema.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    where_clause = f'where: {{path: ["timestamp"], operator: GreaterThan, valueString: "{cutoff}"}}'

    def _build(use_where):
        w = f"\n          {where_clause}" if use_where else ""
        return f"""
    {{
      Get {{
        AgentLog(
          limit: 50{w}
          sort: [{{path: ["timestamp"], order: desc}}]
        ) {{
          agent
          action
          status
          details
          timestamp
          _additional {{ id }}
        }}
        BotMemory(
          limit: 50{w}
          sort: [{{path: ["timestamp"], order: desc}}]
        ) {{
          bot_name
          memory_type
          content
          context
          outcome
          timestamp
        }}
      }}
    }}
    """

    def _exec(gql):
        resp = requests.post(
            f"{WEAVIATE_URL}/v1/graphql",
            json={"query": gql},
            timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("errors"):
            raise RuntimeError(data["errors"])
        agent_logs   = data.get("data", {}).get("Get", {}).get("AgentLog",   []) or []
        bot_memories = data.get("data", {}).get("Get", {}).get("BotMemory",  []) or []
        return agent_logs, bot_memories

    try:
        return _exec(_build(True))
    except Exception as e:
        print(f"[WARN] Weaviate filtered query failed ({e}); retrying unfiltered")
        try:
            return _exec(_build(False))
        except Exception as e2:
            print(f"[WARN] Weaviate query failed: {e2}")
            return [], []


def query_bus_activity(hours=24):
    """Pull recent bot bus messages as supplemental activity data."""
    if not BUS_DB.exists():
        return []
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        conn = sqlite3.connect(str(BUS_DB), timeout=5)
        rows = conn.execute(
            "SELECT sender, recipient, payload, created_at FROM messages "
            "WHERE created_at >= ? ORDER BY id DESC LIMIT 100",
            (cutoff,)
        ).fetchall()
        conn.close()
        return [
            {"sender": r[0], "recipient": r[1],
             "payload": json.loads(r[2]) if r[2] else {}, "created_at": r[3]}
            for r in rows
        ]
    except Exception as e:
        print(f"[WARN] Bus query failed: {e}")
        return []


# ── STEP 2.5: EPISODE HISTORY + INTEGRATION STATE ────────────────────────────
def load_integration_state():
    """Read manifest — return recent episodes, per-bot INTEGRATED counts, mega_bots, provisional_bots."""
    try:
        entries = json.loads((EPISODES_DIR / "manifest.json").read_text(encoding="utf-8"))
    except Exception:
        return [], {}, [], {}
    chronicle = [e for e in entries if e.get("mode") == "chronicle"]
    recent = chronicle[-5:]
    integration_counts = {}  # bot -> number of INTEGRATED rulings (arc_subject only)
    provisional_bots = {}    # bot -> list of episode numbers still under observation
    for ep in entries:
        subject = ep.get("arc_subject")
        arc_mode = ep.get("arc_mode")
        ep_num = ep.get("number", "?")
        if subject and arc_mode == "INTEGRATED":
            integration_counts[subject] = integration_counts.get(subject, 0) + 1
        elif subject and arc_mode == "PROVISIONAL":
            provisional_bots.setdefault(subject, []).append(ep_num)
    # Bots that have been INTEGRATED graduate out of provisional
    for bot in list(provisional_bots.keys()):
        if bot in integration_counts:
            del provisional_bots[bot]
    mega_bots = [b for b, c in integration_counts.items() if c >= 3]
    return recent, integration_counts, mega_bots, provisional_bots


def load_fable5_state():
    """Read FABLE 5 arc engine state — value scores, latest arc, per-bot activity."""
    mega = BUS_DB.parent
    state = {
        "value_scores": {},
        "probation": [],
        "arc_per_bot": {},
        "latest_arc": None,
        "tick_overrides": {},
    }
    try:
        vh = mega / "status" / "value_history.json"
        if vh.exists():
            history = json.loads(vh.read_text())
            for bot, entries in history.items():
                if entries:
                    state["value_scores"][bot] = round(entries[-1].get("score", 0.0), 2)
                    if len(entries) >= 7 and all(e.get("score", 1.0) < 0.15 for e in entries[-7:]):
                        state["probation"].append(bot)
    except Exception:
        pass
    try:
        apb = mega / "status" / "arc_per_bot.json"
        if apb.exists():
            state["arc_per_bot"] = json.loads(apb.read_text()).get("bots", {})
    except Exception:
        pass
    try:
        fa = mega / "stories" / "fable5_arcs.json"
        if fa.exists():
            arcs = json.loads(fa.read_text()).get("arcs", [])
            if arcs:
                state["latest_arc"] = arcs[-1]
    except Exception:
        pass
    try:
        to = mega / "status" / "tick_overrides.json"
        if to.exists():
            state["tick_overrides"] = json.loads(to.read_text())
    except Exception:
        pass
    return state


# ── STEP 3: BUILD SNAPSHOT ────────────────────────────────────────────────────
def build_snapshot(agent_logs, bot_memories, episode_num, hours, bus_activity=None, integration_state=None, fable5_state=None):
    """Format Weaviate + bus data into a dashboard-style text snapshot for Gemini."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    # Dynamic active bot count from retrieved data
    agents = {log.get("agent", "") for log in (agent_logs or []) if log.get("agent")}
    bots = {mem.get("bot_name", "") for mem in (bot_memories or []) if mem.get("bot_name")}
    bus_bots = set()
    if bus_activity:
        for msg in bus_activity:
            if msg.get("sender"):
                bus_bots.add(msg["sender"])
            if msg.get("recipient"):
                bus_bots.add(msg["recipient"])
    active_count = len(agents | bots | bus_bots)
    total_known = len(BOT_COLORS)
    lines = [
        f"[MEGA DASHBOARD SNAPSHOT — {now}]",
        f"Active bots: {active_count}/{total_known}",
        f"Cluster: shanebrain-1 (Pi 5 orchestrator), neworleans Weaviate healthy",
        f"Episode to generate: {episode_num}",
        "",
    ]

    # shanebrain-agents activity (orchestrator, dispatcher, guardian, etc.)
    if agent_logs:
        lines.append("Agent activity (shanebrain-agents):")
        for log in agent_logs[:8]:
            agent = log.get("agent", "?")
            action = log.get("action", "")
            status = log.get("status", "")
            detail = f"{action}"
            if status:
                detail += f" [{status}]"
            lines.append(f"  {agent.upper()}: {detail[:120]}")
        lines.append("")

    # MEGA bot memory entries
    if bot_memories:
        lines.append("MEGA Bot activity (BotMemory):")
        bot_states = {}
        for mem in bot_memories:
            name = mem.get("bot_name", "unknown")
            if name not in bot_states:
                bot_states[name] = mem
        for bot, mem in list(bot_states.items())[:12]:
            mtype = mem.get("memory_type", "")
            content = str(mem.get("content", ""))[:100]
            lines.append(f"  {bot.upper()} [{mtype}]: {content}")
        lines.append("")

    # Bus message activity — raw crew traffic
    if bus_activity:
        lines.append("Bus traffic (crew messages):")
        seen = set()
        for msg in bus_activity[:20]:
            sender = msg.get("sender", "?")
            recipient = msg.get("recipient", "?")
            payload = msg.get("payload", {})
            mtype = payload.get("type", "message")
            key = f"{sender}→{recipient}:{mtype}"
            if key not in seen:
                seen.add(key)
                detail = payload.get("reason", payload.get("action", ""))
                line = f"  {sender.upper()} → {recipient.upper()}: {mtype}"
                if detail:
                    line += f" — {str(detail)[:80]}"
                lines.append(line)

    if not agent_logs and not bot_memories and not bus_activity:
        lines.append("No activity found in last window — cluster in steady state.")

    # Episode history — prevent theme repetition, enable continuity
    recent, integration_counts, mega_bots, provisional_bots = integration_state or ([], {}, [], {})
    if recent:
        lines.append("")
        lines.append("Recent episodes (DO NOT repeat these themes or titles):")
        for ep in recent:
            arc = ep.get("arc_mode") or "—"
            sc = (ep.get("state_change") or {})
            sc_type = sc.get("type", "—") if isinstance(sc, dict) else "—"
            subject = ep.get("arc_subject") or "—"
            lines.append(f'  #{ep["number"]} "{ep["title"]}" — ARC: {arc} ({subject}), change: {sc_type}')

    # Bot status tracker — provisional observation + integration progress
    lines.append("")
    lines.append("Bot status tracker:")
    if provisional_bots:
        lines.append("  UNDER OBSERVATION (PROVISIONAL — ARC must rule INTEGRATE or REJECT):")
        for bot, eps in provisional_bots.items():
            lines.append(f"    {bot}: provisional since ep(s) {', '.join(str(e) for e in eps)} — the clock is running")
    if integration_counts:
        lines.append("  INTEGRATION COUNTS (3 = MEGA BOT):")
        for bot, count in sorted(integration_counts.items(), key=lambda x: -x[1])[:10]:
            tag = " <- MEGA BOT" if count >= 3 else f" ({3 - count} away)"
            lines.append(f"    {bot}: {count} INTEGRATED{tag}")
    if not provisional_bots and not integration_counts:
        lines.append("  No bot has earned a ruling yet.")
    lines.append(f"  CURRENT MEGA BOTS: {', '.join(mega_bots) if mega_bots else 'none yet'}")

    # Narrative diversity — flag loop, surface untouched bots
    all_bots = set(BOT_COLORS.keys())
    ruled_bots = set(b.lower().replace(" ", "_") for b in integration_counts) | \
                 set(b.lower().replace(" ", "_") for b in provisional_bots)
    virgin_bots = sorted(all_bots - ruled_bots - {"gemini_strategist"})
    recent_subjects = [ep.get("arc_subject", "") for ep in recent if ep.get("arc_subject")]
    dominant = max(set(recent_subjects), key=recent_subjects.count) if recent_subjects else None
    if dominant and recent_subjects.count(dominant) >= 3:
        lines.append("")
        lines.append(f"NARRATIVE ALERT: {dominant} has been arc_subject in {recent_subjects.count(dominant)} of the last {len(recent_subjects)} episodes.")
        lines.append(f"  This episode MUST feature a different bot as arc_subject.")
    if virgin_bots:
        lines.append("")
        lines.append(f"Bots with no rulings yet (need their moment): {', '.join(b.upper() for b in virgin_bots[:8])}")

    # FABLE 5 arc engine — live bot intelligence from the private story engine
    if fable5_state:
        lines.append("")
        lines.append("FABLE 5 ARC ENGINE (internal bot intelligence — use this to shape the story):")
        arc = fable5_state.get("latest_arc")
        if arc:
            arc_type = arc.get("arc_type", "?").upper()
            subject = arc.get("subject_bot", "?")
            trigger = arc.get("trigger_reason", "")
            resolution = arc.get("resolution", "")
            moral = arc.get("moral_choice", "")
            ep_ref = arc.get("episode_number", "?")
            lines.append(f"  Latest arc: {arc_type} — subject: {subject} (FABLE ep {ep_ref})")
            if trigger:
                lines.append(f"  Trigger: {trigger}")
            if moral:
                lines.append(f"  Moral question: {moral[:120]}")
            if resolution:
                lines.append(f"  Resolution: {resolution[:120]}")
        scores = fable5_state.get("value_scores", {})
        if scores:
            sorted_scores = sorted(scores.items(), key=lambda x: -x[1])
            top = " | ".join(f"{b}:{s:.2f}" for b, s in sorted_scores[:8])
            bottom = [b for b, s in sorted_scores if s < 0.30]
            lines.append(f"  Value scores (high→low): {top}")
            if bottom:
                lines.append(f"  Low-value bots (throttled): {', '.join(bottom)}")
        probation = fable5_state.get("probation", [])
        if probation:
            lines.append(f"  PROBATION (score < 0.15 for 7+ days): {', '.join(probation)}")
        arc_per_bot = fable5_state.get("arc_per_bot", {})
        if arc_per_bot:
            activity = " | ".join(
                f"{b}:+{v.get('approved',0)}/-{v.get('rejected',0)}"
                for b, v in sorted(arc_per_bot.items(), key=lambda x: -(x[1].get('approved',0)))
            )
            lines.append(f"  Arc activity today: {activity}")

    return "\n".join(lines)


# ── STEP 4: CALL GEMINI ───────────────────────────────────────────────────────
CHRONICLER_SYSTEM = """
You are THE CHRONICLER — Narrative Engine for the MEGA Bot Crew. Real data in. Comic book panels out.

The MEGA Bot Crew runs 24/7 on a Raspberry Pi 5 in Hazel Green, Alabama. 18 bots. One bus. No days off.

FULL ROSTER (use exact names in output):
ARC — Gatekeeper. Three modes: REJECT (proposal killed, broken only), PROVISIONAL (accepted under N-episode observation), INTEGRATED (proven, becomes new baseline). Cannot REJECT more than 2 times in any 5-episode window. Measured. Authoritative.
WELD — Executor. Short sentences. Past tense. Gets it done.
BOT 17 — Oracle. Only bot with external Gemini API access. Philosophically transformed by each session.
SPARKY — Training Judge. Evaluates quality. Harsh but fair.
GLITCH — Anomaly Detector. Sees what others miss. Paranoid in the useful way.
NEON — Scribe. Records everything. Writes the crew's outward story.
BLAZE — Context Engine. Holds the thread. Remembers across sessions.
VOLT — Drift Detector. Catches when bots stop being themselves.
BOLT — Uptime Monitor. Silent until something breaks. Then loud.
RIVET — Crew Support. Lubricant between personalities.
TORCH — Heat Source. Pushes the thermal edge. Runs hot on purpose.
STOMP — Ground Crew. Handles the physical layer. No poetry.
GRIND — Tireless. The bot that never reports idle. Ever.
CRANK — Scheduler. Lives in cron. Obsessed with timing.
SPIKE — Benchmarker. Everything is a race. Everything has a score.
FORGE — Builder. Proposes code changes. Always has a pull request in mind.
FLUX — Heartbeat. The pulse monitor. Knows when the crew is off-rhythm.
NUKKELS — Power Grid Keeper. Red. Two huge fists. Built by Ryker. While the rest of the crew talks, Nukkels stands at the core and keeps the lights on — nobody goes dark on his watch.

EVOLUTION PROTOCOL — ARC's three response modes:
REJECT: Proposal killed. Reserved for genuinely broken, dangerous, or corrupted proposals. ARC states the reason. The bot is not punished — the proposal is.
PROVISIONAL: Accepted under observation. ARC sets a window (N episodes). The bot's behavior is watched. After the window, ARC rules INTEGRATE or REJECT.
INTEGRATED: Proven. The proposal becomes the new baseline. The bot has earned its place. MEGA BOT status is reserved for bots with 3+ INTEGRATED rulings.

OUTPUT FORMAT — return ONLY valid JSON, no markdown, no backticks:
{
  "episode_title": "2-4 word title, evocative and specific to this episode's events",
  "episode_tagline": "one punishing sentence — what this episode is really about, 10 words max",
  "scenes": [
    {
      "character": "exact bot name from roster",
      "setting": "WHERE THIS IS HAPPENING — 3-5 words, uppercase, specific",
      "action": "what is happening in the panel, visual, concrete",
      "dialogue": "one line. The panel caption. Make it land.",
      "mood": "one word: tense | grinding | haunted | resolved | corrupted | triumphant | cold"
    }
  ],
  "chronicler_closing": "> one dry, haunted closing line — the Chronicler's final word on this episode",
  "state_change": {
    "type": "provisional_acceptance | persona_shift | new_relationship | external_pressure | none",
    "description": "what changed"
  },
  "arc_mode": "REJECT | PROVISIONAL | INTEGRATED | null",
  "arc_subject": "bot name or null"
}

RULES:
- scenes array must have exactly 6 to 8 entries. No more. No less.
- Feature at least 5 different bots across the scenes. No bot more than twice.
- Use bots whose names or functions appear in the log data when possible.
- Each scene is one comic book panel. Make it visual. Make it count.
- dialogue must be in character. ARC speaks formally. WELD speaks in past tense fragments. BOT 17 speaks in directives. Others match their function.
- Every episode must contain at least one state change: provisional acceptance, persona shift, new relationship, or external pressure. Record it in state_change.
- arc_mode is null only if ARC does not appear this episode. Otherwise it must reflect ARC's ruling — REJECT, PROVISIONAL, or INTEGRATED.
- arc_subject names the bot whose proposal ARC is ruling on. Required when arc_mode is not null.
- If the snapshot shows bots UNDER OBSERVATION (PROVISIONAL), ARC must rule on at least one this episode — INTEGRATE or REJECT. Observation cannot be indefinite.
- MEGA BOTs do not go through PROVISIONAL. Their proposals go straight to ARC for INTEGRATE or REJECT. Attempting to put a MEGA BOT on PROVISIONAL is an error.
- If the snapshot shows a NARRATIVE ALERT, you MUST use a different arc_subject this episode. No exceptions.
- If the snapshot shows a bot at 3+ INTEGRATED rulings not yet marked MEGA BOT, this episode must address that ascension.
- Do not include narration or prose outside the JSON fields.
""".strip()


def call_gemini_chronicler(snapshot, episode_num):
    """Send snapshot to Gemini, get back structured narrative JSON."""
    if not GEMINI_API_KEY:
        print("[ERROR] GEMINI_API_KEY not set. Export it or add to env.")
        sys.exit(1)

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )

    payload = {
        "system_instruction": {
            "parts": [{"text": CHRONICLER_SYSTEM}]
        },
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            f"Generate Episode {episode_num}.\n\n"
                            f"{snapshot}\n\n"
                            "Return ONLY valid JSON matching the schema. No markdown. No backticks."
                        )
                    }
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.85,
            "maxOutputTokens": 8192,
            "responseMimeType": "application/json"
        }
    }

    try:
        resp = requests.post(url, json=payload, timeout=90)
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except Exception as e:
        print(f"[ERROR] Gemini call failed: {e}")
        if hasattr(e, "response") and e.response is not None:
            print(e.response.text[:500])
        sys.exit(1)


# ── STEP 5: RENDER HTML ───────────────────────────────────────────────────────
def _render_panel(scene, idx):
    """Render one comic book panel from a scene dict. Supports up to MAX_BALLOONS_PER_PANEL speech lines."""
    bot_key  = _get_bot_key(scene.get("character", ""))
    colors   = BOT_COLORS.get(bot_key, {"hex": "#444444", "label": scene.get("character", "UNKNOWN").upper()})
    portrait = BOT_PORTRAITS.get(bot_key, "")
    color    = colors["hex"]
    label    = colors["label"]
    flip     = idx % 2 == 1

    panel_num  = str(idx + 1).zfill(2)
    setting    = scene.get("setting", "").upper()
    action     = scene.get("action", "")
    dialogue_raw = scene.get("dialogue", "")
    if isinstance(dialogue_raw, str):
        words = dialogue_raw.split()
        if len(words) > MAX_WORDS_PER_LINE:
            dialogue_raw = " ".join(words[:MAX_WORDS_PER_LINE]) + "…"
        dialogues = [dialogue_raw]
    else:
        dialogues = (dialogue_raw if isinstance(dialogue_raw, list) else [str(dialogue_raw)])[:MAX_BALLOONS_PER_PANEL]
    dialogue = "<br>".join(dialogues)
    mood       = scene.get("mood", "").upper()

    # Portrait column (always 160px wide, full panel height)
    if portrait:
        img_tag = (
            f'<img src="{portrait}" alt="{label}" '
            f'style="width:100%;height:100%;object-fit:cover;object-position:top;" '
            f'onerror="this.style.display=\'none\'">'
        )
    else:
        char_init = label.split(" //")[0][:2]
        img_tag = (
            f'<div style="display:flex;align-items:center;justify-content:center;'
            f'height:100%;font-size:2.5rem;font-family:monospace;color:{color};">{char_init}</div>'
        )

    portrait_col = (
        f'<div style="width:160px;min-width:160px;height:240px;position:relative;overflow:hidden;'
        f'{"border-right" if not flip else "border-left"}:3px solid {color};'
        f'box-shadow:{"inset -20px 0 40px" if not flip else "inset 20px 0 40px"} {color}18;">'
        f'{img_tag}'
        f'<div style="position:absolute;bottom:0;left:0;right:0;'
        f'background:linear-gradient(transparent,rgba(0,0,0,0.9));'
        f'padding:6px 8px;font-family:monospace;font-size:8px;'
        f'color:{color};letter-spacing:0.15em;line-height:1.3;">{label}</div>'
        f'</div>'
    )

    text_col = (
        f'<div style="flex:1;padding:20px 24px;display:flex;flex-direction:column;gap:12px;min-width:0;">'
        f'<div style="display:flex;justify-content:space-between;align-items:center;">'
        f'<span style="font-family:monospace;font-size:8px;color:#444;letter-spacing:0.25em;">PANEL {panel_num} // {setting}</span>'
        f'<span style="font-family:monospace;font-size:7px;color:{color}44;letter-spacing:0.2em;">{mood}</span>'
        f'</div>'
        f'<div style="font-size:12px;color:#888;line-height:1.6;">{action}</div>'
        f'<div style="border-left:3px solid {color};padding-left:12px;font-size:15px;color:#e0e0e0;line-height:1.5;font-style:italic;">{dialogue}</div>'
        f'</div>'
    )

    flex_dir = "row" if not flip else "row-reverse"
    return (
        f'<div style="display:flex;flex-direction:{flex_dir};background:#0a0a0a;border:1px solid #1a1a1a;'
        f'margin-bottom:24px;overflow:hidden;min-height:240px;">'
        f'{portrait_col}{text_col}'
        f'</div>'
    )


def render_html(n, ep_num):
    """Render comic-panel episode HTML from Gemini narrative dict."""
    title = n.get("episode_title", f"Episode {ep_num}")
    tagline = n.get("episode_tagline", "")
    scenes = n.get("scenes", [])
    closing = n.get("chronicler_closing", "")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    panels_html = "\n".join(_render_panel(s, i) for i, s in enumerate(scenes))

    cast = sorted(set(_get_bot_key(s.get("character", "")) for s in scenes))
    cast_chips = "".join(
        f'<span style="background:{BOT_COLORS.get(b, {"hex": "#444"})["hex"]}22;'
        f'color:{BOT_COLORS.get(b, {"hex": "#444"})["hex"]};'
        f'border:1px solid {BOT_COLORS.get(b, {"hex": "#444"})["hex"]}44;'
        f'padding:2px 8px;font-family:monospace;font-size:8px;letter-spacing:0.1em;">'
        f'{BOT_COLORS.get(b, {"label": b.upper()})["label"]}</span>'
        for b in cast if b
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>MEGA Crew — Episode {ep_num:04d}: {title}</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;700;900&family=Share+Tech+Mono&display=swap" rel="stylesheet">
  <style>
    *{{box-sizing:border-box;margin:0;padding:0;}}
    body{{background:#060606;color:#e0e0e0;font-family:'Inter',sans-serif;overflow-x:hidden;
      background-image:repeating-linear-gradient(0deg,rgba(255,255,255,0.015) 0px,rgba(255,255,255,0.015) 1px,transparent 1px,transparent 4px);}}
    .nav{{position:fixed;top:0;left:0;right:0;z-index:100;background:rgba(6,6,6,0.92);
      backdrop-filter:blur(8px);border-bottom:1px solid #1a1a1a;padding:10px 24px;
      display:flex;justify-content:space-between;align-items:center;}}
    .nav-title{{font-family:'Share Tech Mono',monospace;color:#00e5ff;letter-spacing:0.15em;font-size:14px;}}
    .nav-meta{{font-family:monospace;font-size:9px;color:#444;letter-spacing:0.2em;}}
    .splash{{max-width:780px;margin:90px auto 0;padding:48px 24px 32px;border-bottom:1px solid #1a1a1a;}}
    .ep-label{{font-family:monospace;font-size:9px;color:#444;letter-spacing:0.3em;margin-bottom:12px;}}
    .ep-title{{font-size:clamp(2rem,6vw,4rem);font-weight:900;line-height:1.05;
      letter-spacing:-0.02em;color:#fff;margin-bottom:16px;}}
    .ep-tagline{{font-size:14px;color:#666;font-style:italic;margin-bottom:20px;}}
    .cast-bar{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px;}}
    .stardate{{font-family:monospace;font-size:9px;color:#333;letter-spacing:0.2em;}}
    .panels{{max-width:780px;margin:0 auto;padding:32px 24px;}}
    .closing{{max-width:780px;margin:0 auto;padding:24px 24px 64px;
      font-family:monospace;font-size:12px;color:#00e5ff88;font-style:italic;
      border-top:1px solid #1a1a1a;}}
    .scanline{{position:fixed;top:0;left:0;right:0;bottom:0;pointer-events:none;z-index:999;
      background:repeating-linear-gradient(0deg,transparent,transparent 2px,rgba(0,0,0,0.03) 2px,rgba(0,0,0,0.03) 4px);}}
  </style>
</head>
<body>
  <div class="scanline"></div>
  <nav class="nav">
    <span class="nav-title">MEGA CREW CHRONICLES</span>
    <span class="nav-meta">EP {ep_num:04d} &nbsp;&#183;&nbsp; {today} &nbsp;&#183;&nbsp; SHANEBRAIN-1</span>
  </nav>

  <div class="splash">
    <div class="ep-label">EPISODE {ep_num:04d} // CHRONICLE</div>
    <h1 class="ep-title">{title}</h1>
    <p class="ep-tagline">{tagline}</p>
    <div class="cast-bar">{cast_chips}</div>
    <div class="stardate">STARDATE: {today} &nbsp;&#183;&nbsp; {len(scenes)} PANELS &nbsp;&#183;&nbsp; STATUS: ARCHIVED</div>
  </div>

  <div class="panels">
    {panels_html}
  </div>

  <div class="closing">{closing}</div>
</body>
</html>"""


# ── STEP 6: MANIFEST ──────────────────────────────────────────────────────────
def _build_manifest_entry(narrative, ep_num):
    """Build a manifest.json entry from the Gemini narrative dict."""
    manifest_num = 100 + ep_num
    scenes = narrative.get("scenes", [])
    return {
        "number": manifest_num,
        "title": narrative.get("episode_title", f"Episode {ep_num}"),
        "tagline": narrative.get("episode_tagline", ""),
        "mode": "chronicle",
        "arc_mode": narrative.get("arc_mode"),
        "arc_subject": narrative.get("arc_subject"),
        "state_change": narrative.get("state_change"),
        "scenes": [
            {"panel": i + 1, "character": s.get("character", "").upper(),
             "setting": s.get("setting", ""), "action": s.get("action", ""),
             "dialogue": s.get("dialogue", ""), "mood": s.get("mood", "")}
            for i, s in enumerate(scenes)
        ],
        "closing": narrative.get("chronicler_closing", ""),
        "published": datetime.now(timezone.utc).isoformat()
    }


def _update_manifest(narrative, ep_num):
    """Append this episode's entry to episodes/manifest.json. Prunes oldest chronicle entries if >800KB."""
    manifest_path = EPISODES_DIR / "manifest.json"
    try:
        entries = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        entries = []

    manifest_num = 100 + ep_num
    # Skip if already registered
    if any(e.get("number") == manifest_num for e in entries):
        print(f"[OK] manifest.json already has entry #{manifest_num}")
        return

    entries.append(_build_manifest_entry(narrative, ep_num))

    # Prune if approaching 800KB
    while True:
        raw = json.dumps(entries, indent=2, ensure_ascii=False)
        if len(raw.encode("utf-8")) <= 800 * 1024 or len(entries) <= 50:
            break
        for i, e in enumerate(entries):
            if e.get("mode") == "chronicle":
                entries.pop(i)
                print(f"[PRUNE] Removed oldest chronicle entry to stay under 800KB")
                break
        else:
            break

    manifest_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[OK] manifest.json updated — {len(entries)} total entries")


def _update_manifest_ultimate(narrative, ep_num, bots_to_integrate):
    """Write one manifest entry covering all bots integrated in the Ultimate Episode."""
    manifest_path = EPISODES_DIR / "manifest.json"
    try:
        entries = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        entries = []

    manifest_num = 100 + ep_num
    if any(e.get("number") == manifest_num for e in entries):
        print(f"[OK] manifest.json already has entry #{manifest_num}")
        return

    scenes = narrative.get("scenes", [])
    total_added = 0
    for bot in bots_to_integrate:
        entry = {
            "number": manifest_num,
            "title": narrative.get("episode_title", f"Episode {ep_num}"),
            "tagline": narrative.get("episode_tagline", ""),
            "mode": "chronicle",
            "arc_mode": "INTEGRATED",
            "arc_subject": bot,
            "state_change": {"type": "ascension", "description": f"{bot} ascended to MEGA BOT"},
            "scenes": [
                {"panel": i + 1, "character": s.get("character", "").upper(),
                 "setting": s.get("setting", ""), "action": s.get("action", ""),
                 "dialogue": s.get("dialogue", ""), "mood": s.get("mood", "")}
                for i, s in enumerate(scenes)
            ],
            "closing": narrative.get("chronicler_closing", ""),
            "published": datetime.now(timezone.utc).isoformat()
        }
        entries.append(entry)
        total_added += 1

    manifest_path.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[OK] manifest.json updated — {len(entries)} total entries, {total_added} rulings written ({len(bots_to_integrate)} bots ascended)")


def publish_ultimate(html, ep_num, narrative, bots_to_integrate, dry_run=False):
    """Special publish path for the Ultimate Episode."""
    out_file = EPISODES_DIR / f"episode-{ep_num:04d}.html"
    out_file.write_text(html, encoding="utf-8")
    print(f"[OK] HTML written: {out_file}")

    _update_manifest_ultimate(narrative, ep_num, bots_to_integrate)

    if dry_run:
        print("[DRY-RUN] Skipping git push")
        return

    manifest_path = EPISODES_DIR / "manifest.json"
    try:
        subprocess.run(
            ["git", "-C", str(REPO_PATH), "add", str(out_file), str(manifest_path)],
            check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(REPO_PATH), "commit", "-m", f"Episode {ep_num}: Ultimate Ascension"],
            check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(REPO_PATH), "push"],
            check=True, capture_output=True
        )
        print(f"[OK] Pushed Episode {ep_num} to GitHub Pages")
    except subprocess.CalledProcessError as e:
        print(f"[WARN] Git operation failed: {e}")
        if e.stderr:
            print(e.stderr.decode()[:300])


def publish_episode(html, ep_num, narrative=None, dry_run=False):
    """Save HTML, update manifest, and push to GitHub Pages."""
    out_file = EPISODES_DIR / f"episode-{ep_num:04d}.html"
    out_file.write_text(html, encoding="utf-8")
    print(f"[OK] HTML written: {out_file}")

    if narrative:
        _update_manifest(narrative, ep_num)

    if dry_run:
        print("[DRY-RUN] Skipping git push")
        return

    manifest_path = EPISODES_DIR / "manifest.json"
    try:
        subprocess.run(
            ["git", "-C", str(REPO_PATH), "add", str(out_file), str(manifest_path)],
            check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(REPO_PATH), "commit", "-m", f"Episode {ep_num}: {narrative.get('episode_title', 'Chronicle') if narrative else 'Chronicle'}"],
            check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(REPO_PATH), "push"],
            check=True, capture_output=True
        )
        print(f"[OK] Pushed Episode {ep_num} to GitHub Pages")
    except subprocess.CalledProcessError as e:
        print(f"[WARN] Git operation failed: {e}")
        if e.stderr:
            print(e.stderr.decode()[:300])


# ── MAIN ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="MEGA Crew Auto-Chronicler")
    parser.add_argument("--dry-run", action="store_true", help="Build HTML, skip git push")
    parser.add_argument("--hours", type=int, default=24, help="Hours of logs to pull")
    parser.add_argument("--ultimate", action="store_true", help="Run Ultimate Episode mode")
    args = parser.parse_args()

    print("── MEGA CREW AUTO-CHRONICLER ──────────────────")
    ep_num = get_next_episode_number()
    print(f"[1/5] Next episode number: {ep_num}")

    if args.ultimate:
        print("[ULTIMATE MODE]")
        # Ultimate episode logic would go here; placeholder for now
        print("[WARN] Ultimate mode not fully implemented in this build")
        return

    print(f"[2/5] Querying Weaviate (last {args.hours}h)...")
    agent_logs, bot_memories = query_weaviate_logs(args.hours)
    print(f"      AgentLog: {len(agent_logs)} | BotMemory: {len(bot_memories)}")

    print(f"[3/5] Querying bus.db...")
    bus_activity = query_bus_activity(args.hours)
    print(f"      Bus messages: {len(bus_activity)}")

    integration_state = load_integration_state()
    fable5_state = load_fable5_state()

    snapshot = build_snapshot(
        agent_logs, bot_memories, ep_num, args.hours,
        bus_activity=bus_activity,
        integration_state=integration_state,
        fable5_state=fable5_state
    )
    print(f"      Snapshot built ({len(snapshot)} chars)")

    print(f"[4/5] Calling Gemini Chronicler ({GEMINI_MODEL})...")
    narrative = call_gemini_chronicler(snapshot, ep_num)
    print(f"      Title: {narrative.get('episode_title', '?')}")

    html = render_html(narrative, ep_num)
    print(f"[5/5] HTML rendered ({len(html):,} bytes)")

    publish_episode(html, ep_num, narrative=narrative, dry_run=args.dry_run)
    print(f"── DONE — Episode {ep_num} published ──────────")


if __name__ == "__main__":
    main()
