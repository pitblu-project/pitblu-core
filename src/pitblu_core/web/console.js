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
        clearPrivate();
        throw Error(web ? "Sign in again. Check your username and password." : "Check the administrator token and try again.");
    }
    if (!response.ok) throw Error(({
        403: path === "/admin/control" ? "Check your current console password." : "Use the exact address from the installer in a modern browser.",
        409: "Check the saved settings and adapter availability before retrying.",
        422: data?.action === "password" ? "Use a different password of 15 to 128 characters. Both entries must match." :
            "Check the range and format of each value.",
        503: "The gateway could not complete this action. Check local permissions and service status.",
        429: "Too many requests. Wait a minute before retrying."
    })[response.status] || "pitblu-core could not complete the request. Check local diagnostics.");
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
    if (!background) $("message").textContent = "Checking…";
    try {
        const result = await action();
        if (!background) $("message").textContent = result || "";
    } catch (error) {
        $("message").textContent = error.message + " Check the latest state before retrying.";
    } finally {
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
    if (box !== $("grill") && battery?.observedAt)
        add(box, "p", "Battery checked · " + new Date(battery.observedAt).toLocaleString());
    if (!probes.length) add(box, "p", "Probes · Awaiting readings");
    else if (healthy && probes.every(p => p.available && p.fresh && p.presence === "absent"))
        add(box, "p", "Connected. Plug in a probe to see a reading.", "good");
    const readings = add(box, "div", "", "probes");
    for (const p of probes) {
        const current = p.available && p.fresh;
        const reading = current && p.present && p.temperatureC != null;
        add(readings, "p", "Probe " + p.probe + " · " + (reading ? p.temperatureC + " °C" :
            current && p.presence === "absent" ? "Unplugged" : "Unavailable or stale"),
            reading ? "good" : "warn");
    }
}

let gateway = {}, pending, deadline, lastNetwork = 0;
function verifyChange(state) {
    if (!pending) return;
    const {boot, invocation, action} = pending;
    const {gateway: current, service} = state;
    if (!current.managed || service.status !== "ok" || current.invocation === invocation ||
        (action === "restart" ? current.boot !== boot : current.boot === boot)) return;
    clearTimeout(deadline);
    $("pending").textContent = (action === "restart" ? "Service restart" : "Reboot") +
        " verified. The service is healthy.";
    pending = null;
}

function facts(parent, pairs) {
    const list = add(parent, "dl", "");
    for (const [name, value] of pairs) {
        add(list, "dt", name);
        add(list, "dd", value || "Unknown");
    }
}

function network(routes) {
    lastNetwork = Date.now();
    $("lan").replaceChildren();
    $("ipv6").textContent = "IPv6 details unavailable";
    if (!routes.length) add($("lan"), "p", "Details unavailable");
    for (const r of routes) {
        if (r.family === "IPv6") {
            $("ipv6").textContent = ["IPv6", r.interface, r.link, r.address, r.gateway, r.reachability]
                .filter(Boolean).join(" · ");
            continue;
        }
        add($("lan"), "span", r.link || "Link unknown", "badge" + (r.link === "Connected" ? " good" : ""));
        const rows = [["Interface", [r.medium, r.interface].filter(Boolean).join(" · ")]];
        if (r.medium === "Wi-Fi") rows.push(["Wi-Fi name", r.ssid]);
        rows.push(["IPv4", r.address]);
        if (r === routes[0]) rows.push(["Gateway", r.gateway], ["Reachability", r.reachability]);
        facts($("lan"), rows);
    }
}

