const $ = id => document.getElementById(id);
const mode = document.documentElement.dataset.mode;
const web = mode === "password";
let session = "", token = "", busy = false, version, online = false;

function add(parent, tag, text, style = "") {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = style;
    parent.append(el);
    return el;
}

function button(parent, text, action) {
    const el = add(parent, "button", text);
    el.onclick = () => run(action);
    return el;
}

function show(page) {
    for (const section of document.querySelectorAll("section")) {
        section.hidden = section !== page;
        const tab = $(section.id + "-tab");
        if (section.hidden) tab.removeAttribute("aria-current");
        else tab.setAttribute("aria-current", "page");
    }
}

async function request(path, method = "GET", data, headers = {}) {
    const response = await fetch(path, {
        method, mode: "same-origin", credentials: "omit", redirect: "error",
        signal: AbortSignal.timeout(20000),
        headers: {
            "X-PitBlu-Console": "1",
            ...(session && {"X-PitBlu-Session": session}),
            ...(token && {Authorization: "Bearer " + token}),
            ...(data && {"Content-Type": "application/json"}), ...headers
        },
        body: JSON.stringify(data)
    });
    if (response.status === 401) {
        token = session = "";
        online = false;
        $("login").hidden = false;
        $("panel").hidden = $("lock").hidden = true;
        throw Error(web ? "Sign in again. Check your username and password." : "Check the administrator token and try again.");
    }
    if (!response.ok) throw Error(({
        403: "Use the exact address from the installer in a modern browser.",
        409: "State changed or the adapter is busy. Refresh before retrying.",
        422: "Check the range and format of each value.",
        429: "Too many requests. Wait a minute before retrying."
    })[response.status] || "Core could not complete the request. Check local diagnostics.");
    if (path.endsWith("/stream")) {
        await response.body.cancel();
        return "Event stream opened and closed.";
    }
    return response.json();
}

async function run(action, background = false) {
    if (busy) {
        if (!background) $("message").textContent = "Check in progress. Try again in a moment.";
        return;
    }
    busy = true;
    const controls = background ? [] :
        document.querySelectorAll("button:not(#lock):not(#finish):not(nav button), #fields input");
    controls.forEach(el => el.disabled = true);
    if (!background) $("message").textContent = "Checking…";
    try {
        const result = await action();
        if (!background) $("message").textContent = result || "";
    } catch (error) {
        $("message").textContent = error.message + " Check the latest state before retrying.";
    } finally {
        controls.forEach(el => el.disabled = false);
        busy = false;
    }
}

function card(parent, title) {
    const box = add(parent, "article", "");
    add(box, "h2", title);
    return box;
}

function telemetry(box, {device, probes, battery}) {
    const h = device.heartbeat;
    const healthy = h.fresh && h.status === "healthy";
    add(box, "p", "State · " + device.observedState);
    add(box, "p", "Communication · " + h.status, healthy ? "good" : "warn");
    if (h.lastSuccessfulCommunicationAt)
        add(box, "p", "Last reply · " + new Date(h.lastSuccessfulCommunicationAt).toLocaleString());
    const valid = battery?.available && battery.fresh && battery.percentage != null;
    add(box, "p", "Battery · " + (valid ? battery.percentage + "%" : "Unavailable or stale"),
        valid ? "good" : "warn");
    if (battery?.observedAt)
        add(box, "p", "Battery checked · " + new Date(battery.observedAt).toLocaleString());
    if (!probes.length) add(box, "p", "Probes · Awaiting readings");
    else if (healthy && probes.every(p => p.available && p.fresh && p.presence === "absent"))
        add(box, "p", "Connected. Plug in a probe to see a reading.", "good");
    for (const p of probes) {
        const current = p.available && p.fresh;
        const reading = current && p.present && p.temperatureC != null;
        add(box, "p", "Probe " + p.probe + " · " + (reading ? p.temperatureC + " °C" :
            current && p.presence === "absent" ? "Unplugged" : "Unavailable or stale"),
            reading ? "good" : "warn");
    }
}

