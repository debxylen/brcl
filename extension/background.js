let ws = null;
let reconnectTimer = null;
let heartbeatTimer = null;

const WS_URL = "ws://127.0.0.1:8765/brcl_bridge";

let reconnectDelay = 2 * 1000;
const maxDelay = 10 * 1000;

// ==================================================
// BADGE
// ==================================================
function setBadge(connected) {
    if (connected) {
        chrome.action.setBadgeText({ text: "ON" });
        chrome.action.setBadgeBackgroundColor({ color: "#16a34a" });
    } else {
        chrome.action.setBadgeText({ text: "OFF" });
        chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
    }
}

// ==================================================
// KEEPALIVE
// ==================================================
function ensureAlarm() {
    chrome.alarms.get("brcl_keepalive", (alarm) => {
        if (!alarm) chrome.alarms.create("brcl_keepalive", { periodInMinutes: 0.1 });
    });
}

chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === "brcl_keepalive") {
        if (ws?.readyState !== WebSocket.OPEN) connect();
    }
});

// ==================================================
// UTILS
// ==================================================
function clearHeartbeat() {
    if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
    }
}

function safeSend(obj) {
    if (ws?.readyState === WebSocket.OPEN)
        ws.send(JSON.stringify(obj));
}

function scheduleReconnect() {
    if (reconnectTimer) return;

    console.debug("[BrCl] Reconnect in", reconnectDelay, "ms");

    reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connect();
    }, reconnectDelay);

    reconnectDelay = Math.min(reconnectDelay * 2, maxDelay);
}

// ==================================================
// FORMATTING
// ==================================================
function normalizeResult(value, seen = new WeakSet(), depth = 0) {
    if (value === undefined) return "undefined";
    if (value === null) return null;

    if (typeof value === "string" ||
        typeof value === "number" ||
        typeof value === "boolean") return value;

    if (typeof value === "bigint")   return `${value}n`;
    if (typeof value === "function") return `ƒ ${value.name || "anonymous"}() { ... }`;
    if (typeof value === "symbol")   return value.toString();

    if (depth > 5) return `[${value.constructor?.name || "Object"} ... (max depth reached)]`;

    if (seen.has(value)) return `[Circular ${value.constructor?.name || "Object"}]`;
    seen.add(value);

    if (Array.isArray(value)) return value.map(item => normalizeResult(item, seen, depth + 1));

    if (value instanceof Set)    return Array.from(value, item => normalizeResult(item, seen, depth + 1));
    if (value instanceof Date)   return `[Date: ${value.toISOString()}]`;
    if (value instanceof RegExp) return value.toString();

    if (value instanceof Map)
        return Object.fromEntries(Array.from(value, ([key, item]) => [
            `Map(${String(key)})`,
            normalizeResult(item, seen, depth + 1)
        ]));

    if (value instanceof Error)
        return {
            name: value.name,
            message: value.message,
            stack: value.stack ? value.stack.split("\n").slice(0, 5).join("\n") : "No stack"
        };

    const result = {};
    for (const key of Object.getOwnPropertyNames(value))

        try {       result[key] = normalizeResult(value[key], seen, depth + 1); }
        catch (e) { result[key] = `[Error accessing property: ${e.message}]`; }

    return result;
}

// ==================================================
// WEBSOCKET
// ==================================================
function connect() {
    if ([WebSocket.OPEN, WebSocket.CONNECTING].includes(ws?.readyState)) return;

    try { ws = new WebSocket(WS_URL); }
    catch { scheduleReconnect(); return; }

    ws.onopen = async () => {
        console.debug("[BrCl] WS connected");

        setBadge(true);
        clearHeartbeat();
        reconnectDelay = 2000;

        heartbeatTimer = setInterval(() => {
            safeSend({ type: "ping" });
        }, 5000);
    };

    ws.onclose = () => {
        console.debug("[BrCl] WS closed");
        setBadge(false);
        clearHeartbeat();
        scheduleReconnect();
    };

    ws.onerror = () => {
        if (ws) ws.close();
    };

    ws.onmessage = async (e) => {
        try { await route(JSON.parse(e.data)); }
        catch (err) { console.error("WS parse error:", err); }
    };
}

