/* ═══════════════════════════════════════════════════════════════
   ARIA Command Center — Premium Frontend JS
   ═══════════════════════════════════════════════════════════════ */

// State
let isPanelOpen = true;
let isExecuting = false;
let eventSource = null;       // log-stream EventSource (existing)
let taskEventSource = null;   // per-task ReAct SSE stream

// Connection state management
let connectionState = 'CHECKING'; // CHECKING → ONLINE → OFFLINE → RECONNECTING
let heartbeatInterval = null;
let lastHeartbeatSuccess = 0;

// DOM Elements
const inputEl = document.getElementById('prompt-input');
const sendBtn = document.getElementById('send-btn');
const cancelBtn = document.getElementById('cancel-btn');
const chatMessages = document.getElementById('chat-messages');
const sysLogs = document.getElementById('sys-logs');
const execPlanContainer = document.getElementById('execution-plan-container');

// View Switching
function switchView(viewName) {
    document.querySelectorAll('.main-content > div').forEach(el => {
        if(el.id.startsWith('view-')) el.classList.add('hidden');
    });
    
    document.querySelectorAll('.nav-item').forEach(el => {
        el.classList.remove('active');
        if(el.dataset.view === viewName) el.classList.add('active');
    });
    
    const target = document.getElementById(`view-${viewName}`);
    if(target) target.classList.remove('hidden');

    if (viewName === 'settings') {
        loadSettings();
    }
}

// Settings Tabs
document.querySelectorAll('.settings-nav-item[data-tab]').forEach(item => {
    item.addEventListener('click', () => {
        document.querySelectorAll('.settings-nav-item').forEach(el => el.classList.remove('active'));
        item.classList.add('active');
        
        document.querySelectorAll('.settings-section').forEach(el => el.classList.add('hidden'));
        document.getElementById(`tab-${item.dataset.tab}`).classList.remove('hidden');
    });
});

// Sidebar interactions
document.querySelectorAll('.nav-item[data-view]').forEach(item => {
    item.addEventListener('click', () => switchView(item.dataset.view));
});

// Auto-resize textarea
inputEl.addEventListener('input', function() {
    this.style.height = 'auto';
    this.style.height = (this.scrollHeight) + 'px';
    if(this.value.trim() === '') this.style.height = '22px';
});

// Handle enter key to send
inputEl.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
    }
});

sendBtn.addEventListener('click', sendMessage);
if (cancelBtn) cancelBtn.addEventListener('click', cancelExecution);

// Helper for quick action buttons
function setInputValue(val) {
    inputEl.value = val;
    inputEl.focus();
}

function toggleRightPanel() {
    const panel = document.getElementById('right-panel');
    const icon = document.getElementById('panel-toggle-icon');
    
    isPanelOpen = !isPanelOpen;
    if (isPanelOpen) {
        panel.classList.remove('collapsed');
        icon.setAttribute('data-feather', 'chevron-right');
    } else {
        panel.classList.add('collapsed');
        icon.setAttribute('data-feather', 'chevron-left');
    }
    feather.replace();
}

document.querySelector('[data-action="toggle-panel"]').addEventListener('click', toggleRightPanel);

/* ── Server Heartbeat ──────────────────────────────────────── */

let consecutiveHeartbeatFailures = 0;

async function checkServerHealth() {
    try {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        
        const resp = await fetch('/api/status', { signal: controller.signal });
        clearTimeout(timeout);
        
        if (resp.ok) {
            const data = await resp.json();
            consecutiveHeartbeatFailures = 0;
            setConnectionState('ONLINE');
            lastHeartbeatSuccess = Date.now();
            if (data.current_model) {
                const badge = document.getElementById('current-model-display');
                if (badge) badge.textContent = data.current_model;
            }
            return true;
        } else {
            consecutiveHeartbeatFailures++;
        }
    } catch (e) {
        consecutiveHeartbeatFailures++;
    }

    if (consecutiveHeartbeatFailures >= 2) {
        if (connectionState === 'ONLINE') {
            setConnectionState('OFFLINE');
        } else if (connectionState !== 'CHECKING') {
            setConnectionState('RECONNECTING');
        }
    }
    return false;
}