async function refresh() {
    let state;
    try {
        state = await request("/admin/state");
    } catch (error) {
        $("summary").replaceChildren();
        $("devices").replaceChildren();
        $("mqtt").textContent = "Unavailable";
        throw error;
    }
    const {service, bluetooth, server, devices} = state;
    const simulated = bluetooth.source === "simulated";
    $("adapterHelp").hidden = simulated;
    $("simHelp").hidden = !simulated;
    $("welcome").hidden = devices.length !== 0;
    $("access").textContent = (simulated ? "Simulator selected. All readings are synthetic. " : "") +
        (service.authMode === "token" ? "Integrations use a separate API token. You can skip them." :
            "Every program on the Pi can use the local API without a token.") +
        " Optional connections are under Advanced.";
    const focused = $("devices").contains(document.activeElement) ? document.activeElement.id : "";
    $("summary").replaceChildren();
    $("devices").replaceChildren();
    const core = card($("summary"), "PitBlu Core " + service.version);
    const ready = service.status === "ok";
    add(core, "p", ready ? "Service ready" : "Service degraded", ready ? "good" : "warn");
    if (web) add(core, "p", "Console " + location.origin);
    add(core, "p", "API " + server.bind + " · port " + server.port);
    add(core, "p", server.bind === "0.0.0.0" ? "All IPv4 interfaces" : "API on this Pi only");
    add(core, "p", "API access · " + service.authMode.toUpperCase());
    add(core, "p", "Checked · " + new Date(service.time).toLocaleTimeString());
    const radio = card($("summary"), "Bluetooth · " + bluetooth.source);
    add(radio, "p", bluetooth.connected ? "Link connected" : "No active link",
        bluetooth.connected ? "good" : "warn");
    add(radio, "p", bluetooth.available == null ? "Radio status unknown" :
        bluetooth.available ? "Radio available" : "Radio unavailable");
    $("mqtt").textContent = "Broker · " + service.mqtt.state;
    $("finish").disabled = !devices.some(d => d.device.heartbeat.fresh && d.device.heartbeat.status === "healthy");
    $("finish").title = $("finish").disabled ? "Wait for a healthy reply from the thermometer." : "";
    for (const snapshot of devices) {
        const d = snapshot.device;
        const name = d.friendlyName || d.name || d.model;
        telemetry(card($("summary"), name + " · " + d.deviceId), snapshot);
        const box = card($("devices"), name);
        add(box, "p", d.deviceId + " · " + bluetooth.source);
        telemetry(box, snapshot);
        const active = d.desiredState === "connected";
        for (const action of active ? ["disconnect", "reconnect"] : ["connect"]) {
            button(box, action[0].toUpperCase() + action.slice(1), async () => {
                const op = await request("/api/v1/devices/" + encodeURIComponent(d.deviceId) +
                    "/" + action, "POST");
                await waitFor(op);
            }).id = action + "-" + d.deviceId;
        }
    }
    if (focused) $(focused)?.focus({preventScroll:true});
}

async function waitFor(op) {
    for (let attempt = 0; attempt < 50; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1500));
        const scan = op.kind === "scan";
        const result = await request("/api/v1/" + (scan ? "scans/" : "operations/") +
            encodeURIComponent(op.operationId));
        if (result.status === "failed") {
            await refresh();
            throw Error("Operation failed. Check power, Bluetooth range and other connections.");
        }
        if (result.status === "succeeded") {
            await refresh();
            return result;
        }
    }
    throw Error("Still pending. Check local diagnostics before retrying.");
}

async function scan() {
    $("results").replaceChildren();
    $("message").textContent = "Scanning nearby…";
    const result = await waitFor(await request("/api/v1/scans", "POST", {}));
    if (!result.devices.length) return "Nothing found. Check the adapter and scan again.";
    for (const d of result.devices) {
        const box = card($("results"), d.name || d.model);
        add(box, "p", d.model + " · " + d.discoveryId + (d.rssi == null ? "" : " · " + d.rssi + " dBm"));
        const input = add(add(box, "label", "Thermometer name (optional)"), "input", "");
        input.maxLength = 100;
        button(box, "Connect", async () => {
            const created = await request("/api/v1/devices", "POST", {
                discoveryId: d.discoveryId, friendlyName: input.value.trim() || null, connect: true
            });
            $("results").replaceChildren();
            $("message").textContent = "Registered. Checking communication…";
            await waitFor(created.operation);
            return "Check communication, battery and each probe below.";
        });
    }
}