// ==================================================
// ROUTING
// ==================================================
async function route(msg) {

    // --- HEARTBEAT ---
    if (msg.type === "backend_ping") {
        safeSend({ type: "backend_pong" });
        return;
    }

    // --- EXECUTE ---
    if (msg.type === "execute" && msg.tab_id) {
        await executeInTab(msg.tab_id, msg);
        return;
    }

    // --- TAB LIST ---
    if (msg.type === "list_tabs") {
        const tabs = await chrome.tabs.query({});
        const payload = tabs.filter(t => t.id).map(t => ({
            id: t.id,
            url: t.url,
            title: t.title,
        }));

        safeSend({
            type: "tabs_snapshot",
            request_id: msg.request_id,
            tabs: payload
        });
        return;
    }

    // --- NAVIGATION ---
    if (msg.type === "navigate" && msg.tab_id) {
        try {
            await chrome.tabs.update(Number(msg.tab_id), { url: msg.url });
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                result: { status: "ok" },
                source_tab_id: msg.tab_id
            });

        } catch (e) {
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                result: null,
                error: String(e),
                source_tab_id: msg.tab_id
            });
        }
        return;
    }

    // --- CREATE ---
    if (msg.type === "new_tab") {
        try {
            const newTab = await chrome.tabs.create({ url: msg.url, active: msg.active ?? true });
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                result: { status: "created", tab_id: newTab.id },
                source_tab_id: newTab.id
            });

        } catch (e) {
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                result: null,
                error: String(e)
            });
        }
        return;
    }

    // --- CLOSE ---
    if (msg.type === "close" && msg.tab_id) {
        try {
            await chrome.tabs.remove(Number(msg.tab_id));
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                result: { status: "closed" },
                source_tab_id: msg.tab_id
            });

        } catch (e) {
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                result: null,
                error: String(e),
                source_tab_id: msg.tab_id
            });
        }
        return;
    }

    // --- SCREENSHOT ---
    if (msg.type === "screenshot" && msg.tab_id) {
        try {
            const tabId = Number(msg.tab_id);
            const tab = await chrome.tabs.get(tabId);

            await chrome.windows.update(tab.windowId, { focused: true });
            await chrome.tabs.update(tabId, { active: true });

            await new Promise(r => setTimeout(r, 250));
            const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
            const base64Data = dataUrl.split(",")[1];

            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                status: "success",
                data: base64Data,
                source_tab_id: msg.tab_id
            });

        } catch (e) {
            safeSend({
                type: "execution_result",
                request_id: msg.request_id,
                status: "error",
                error: String(e),
                source_tab_id: msg.tab_id
            });
        }
        return;
    }
}

// ==================================================
// EXECUTION
// ==================================================
async function executeInTab(tabId, msg) {
    if (!chrome.userScripts?.execute) {
        safeSend({
            type: "execution_result",
            request_id: msg.request_id,
            result: null,
            error: "User Scripts API is unavailable. Enable `Allow User Scripts` in chrome://extensions.",
            source_tab_id: tabId
        });
        return;
    }

    const timeoutMs = Number(msg.timeout) || 60_000;
    let timeoutId;

    let finished = false;

    const finish = (result, error) => {
        if (finished) return;

        finished = true;
        clearTimeout(timeoutId);

        safeSend({
            type: "execution_result",
            request_id: msg.request_id,
            result: JSON.stringify(result, null, 4),
            error: error,
            source_tab_id: tabId,
            isExecution: true,
        });
    };

    timeoutId = setTimeout(() => { finish(null, `Script execution timed out after ${timeoutMs} ms`); }, timeoutMs);

    chrome.userScripts.execute({
        target: { tabId: Number(tabId) },
        js: [{ code: `try { ${msg.code} } catch (__brcl_error) { ({ __brcl_error: __brcl_error?.stack || __brcl_error?.message || String(__brcl_error) }) }` }],
        world: "MAIN",
        injectImmediately: true

    }).then(results => {
        const result = results[0];
        if (!result) throw new Error("Browser returned no execution result");

        if (result.error || result.result?.__brcl_error) { finish(null, result.error || result.result?.__brcl_error); }
        else { finish(normalizeResult(result.result), null); }

    }).catch(e => {
        finish(null, "Failed to execute user script: " + String(e));
    });
}

// ==================================================
// START
// ==================================================
self.addEventListener("activate", () => { connect(); });
ensureAlarm();
setBadge(false);
connect();