function setConnectionState(state) {
    connectionState = state;
    const indicator = document.getElementById('sys-status-indicator');
    const statusText = document.querySelector('#sys-status-text span');
    const dot = document.querySelector('#sys-status-text .status-dot');
    const banner = document.getElementById('connection-banner');
    const bannerText = document.getElementById('connection-banner-text');
    
    switch (state) {
        case 'ONLINE':
            indicator.className = 'sidebar-status online';
            if (!isExecuting) {
                statusText.textContent = 'Ready';
            }
            if (dot) dot.className = 'status-dot online';
            if (banner) banner.classList.add('hidden');
            break;
        case 'OFFLINE':
            indicator.className = 'sidebar-status error';
            statusText.textContent = 'Offline';
            if (dot) dot.className = 'status-dot offline';
            if (banner) {
                banner.classList.remove('hidden');
                if (bannerText) bannerText.textContent = 'Server disconnected. Attempting to reconnect...';
            }
            break;
        case 'RECONNECTING':
            indicator.className = 'sidebar-status busy';
            statusText.textContent = 'Reconnecting...';
            if (dot) dot.className = 'status-dot reconnecting';
            if (banner) {
                banner.classList.remove('hidden');
                if (bannerText) bannerText.textContent = 'Reconnecting to server...';
            }
            break;
        case 'CHECKING':
            statusText.textContent = 'Connecting...';
            if (dot) dot.className = 'status-dot checking';
            break;
    }
}

// Start heartbeat and live system log stream
checkServerHealth();
setupLogStream();
heartbeatInterval = setInterval(checkServerHealth, 5000);

/* ── Chat Logic ─────────────────────────────────────────────── */