async function refresh() {
    let state;
    try {
        state = await request("/admin/state");
    } catch (error) {
        for (const key of ["pi", "grill", "devices", "mqtt", "lan"]) $(key).textContent = "Unavailable";
        $("control").hidden = true;
        $("checked").textContent = "Cannot reach pitblu-core";
        lastNetwork = 0;
        throw error;
    }
    const {service, bluetooth, server, devices} = state;
    gateway = state.gateway;
    verifyChange(state);
    const simulated = bluetooth.source === "simulated";
    const power = service.host.bluetoothPowered;
    $("source").textContent = simulated ? "Simulator · synthetic readings" : "Physical thermometer mode";
    $("checked").textContent = "pitblu-core " + service.version + " · Checked " + new Date(service.time).toLocaleTimeString();
    $("adapterHelp").hidden = simulated;
    $("simHelp").hidden = !simulated;
    $("welcome").hidden = devices.length !== 0;
    $("access").textContent = (simulated ? "All readings are synthetic. " : "") +
        "Check integration access under Advanced. You can skip this step.";
    $("pi").replaceChildren();
    const ready = service.status === "ok";
    add($("pi"), "span", ready ? "Service ready" : "Service degraded", ready ? "badge good" : "badge warn");
    facts($("pi"), [["Hostname", gateway.hostname], ["Model", gateway.model], ["System", gateway.system],
        [web ? "Console IPv4" : "Local address", location.hostname], ["Port", location.port || (web ? "443" : "80")],
        ["Bluetooth", power == null ? "Unknown" : power ? "On" : "Off"]]);
    $("mqtt").textContent = "Broker state · " + service.mqtt.state;
    $("apiInfo").textContent = server.bind + " · port " + server.port +
        (server.bind === "0.0.0.0" ? " · all IPv4 interfaces" : " · loopback only") +
        " · " + service.authMode.toUpperCase();
    $("stream").disabled = !state.apiEnabled;
    $("rotate").hidden = !web || service.authMode !== "token";
    $("tokenNote").textContent = service.authMode === "token" ?
        "The API token is separate from your console password." :
        "NONE allows local programs to use the enabled API without a token.";
    $("control").hidden = $("password").hidden = !web;
    $("localOnly").hidden = web;
    $("bluetooth").disabled = !gateway.managed || simulated || gateway.simulatorOnly || !gateway.radioClear || power !== false;
    $("restart").disabled = !gateway.managed || !!pending;
    $("reboot").disabled = $("restart").disabled || !gateway.model.startsWith("Raspberry Pi ");
    $("limits").textContent = simulated ? "The simulator does not use Bluetooth." :
        "Bluetooth must be off, unblocked and available to enable it here.";
    $("finish").disabled = !devices.some(d => d.device.heartbeat.fresh && d.device.heartbeat.status === "healthy");
    $("finish").title = $("finish").disabled ? "Wait for a healthy reply from the thermometer." : "";
    const focused = $("devices").contains(document.activeElement) ? document.activeElement.id : "";
    const selected = $("selected").value;
    $("devices").replaceChildren();
    $("grill").replaceChildren();
    $("selected").replaceChildren();
    $("choose").hidden = devices.length < 2;
    $("reconnect").disabled = !devices.length;
    add($("grill"), "span", (simulated ? "Simulated link" : "Bluetooth link") +
        (bluetooth.connected ? " connected" : " disconnected"), bluetooth.connected ? "badge good" : "badge");
    if (!devices.length) add($("grill"), "p", "No thermometer registered in this mode.");
    for (const snapshot of devices) {
        const d = snapshot.device;
        const name = d.friendlyName || d.name || d.model;
        const active = d.desiredState === "connected";
        const option = add($("selected"), "option", name + " · " + d.deviceId);
        option.value = d.deviceId;
        option.selected = selected ? selected === d.deviceId : active;
        facts($("grill"), [["Name", name], ["Model", d.model], ["Registered ID", d.deviceId]]);
        telemetry($("grill"), snapshot);
        const box = card($("devices"), name);
        add(box, "p", d.deviceId + " · " + bluetooth.source);
        telemetry(box, snapshot);
        const action = active ? "disconnect" : "connect";
        button(box, active ? "Disconnect" : "Connect", async () => {
            const op = await request("/api/v1/devices/" + encodeURIComponent(d.deviceId) + "/" + action, "POST");
            await waitFor(op);
        }).id = action + "-" + d.deviceId;
    }
    if (focused) $(focused)?.focus({preventScroll:true});
    if (online && Date.now() - lastNetwork > 60000) {
        try {
            network((await request("/admin/settings")).network);
        } catch (error) {
            network([]);
            throw error;
        }
    }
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
    $("message").textContent = "Checking for thermometers…";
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

function drawSwitch(id, title, key, setting, warning) {
    const parent = $(id);
    parent.replaceChildren();
    if (!setting) return;
    const on = value => value ? "On" : "Off";
    const toggle = button(parent, title + " · " + on(setting.value), async () => {
        if (!window.confirm("Turn " + title + (setting.value ? " off? " : " on? ") + warning +
            " Restart pitblu-core to apply.")) return;
        await request("/admin/settings", "PATCH", {values:{[key]: !setting.value}},
            {"If-Match": '"' + version + '"', "X-PitBlu-Confirm": key});
        await settings(false);
        return "Saved. Check the running and saved values below.";
    });
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-checked", String(setting.value));
    const pinned = key === "simulation.enabled" && gateway.simulatorOnly;
    toggle.disabled = setting.source === "environment" || pinned;
    add(parent, "p", "Running " + on(setting.running) + " · Saved " + on(setting.value) +
        (setting.running !== setting.value ? " · Restart required" : ""));
    if (toggle.disabled) add(parent, "small", pinned ? "This gateway is simulator only." : "Set by the service environment.");
}

async function settings(edit = true) {
    const data = await request("/admin/settings");
    version = data.version;
    network(data.network);
    drawSwitch("mqttSwitch", "MQTT", "mqtt.enabled", data.settings["mqtt.enabled"],
        "Broker " + data.broker + (data.tls ? " with TLS." : " without TLS."));
    drawSwitch("apiSwitch", "API access", "server.api_enabled", data.settings["server.api_enabled"],
        "This affects all REST and event stream clients, including local tools.");
    drawSwitch("simulationSwitch", "Simulator mode", "simulation.enabled", data.settings["simulation.enabled"],
        data.settings["simulation.enabled"]?.value ?
            "Requires powered, unblocked Bluetooth. The gateway may connect to a registered physical thermometer." :
            "Real devices will disconnect. Integrations can receive simulated data.");
    if (!edit) return;
    const form = $("fields");
    form.replaceChildren();
    add(form, "h2", "Thermometer settings");
    add(form, "p", "Intervals are in seconds. Restart pitblu-core to apply saved changes.");
    for (const [key, setting] of Object.entries(data.settings)) {
        if (!(key.startsWith("bluetooth.") || key.startsWith("polling."))) continue;
        const label = add(form, "label", setting.description);
        add(label, "p", "Running " + setting.running + " · Saved " + setting.value + " · " + setting.source);
        if (setting.source === "environment") continue;
        const input = add(label, "input", "");
        Object.assign(input, {name:key, type:"number", step:"any", min:0, max:setting.maximum, required:true});
        input.defaultValue = setting.value;
    }
    add(form, "button", "Save changes");
}
let proposal;
const warnings = {
    password: "Changing the password signs out every console session. Sign in again with the new password.",
    rotate: "The previous API token will stop working immediately. Save the new token and update every client.",
    bluetooth: "Turn on the Bluetooth adapter. Physical thermometers may reconnect.",
    restart: "Apply all saved changes. Clients will disconnect. Keep this tab open and sign in again to verify.",
    reboot: "Restart the whole Raspberry Pi®, interrupting every service. Keep this tab open and sign in again to verify.",
    reconnect: "Interrupt the current connection and try again with "
};
for (const action of Object.keys(warnings)) {
    $(action).onclick = () => {
        proposal = {action, confirm:true};
        if (action === "reconnect") proposal.deviceId = $("selected").value;
        $("question").textContent = $(action).textContent;
        $("consequence").textContent = warnings[action] + (proposal.deviceId || "");
        $("replacement").hidden = action !== "password";
        $("proceed").className = action === "reboot" ? "danger" : "";
        $("confirm").showModal();
        $("current").focus();
    };
}
$("cancel").onclick = () => $("confirm").close();
$("confirm").onclose = () => $("operation").reset();
$("dismiss").onclick = () => $("issued").close();
$("issued").onclose = () => $("generated").textContent = "";

function clearPrivate() {
    session = token = "";
    online = false;
    $("login").hidden = false;
    $("panel").hidden = $("lock").hidden = true;
    $("token").value = $("generated").textContent = "";
    $("issued").close();
    $("confirm").close();
    $("operation").reset();
    $("results").replaceChildren();
}

$("operation").onsubmit = event => {
    event.preventDefault();
    if (busy) return;
    const body = {...proposal, password:$("current").value};
    const {action} = body;
    if (action === "password") Object.assign(body, {newPassword:$("newPassword").value, repeat:$("repeat").value});
    $("confirm").close();
    run(async () => {
        const disruptive = action === "restart" || action === "reboot";
        const before = {...gateway, action};
        let result;
        try {
            result = await request("/admin/control", "POST", body);
        } catch (error) {
            if (!disruptive || !(error instanceof TypeError || error.name === "TimeoutError")) throw error;
        }
        if (disruptive) {
            pending = before;
            $("restart").disabled = $("reboot").disabled = true;
            $("pending").textContent = "Waiting to reconnect. Sign in again when prompted to verify.";
            deadline = setTimeout(() => {
                pending = null;
                $("pending").textContent = "Result unknown. Check the gateway before trying again.";
            }, 120000);
        } else if (action === "reconnect") {
            await waitFor(result);
            return "Reconnect completed. Check the latest reply.";
        } else if (action === "rotate") {
            $("generated").textContent = result.token;
            $("issued").showModal();
        } else if (action === "password") {
            clearPrivate();
            return "Password changed. Sign in again.";
        } else {
            await refresh();
            return "Bluetooth switched on. The status may take a few seconds to update.";
        }
    });
};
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
        return "Saved. Restart pitblu-core to apply.";
    });
};

for (const page of document.querySelectorAll("section")) {
    const tab = add(document.querySelector("nav"), "button", page.querySelector("h1").textContent);
    tab.id = page.id + "-tab";
    tab.onclick = () => { if (!busy) $("message").textContent = ""; show(page); };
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
window.addEventListener("pagehide", clearPrivate);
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
    if (online && !document.hidden && !$("confirm").open)
        run(refresh, true);
}, 10000);
