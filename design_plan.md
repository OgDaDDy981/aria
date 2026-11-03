# 🤖 ARIA — Autonomous Responsive Intelligent Agent
## Desktop AI Agent — Implementation Plan v2.0

---

## Architecture Overview

```
User Command → Interpreter → Planner → Executor → Tools → Output
                                           ↕
                                     HITL (when needed)
```

## 3-Layer Tool System

### Layer 1: Built-in Core Tools (hardcoded, tested, reliable)
- File Manager, Office Suite, App Launcher, Browser, System Info, Content Generator

### Layer 2: Dynamic Code Generation (LLM writes + runs scripts)
- For ANY app with a Python library (Spotify, Slack, Gmail, Notion, etc.)
- Agent generates code → installs dependencies (with permission) → runs via code_runner

### Layer 3: PyAutoGUI Fallback (last resort)
- For apps with no API — keyboard/mouse automation

### Layer 4: HITL (Human-in-the-Loop)
- When agent is uncertain, needs info, or task is risky → asks user

## Target Success Rate: ~90-95% with HITL

## Project Structure: ~30 files across core/, models/, tools/, safety/, ui/, memory/
## Estimated Build Time: 3-4 days
## Full details: See implementation code and README.md