function addMessage(role, content) {
    const welcome = document.getElementById('welcome-message');
    if (welcome) welcome.remove();

    const msgDiv = document.createElement('div');
    msgDiv.className = `message ${role}`;
    msgDiv.style.position = 'relative';
    
    let avatar = role === 'user' ? 'U' : (role === 'system' ? '⚙' : 'A');
    
    // XSS fix: escape HTML FIRST, then apply markdown
    let escaped = content
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    
    let parsed = escaped
        .replace(/```(\w*)\n?([\s\S]*?)```/g, '<pre><code class="lang-$1">$2</code></pre>')
        .replace(/`([^`]+)`/g, '<code>$1</code>')
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/\*(.+?)\*/g, '<em>$1</em>')
        .replace(/^## (.+)$/gm, '<h3>$1</h3>')
        .replace(/^### (.+)$/gm, '<h4>$1</h4>')
        .replace(/^- (.+)$/gm, '<li>$1</li>')
        .replace(/\n/g, '<br>');
    
    const timeStr = new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute: '2-digit' });
    const copyBtn = role !== 'user' ? `<button class="message-copy-btn" onclick="navigator.clipboard.writeText(this.closest('.message').querySelector('.message-body').textContent).then(()=>{this.textContent='Copied!';setTimeout(()=>this.textContent='Copy',1500)})">Copy</button>` : '';
    
    msgDiv.innerHTML = `
        <div class="message-avatar">${avatar}</div>
        <div class="message-body">${parsed}</div>
        ${copyBtn}
        <div class="message-time">${timeStr}</div>
    `;
    
    chatMessages.appendChild(msgDiv);
    chatMessages.scrollTop = chatMessages.scrollHeight;
}

/* ── ReAct Streaming Helpers ───────────────────────────────── */

/**
 * Generic streaming bubble — returns the DOM element so callers can
 * update its content later if needed.
 */
function addStreamMessage(type, content) {
    const welcome = document.getElementById('welcome-message');
    if (welcome) welcome.remove();

    const msgDiv = document.createElement('div');
    // Map type to CSS class(es):  thought | tool-call | tool-result | ai
    const classMap = {
        'thought':     'message ai thought',
        'tool_call':   'message ai tool-call',
        'tool_result': 'message ai tool-result',
        'final_answer':'message ai',
        'error':       'message system',
    };
    msgDiv.className = classMap[type] || 'message ai';

    const avatar = (type === 'error') ? '⚙' : 'A';

    // Parse simple markdown for final_answer / error; leave raw for others
    let body = content;
    if (type === 'final_answer' || type === 'error') {
        body = content
            .replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>')
            .replace(/`(.*?)`/g, '<code>$1</code>')
            .replace(/\n/g, '<br>');
        body = body.replace(/```([\s\S]*?)```/g, '<pre><code>$1</code></pre>');
    }

    msgDiv.innerHTML = `
        <div class="message-avatar">${avatar}</div>
        <div class="message-body">${body}</div>
    `;

    chatMessages.appendChild(msgDiv);
    chatMessages.scrollTop = chatMessages.scrollHeight;
    return msgDiv;
}

/** Thought bubble — dim italic with 🧠 prefix */
function addThoughtBubble(thought) {
    const safe = thought
        .replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/\n/g, '<br>');
    return addStreamMessage('thought', `🧠 ${safe}`);
}

/** Tool-call bubble — monospace with 🔧 prefix */
function addToolCallBubble(tool, params) {
    let paramSummary = '';
    if (params && typeof params === 'object') {
        // Show up to 3 key params, truncate long values
        const entries = Object.entries(params).slice(0, 3);
        paramSummary = entries.map(([k, v]) => {
            let val = typeof v === 'string' ? v : JSON.stringify(v);
            if (val.length > 60) val = val.substring(0, 57) + '...';
            return `<span style="color:var(--text-muted)">${k}:</span> ${val.replace(/</g,'&lt;').replace(/>/g,'&gt;')}`;
        }).join('<br>');
    }

    const body = `🔧 <strong>${tool.replace(/</g,'&lt;').replace(/>/g,'&gt;')}</strong>`
               + (paramSummary ? `<br>${paramSummary}` : '');
    return addStreamMessage('tool_call', body);
}

/** Tool-result bubble — green/red border, truncated output */
function addToolResultBubble(success, output) {
    let display = (output || '').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    if (display.length > 200) {
        display = display.substring(0, 197) + '...';
    }
    display = display.replace(/\n/g, '<br>');

    const prefix = success ? '✅' : '❌';
    const el = addStreamMessage('tool_result', `${prefix} ${display}`);
    el.classList.add(success ? 'success' : 'failure');
    return el;
}

/* ── Task SSE Stream Lifecycle ─────────────────────────────── */

function closeTaskStream() {
    if (taskEventSource) {
        taskEventSource.close();
        taskEventSource = null;
    }
}

function connectTaskStream(taskId) {
    closeTaskStream();                               // clean up any prior stream
    let taskHasFinalAnswer = false;
    let streamRetryCount = 0;

    taskEventSource = new EventSource(`/api/task_stream/${taskId}`);

    taskEventSource.onmessage = (e) => {
        try {
            const evt = JSON.parse(e.data);
            streamRetryCount = 0; // Reset retry counter on valid incoming event

            switch (evt.type) {
                case 'task_created':
                case 'task_started':
                    setExecutionState(true);
                    logSystem('TASK', `Task ${evt.task_id || taskId} started (Model: ${evt.model || 'local'})`, 'info');
                    break;

                case 'planning_started':
                    logSystem('PLANNER', evt.content || 'Formulating execution strategy...', 'info');
                    break;

                case 'planning_completed':
                    if (evt.steps && evt.steps.length > 0) {
                        renderPlan(evt.steps);
                    }
                    break;

                case 'thought':
                    addThoughtBubble(evt.content || '');
                    break;

                case 'tool_started':
                case 'tool_call':
                    addToolCallBubble(evt.tool || 'unknown', evt.params || {});
                    if (evt.step_number) {
                        updateStepStatus(evt.step_number, 'running');
                    }
                    break;

                case 'tool_progress':
                    addThoughtBubble(`⏳ ${evt.message || 'Processing...'}`);
                    break;

                case 'tool_completed':
                case 'tool_result':
                    addToolResultBubble(evt.success !== false, evt.output || evt.error || '');
                    if (evt.step_number) {
                        updateStepStatus(evt.step_number, evt.success !== false ? 'completed' : 'failed');
                    }
                    break;

                case 'tool_failed':
                    addToolResultBubble(false, evt.error || 'Tool execution error');
                    if (evt.step_number) {
                        updateStepStatus(evt.step_number, 'failed');
                    }
                    break;

                case 'recovery_started':
                    addThoughtBubble(`🔄 ${evt.reason || 'Attempting error recovery...'}`);
                    break;

                case 'permission_request':
                case 'approval_required':
                    removeTypingIndicator();
                    showHITLModal({
                        id: evt.id,
                        title: evt.title,
                        message: evt.message,
                        risk_level: evt.risk_level || 'high'
                    });
                    break;

                case 'final_answer':
                    taskHasFinalAnswer = true;
                    removeTypingIndicator();
                    addMessage('ai', evt.content || '');
                    speakJarvis(evt.content || '');
                    break;

                case 'complete':
                case 'task_completed':
                    removeTypingIndicator();
                    closeTaskStream();
                    setExecutionState(false);
                    if (!taskHasFinalAnswer) {
                        const finalMsg = evt.final_output || evt.summary || 'Task completed successfully.';
                        addMessage('ai', finalMsg);
                        speakJarvis(finalMsg);
                        taskHasFinalAnswer = true;
                    }
                    if (evt.error) {
                        showToast('Task finished with warnings', 'warning');
                    } else {
                        logSystem('TASK', evt.summary || 'Completed', 'success');
                        showToast('Task completed', 'success');
                    }
                    break;

                case 'error':
                case 'task_failed':
                    removeTypingIndicator();
                    closeTaskStream();
                    setExecutionState(false);
                    const errMsg = evt.error || evt.content || 'Execution failed';
                    if (!taskHasFinalAnswer) {
                        addMessage('system', `Error: ${errMsg}`);
                    }
                    showToast('Task error', 'error');
                    break;

                case 'task_cancelled':
                    removeTypingIndicator();
                    closeTaskStream();
                    setExecutionState(false);
                    addMessage('system', 'Execution cancelled by user.');
                    showToast('Task cancelled', 'warning');
                    break;

                default:
                    console.log('Task stream event:', evt.type, evt);
            }
        } catch (err) {
            console.error('Task-stream parse error', err);
        }
    };

    taskEventSource.onerror = () => {
        streamRetryCount++;
        // Allow EventSource to auto-reconnect; only close after repeated failures
        if (streamRetryCount > 5 && isExecuting) {
            removeTypingIndicator();
            closeTaskStream();
            if (!taskHasFinalAnswer) {
                addMessage('system', 'Connection to task stream dropped. Check the system log viewer for progress.');
            }
            setExecutionState(false);
            showToast('Stream disconnected', 'warning');
        }
    };
}

/* ── Typing Indicator ──────────────────────────────────────── */

function addTypingIndicator() {
    const msgDiv = document.createElement('div');
    msgDiv.className = 'message ai';
    msgDiv.id = 'typing-indicator';
    msgDiv.innerHTML = `
        <div class="message-avatar">A</div>
        <div class="message-body" style="padding: 0;">
            <div class="typing-indicator">
                <span></span><span></span><span></span>
            </div>
        </div>
    `;
    chatMessages.appendChild(msgDiv);
    chatMessages.scrollTop = chatMessages.scrollHeight;
}

function removeTypingIndicator() {
    const ind = document.getElementById('typing-indicator');
    if (ind) ind.remove();
}

/* ── sendMessage (SSE-aware) ───────────────────────────────── */

async function sendMessage() {
    const text = inputEl.value.trim();
    if (!text || isExecuting) return;
    
    // UI Update
    addMessage('user', text);
    inputEl.value = '';
    inputEl.style.height = '22px';
    
    setExecutionState(true);
    addTypingIndicator();
    
    try {
        // Start streaming logs in background
        setupLogStream();
        
        const response = await fetch('/api/chat', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ command: text })
        });
        
        if (!response.ok) throw new Error('API request failed');
        const data = await response.json();

        /* ── Branch 1: simple synchronous chat reply ───────── */
        if (data.type === 'chat' || data.type === 'clarification') {
            removeTypingIndicator();
            setExecutionState(false);
            addMessage('ai', data.response);
            speakJarvis(data.response);

        /* ── Branch 2: agentic task — open SSE stream ──────── */
        } else if (data.type === 'stream') {
            // The typing indicator stays visible until first
            // 'final_answer' or 'complete' event arrives.
            connectTaskStream(data.task_id);

        /* ── Branch 3: legacy action (backwards-compat) ────── */
        } else if (data.type === 'action') {
            removeTypingIndicator();
            setExecutionState(false);
            if (data.steps && data.steps.length > 0) {
                renderPlan(data.steps);
                data.steps.forEach((s, i) => updateStepStatus(i + 1, s.success ? 'completed' : 'failed'));
            }
            if (data.error) {
                addMessage('system', `Error: ${data.error}`);
            } else {
                addMessage('ai', data.summary || 'Task completed.');
            }

        /* ── Branch 4: error ───────────────────────────────── */
        } else if (data.error) {
            removeTypingIndicator();
            setExecutionState(false);
            addMessage('system', `Error: ${data.error}`);
        } else {
            // Unknown response type — still clean up
            removeTypingIndicator();
            setExecutionState(false);
            addMessage('ai', data.response || JSON.stringify(data));
        }
        
    } catch (err) {
        console.error(err);
        removeTypingIndicator();
        addMessage('system', `Error: ${err.message}`);
        setExecutionState(false);
        showToast('Failed to start task', 'error');
    }
}

function setExecutionState(running) {
    isExecuting = running;
    const statusText = document.querySelector('#sys-status-text span');
    const statusIndicator = document.getElementById('sys-status-indicator');
    const headerStatus = document.getElementById('sys-status-text');
    
    if (running) {
        inputEl.disabled = true;
        sendBtn.classList.add('hidden');
        if (cancelBtn) cancelBtn.classList.remove('hidden');
        statusText.textContent = 'Executing';
        headerStatus.classList.add('executing');
        statusIndicator.className = 'sidebar-status busy';
    } else {
        inputEl.disabled = false;
        sendBtn.classList.remove('hidden');
        if (cancelBtn) cancelBtn.classList.add('hidden');
        if (connectionState === 'ONLINE') {
            statusText.textContent = 'Ready';
        } else if (connectionState === 'OFFLINE') {
            statusText.textContent = 'Offline';
        } else {
            statusText.textContent = 'Reconnecting...';
        }
        headerStatus.classList.remove('executing');
        if (connectionState === 'ONLINE') {
            statusIndicator.className = 'sidebar-status online';
        }
        inputEl.focus();
    }
}

async function cancelExecution() {
    if (!isExecuting) return;
    try {
        closeTaskStream();
        const response = await fetch('/api/cancel', { method: 'POST' });
        const data = await response.json();
        if (data.success) {
            showToast('Task forcefully terminated', 'warning');
            addMessage('system', 'Execution forcefully stopped by user.');
            setExecutionState(false);
            removeTypingIndicator();
        }
    } catch(err) {
        console.error(err);
        showToast('Failed to cancel task', 'error');
    }
}

/* ── Streaming Execution Logs & Plan ────────────────────────── */

function setupLogStream() {
    if (eventSource) {
        return; // already connected
    }
    
    eventSource = new EventSource('/api/stream_logs');
    
    eventSource.onmessage = (e) => {
        try {
            const data = JSON.parse(e.data);
            // data from logger.py is usually { timestamp, category, level, message }
            logSystem(data.category || 'SYSTEM', data.message || '', data.level || 'info');
        } catch (err) {
            console.error("Log parse error", err);
        }
    };
    
    eventSource.onerror = (e) => {
        console.error("SSE Error", e);
        // We don't close it, let it reconnect
    };
}

/* ── UI Rendering Helpers ───────────────────────────────────── */

function renderPlan(steps) {
    execPlanContainer.innerHTML = '';
    
    steps.forEach((step, index) => {
        const div = document.createElement('div');
        div.className = 'exec-step pending';
        div.id = `plan-step-${index + 1}`;
        
        div.innerHTML = `
            <div class="step-icon">${index + 1}</div>
            <div class="step-info">
                <div class="step-title" title="${step.desc || step.description}">${step.desc || step.description}</div>
                <div class="step-detail">${step.tool_name || ''}</div>
            </div>
        `;
        execPlanContainer.appendChild(div);
    });
}

function updateStepStatus(stepNumber, status) {
    const el = document.getElementById(`plan-step-${stepNumber}`);
    if (el) {
        el.className = `exec-step ${status}`;
    }
}

function logSystem(category, message, level = 'info') {
    const div = document.createElement('div');
    div.className = `log-entry ${level}`;
    
    const time = new Date().toLocaleTimeString('en-US', { hour12: false, hour: '2-digit', minute:'2-digit', second:'2-digit' });
    
    // truncate long tool outputs
    let displayMsg = message;
    if (displayMsg.length > 300) {
        displayMsg = displayMsg.substring(0, 300) + '... [truncated]';
    }
    
    // basic HTML escaping
    displayMsg = displayMsg.replace(/</g, '&lt;').replace(/>/g, '&gt;');
    
    div.innerHTML = `
        <span class="log-time">[${time}]</span>
        <span class="log-cat">[${category}]</span>
        <span class="log-msg">${displayMsg}</span>
    `;
    
    sysLogs.appendChild(div);
    sysLogs.scrollTop = sysLogs.scrollHeight;
}

function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.textContent = message;
    
    container.appendChild(toast);
    
    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateX(20px)';
        toast.style.transition = 'all 0.3s ease';
        setTimeout(() => toast.remove(), 300);
    }, 4000);
}

/* ── Settings Logic ─────────────────────────────────────────── */

const PROVIDER_MODELS = {
    'ollama': [
        { val: 'llava', text: 'llava:latest (JARVIS Unified Brain & Vision Multimodal Model)' }
    ]
};

function updateModelSelect(installedModels = [], selectedModel = '') {
    const modelSelect = document.getElementById('model-select');
    if (!modelSelect) return;
    modelSelect.innerHTML = '';
    const list = installedModels.length > 0 ? installedModels : ['llava:latest'];
    list.forEach(m => {
        const opt = document.createElement('option');
        opt.value = m;
        opt.textContent = `${m} (Local Offline AI)`;
        if (selectedModel && (m === selectedModel || m.startsWith(selectedModel))) {
            opt.selected = true;
        }
        modelSelect.appendChild(opt);
    });
    if (!modelSelect.value && modelSelect.options.length > 0) {
        modelSelect.options[0].selected = true;
    }
}

function getSelectedProvider() {
    return 'ollama';
}

async function loadSettings() {
    try {
        const res = await fetch('/api/settings');
        if (!res.ok) return;
        const data = await res.json();
        const model = data.model || 'llava';
        const installed = data.models || [];
        updateModelSelect(installed, model);
        const badge = document.getElementById('current-model-display');
        if (badge) badge.textContent = `ARIA (${model})`;

        const remoteToggle = document.getElementById('setting-remote-enabled');
        if (remoteToggle) remoteToggle.checked = !!data.remote_access_enabled;
        const remoteToken = document.getElementById('setting-remote-token');
        if (remoteToken && data.remote_token) remoteToken.value = data.remote_token;
    } catch (e) {
        console.error('Failed to load settings:', e);
    }
}

async function loadSettingsForProvider(provider) {
    await loadSettings();
}

async function testConnection() {
    const model = document.getElementById('model-select').value;
    showToast(`Testing local model ${model}...`, 'info');
    try {
        const res = await fetch('/api/test_connection', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model })
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || 'Local AI verified!', 'success');
        } else {
            showToast('Connection failed: ' + (data.error || 'Unknown error'), 'error');
        }
    } catch (e) {
        showToast('Network error testing connection: ' + e.message, 'error');
    }
}

async function saveSettings() {
    const model = document.getElementById('model-select').value;
    const remoteToggle = document.getElementById('setting-remote-enabled');
    const remoteToken = document.getElementById('setting-remote-token');

    const payload = {
        model,
        remote_access_enabled: remoteToggle ? remoteToggle.checked : false,
        remote_token: remoteToken ? remoteToken.value.trim() : 'aria-token-1234'
    };

    try {
        const res = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || 'Model set successfully.', 'success');
            await loadSettings();
            switchView('chat');
        } else {
            showToast('Failed to save settings: ' + (data.message || data.error || 'Unknown error'), 'error');
        }
    } catch (e) {
        showToast('Error saving settings: ' + e.message, 'error');
    }
}

// Initial settings load
setTimeout(loadSettings, 500);

/* ── HITL Modal Logic (Real Human-In-The-Loop) ───────────────── */

let currentHitlId = null;

function showHITLModal(data) {
    const modal = document.getElementById('hitl-modal');
    
    document.getElementById('hitl-tool-name').textContent = data.title || "Authorization Request";
    document.getElementById('hitl-tool-params').textContent = typeof data.message === 'string' ? data.message : JSON.stringify(data.message, null, 2);
    document.getElementById('hitl-reasoning').textContent = "This sensitive desktop operation requires your explicit authorization before ARIA proceeds.";
    
    // Set risk badge
    const badge = document.getElementById('hitl-risk-badge');
    badge.className = `hitl-risk ${data.risk_level || 'high'}`;
    const icon = data.risk_level === 'high' ? 'alert-octagon' : 'alert-triangle';
    badge.innerHTML = `<i data-feather="${icon}" style="width: 12px; height: 12px;"></i> ${data.risk_level === 'high' ? 'High' : 'Medium'} Risk Action`;
    feather.replace();
    
    currentHitlId = data.id;
    modal.classList.remove('hidden');
}

async function resolveHITL(approved) {
    if (!currentHitlId) return;
    const reqId = currentHitlId;
    currentHitlId = null;
    
    document.getElementById('hitl-modal').classList.add('hidden');
    
    try {
        const resp = await fetch('/api/permission_response', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                id: reqId,
                approved: approved
            })
        });
        const resData = await resp.json();
        logSystem('hitl', `User ${approved ? 'approved' : 'rejected'} operation (${reqId})`, approved ? 'success' : 'warning');
        showToast(approved ? 'Action Authorized' : 'Action Denied', approved ? 'success' : 'warning');
    } catch(err) {
        console.error(err);
        showToast('Failed to deliver authorization decision', 'error');
    }
}

// Clear history
document.querySelector('[data-action="clear-history"]').addEventListener('click', () => {
    chatMessages.innerHTML = '';
    sysLogs.innerHTML = '';
    execPlanContainer.innerHTML = '<div class="step-detail" style="text-align: center; margin-top: 10px;">Awaiting task...</div>';
    showToast('Context and logs cleared.', 'info');
    
    // Inform backend to reset session
    fetch('/api/reset', { method: 'POST' }).catch(console.error);
});

/* ── Aurora Background ─────────────────────────────────────── */

(function initAurora() {
    const canvas = document.getElementById('aurora-bg');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    
    function resize() {
        canvas.width = window.innerWidth;
        canvas.height = window.innerHeight;
    }
    resize();
    window.addEventListener('resize', resize);
    
    let time = 0;
    const blobs = [
        { x: 0.3, y: 0.2, r: 300, color: 'rgba(124, 58, 237, 0.08)', speed: 0.0003 },
        { x: 0.7, y: 0.6, r: 350, color: 'rgba(59, 130, 246, 0.06)', speed: 0.0004 },
        { x: 0.5, y: 0.8, r: 280, color: 'rgba(167, 139, 250, 0.05)', speed: 0.0005 },
    ];
    
    function draw() {
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        time++;
        
        blobs.forEach(blob => {
            const x = (blob.x + Math.sin(time * blob.speed) * 0.15) * canvas.width;
            const y = (blob.y + Math.cos(time * blob.speed * 0.8) * 0.1) * canvas.height;
            
            const gradient = ctx.createRadialGradient(x, y, 0, x, y, blob.r);
            gradient.addColorStop(0, blob.color);
            gradient.addColorStop(1, 'transparent');
            
            ctx.fillStyle = gradient;
            ctx.fillRect(0, 0, canvas.width, canvas.height);
        });
        
        requestAnimationFrame(draw);
    }
    draw();
})();

/* ── Keyboard Shortcuts ────────────────────────────────────── */

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && isExecuting) {
        cancelExecution();
    }
});

/* ── JARVIS Voice & Speech System ────────────────────────────── */
let jarvisVoiceEnabled = true;
let speechRecognizer = null;
let isRecognizing = false;

function toggleJarvisVoice() {
    jarvisVoiceEnabled = !jarvisVoiceEnabled;
    const btnText = document.getElementById('jarvis-voice-text');
    const btn = document.getElementById('jarvis-voice-btn');
    if (btnText) btnText.textContent = jarvisVoiceEnabled ? 'Voice: ON' : 'Voice: OFF';
    if (btn) {
        btn.style.color = jarvisVoiceEnabled ? '#00d2ff' : '#888';
        btn.style.borderColor = jarvisVoiceEnabled ? 'rgba(0, 210, 255, 0.3)' : 'rgba(255, 255, 255, 0.1)';
    }
    if (!jarvisVoiceEnabled && window.speechSynthesis) {
        window.speechSynthesis.cancel();
    }
    showToast(jarvisVoiceEnabled ? "JARVIS voice feedback enabled." : "JARVIS voice muted.", "info");
}

function speakJarvis(text) {
    if (!jarvisVoiceEnabled || !window.speechSynthesis) return;
    try {
        window.speechSynthesis.cancel();
        let clean = (text || "")
            .replace(/```[\s\S]*?```/g, "Code output generated.")
            .replace(/`([^`]+)`/g, "$1")
            .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
            .replace(/[*#_~>]/g, "")
            .replace(/https?:\/\/\S+/g, "")
            .trim();
        if (!clean) return;
        if (clean.length > 250) {
            clean = clean.substring(0, 250) + "... Task complete, sir.";
        }

        const utterance = new SpeechSynthesisUtterance(clean);
        utterance.rate = 1.05;
        utterance.pitch = 0.95;
        const voices = window.speechSynthesis.getVoices();
        const jarvisVoice = voices.find(v => v.lang.startsWith("en") && (v.name.includes("UK") || v.name.includes("Male") || v.name.includes("George") || v.name.includes("David"))) || voices.find(v => v.lang.startsWith("en"));
        if (jarvisVoice) utterance.voice = jarvisVoice;

        window.speechSynthesis.speak(utterance);
    } catch (e) {
        console.warn("Speech synthesis error:", e);
    }
}

function toggleSpeechRecognition() {
    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
        showToast("Speech recognition requires Google Chrome or Microsoft Edge.", "error");
        return;
    }

    const micBtn = document.getElementById('mic-btn');

    if (isRecognizing && speechRecognizer) {
        try { speechRecognizer.stop(); } catch(e) {}
        isRecognizing = false;
        if (micBtn) {
            micBtn.style.background = 'rgba(0, 210, 255, 0.1)';
            micBtn.style.color = '#00d2ff';
        }
        return;
    }

    try {
        speechRecognizer = new SpeechRecognition();
        speechRecognizer.lang = 'en-US';
        speechRecognizer.continuous = false;
        speechRecognizer.interimResults = true;

        speechRecognizer.onstart = () => {
            isRecognizing = true;
            if (micBtn) {
                micBtn.style.background = 'rgba(255, 60, 60, 0.2)';
                micBtn.style.color = '#ff5555';
            }
            showToast("Listening... Speak your command, sir.", "info");
        };

        speechRecognizer.onresult = (event) => {
            let transcript = "";
            for (let i = event.resultIndex; i < event.results.length; ++i) {
                transcript += event.results[i][0].transcript;
            }
            const input = document.getElementById('prompt-input');
            if (input) input.value = transcript;
        };

        speechRecognizer.onerror = (event) => {
            console.error("Speech error:", event.error);
            isRecognizing = false;
            if (micBtn) {
                micBtn.style.background = 'rgba(0, 210, 255, 0.1)';
                micBtn.style.color = '#00d2ff';
            }
            if (event.error !== 'no-speech') {
                showToast("Microphone error: " + event.error, "error");
            }
        };

        speechRecognizer.onend = () => {
            isRecognizing = false;
            if (micBtn) {
                micBtn.style.background = 'rgba(0, 210, 255, 0.1)';
                micBtn.style.color = '#00d2ff';
            }
            const input = document.getElementById('prompt-input');
            if (input && input.value.trim().length > 1) {
                executePrompt();
            }
        };

        speechRecognizer.start();
    } catch (e) {
        console.error("Failed to start speech recognition:", e);
        isRecognizing = false;
        if (micBtn) {
            micBtn.style.background = 'rgba(0, 210, 255, 0.1)';
            micBtn.style.color = '#00d2ff';
        }
    }
}