async function settings() {
    const data = await request("/admin/settings");
    version = data.version;
    const n = data.network;
    $("network").replaceChildren();
    add($("network"), "h2", "Network · " + new Date().toLocaleTimeString());
    if (!n.length) add($("network"), "p", "Network details unavailable");
    for (const route of n) {
        add($("network"), "p", [route.family, route.link || "Link unknown",
            route.medium || "Type unknown", route.ssid, route.interface,
            route.address || "Address unavailable"].filter(Boolean).join(" · "));
        add($("network"), "p", "Router · " + (route.gateway || "Unknown") + " · " +
            (route.reachability || "Reachability unknown"));
    }
    const form = $("fields");
    form.replaceChildren();
    for (const [key, setting] of Object.entries(data.settings)) {
        const label = add(form, "label", setting.description);
        add(label, "p", "Running " + setting.running + " · Saved " + setting.value +
            " · " + setting.source);
        if (key.startsWith("server.") || setting.source === "environment") continue;
        const input = add(label, "input", "");
        Object.assign(input, {name:key, type:"number", step:"any", min:0,
            max:setting.maximum, required:true});
        input.defaultValue = setting.value;
    }
    add(form, "button", "Save changes");
}

$("fields").onsubmit = event => {
    event.preventDefault();
    const values = {};
    for (const input of document.querySelectorAll("#fields input")) {
        if (input.value !== input.defaultValue) values[input.name] = input.valueAsNumber;
    }
    run(async () => {
        if (!Object.keys(values).length) return "No changes.";
        if (Object.values(values).some(v => !(v > 0))) throw Error("Use positive intervals.");
        await request("/admin/settings", "PATCH", {values}, {"If-Match": '"' + version + '"'});
        await settings();
        return "Saved. Restart Core locally to apply.";
    });
};

for (const page of document.querySelectorAll("section")) {
    const tab = add(document.querySelector("nav"), "button", page.querySelector("h1").textContent);
    tab.id = page.id + "-tab";
    tab.onclick = () => show(page);
}
show($("overview"));
$("finish").onclick = () => run(async () => { await refresh(); show($("overview")); });
$("add").onclick = () => show($("thermometers"));
$("scan").onclick = () => run(scan);
$("refresh").onclick = () => run(async () => { await refresh(); await settings(); });
$("stream").onclick = () => run(() => request("/api/v1/events/stream"));
$("lock").onclick = async () => {
    try {
        if (session) await request("/admin/logout", "POST");
    } finally {
        session = token = "";
        location.reload();
    }
};
window.addEventListener("pagehide", () => { session = token = ""; $("token").value = ""; });
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });

async function openConsole() {
    const secret = $("token").value;
    $("token").value = "";
    if (web) {
        const result = await request("/admin/login", "POST",
            {username: $("username").value.trim(), password: secret});
        session = result.session;
    } else token = secret.trim();
    await refresh();
    await settings();
    online = true;
    show($("overview"));
    $("login").hidden = true;
    $("panel").hidden = false;
    $("lock").hidden = mode === "none";
}
if (web) {
    $("userField").hidden = false;
    $("tokenHelp").hidden = true;
    $("secretLabel").textContent = "Console password";
    $("token").autocomplete = "current-password";
    $("token").maxLength = 128;
}
$("enter").onclick = () => run(openConsole);
$("token").onkeydown = event => { if (event.key === "Enter") $("enter").click(); };
if (mode === "none") run(openConsole);
else $("login").hidden = false;
setInterval(() => {
    if (online && !document.hidden)
        run(refresh, true);
}, 10000);
