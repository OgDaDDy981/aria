# 🤖 ARIA — Autonomous Responsive Intelligent Agent

A desktop AI agent for Windows 11 that accepts natural language commands and executes real actions on your computer.

## ⚡ Quick Start

### 1. Install Python 3.10+
Download from [python.org](https://python.org) if not installed.

### 2. Install Dependencies
```bash
cd "Agentic Ai"
pip install -r requirements.txt
```

### 3. Run ARIA
```bash
python main.py
```

### 4. Configure API Key
- Select your provider (Gemini / DeepSeek / OpenAI)
- Enter your API key
- Click "Save"
- You're ready!

## 🔑 Getting API Keys

| Provider | Get Key At | Free Tier? |
|---|---|---|
| **Google Gemini** | [aistudio.google.com](https://aistudio.google.com/apikey) | ✅ Yes |
| **DeepSeek** | [platform.deepseek.com](https://platform.deepseek.com) | ✅ Yes (limited) |
| **OpenAI** | [platform.openai.com](https://platform.openai.com/api-keys) | ❌ Paid |

## 💬 Example Commands

```
"Write detailed notes on quantum physics and save as Word doc"
"Create a PowerPoint presentation about AI with 5 slides"
"Open Chrome and search for Python tutorials"
"Create a Python script that calculates compound interest"
"Get my system information"
"List files in my workspace"
"Open Notepad"
```

## 🏗️ Architecture

```
User → Interpreter → Planner → Executor → Tools → Output
                                    ↕
                              HITL (when needed)
```

### 3-Layer Tool System
1. **Built-in Tools** — File manager, Office suite, App launcher, Browser, Code runner
2. **Dynamic Scripts** — LLM generates Python scripts for any app with a library
3. **PyAutoGUI** — Fallback for apps with no API

## 🔐 Safety
- Sandboxed workspace (files only in `./workspace/`)
- Command allowlist/blocklist
- 3-tier permissions: AUTO / ASK / BLOCK
- All actions logged

## 📁 Project Structure
```
├── main.py              # Entry point
├── config.py            # Global configuration
├── core/                # Agent brain (interpreter, planner, executor)
├── models/              # LLM clients (Gemini, DeepSeek, OpenAI)
├── tools/               # Action tools (files, office, browser, etc.)
├── safety/              # Validation and sandboxing
├── ui/                  # CustomTkinter interface
├── memory/              # Logging, history, key storage
└── workspace/           # Agent's sandbox directory
```
