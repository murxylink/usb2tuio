"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("settings");
const editable = [...form.querySelectorAll("input")];
let status = null;
let dirty = false;
let saving = false;
let testing = false;
let pollTimer;
let failures = 0;

function feedback(id, message, error = false) {
  const field = byId(id);
  field.textContent = message;
  field.dataset.error = String(error);
}

function readConfig() {
  return {
    target_host: byId("host").value.trim(),
    target_port: byId("port").valueAsNumber,
    protocol: form.elements.protocol.value,
    flip_x: byId("flipX").checked,
    flip_y: byId("flipY").checked,
    swap_xy: byId("swapXY").checked,
    surface_width: byId("width").valueAsNumber,
    surface_height: byId("height").valueAsNumber,
  };
}

function writeConfig(config) {
  byId("host").value = config.target_host;
  byId("port").value = config.target_port;
  form.elements.protocol.value = config.protocol;
  byId("flipX").checked = config.flip_x;
  byId("flipY").checked = config.flip_y;
  byId("swapXY").checked = config.swap_xy;
  byId("width").value = config.surface_width;
  byId("height").value = config.surface_height;
}

function controls() {
  const showSurface = form.elements.protocol.value === "2.0";
  byId("surface").hidden = !showSurface;
  for (const input of editable) {
    const dimension = input.id === "width" || input.id === "height";
    input.disabled = !status || saving || (dimension && !showSurface);
  }
  byId("useIP").disabled = !status || saving;
  byId("save").disabled = !status || !dirty || saving;
  byId("test").disabled = !status || !status.config.target_host || dirty || saving ||
    testing || status.testing || status.points.length !== 0;
}

async function request(path, options = {}) {
  const response = await fetch(path, { ...options, signal: AbortSignal.timeout(3500) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Запрос не выполнен.");
  return data;
}

function post(path, body) {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-USB2TUIO": status.token },
    body: JSON.stringify(body),
  });
}

function draw(data) {
  const { config, device, points } = data;
  byId("hostname").textContent = data.hostname;
  byId("ip").textContent = data.pi_ip;
  byId("interfaces").textContent = data.addresses.map(({ interface: name, address }) => `${name}  ${address}`).join(" · ");
  byId("device").textContent = device ? device.name : "Рамка не найдена";
  byId("deviceDetail").textContent = device ? `${device.id} · ${device.multitouch ? "Multitouch" : "Одно касание"}` : "";
  byId("online").textContent = data.testing ? "Идёт тест" : device ? "Рамка подключена" : "Ожидание USB";
  byId("online").dataset.state = device || data.testing ? "ok" : "waiting";
  byId("count").textContent = points.length;
  byId("touchSurface").style.aspectRatio = `${config.surface_width} / ${config.surface_height}`;
  byId("points").replaceChildren(...points.map(({ x, y }) => {
    const dot = document.createElement("span");
    dot.className = "point";
    dot.style.left = `${x * 100}%`;
    dot.style.top = `${y * 100}%`;
    dot.title = `X ${x.toFixed(3)}, Y ${y.toFixed(3)}`;
    return dot;
  }));
  const target = config.target_host;
  const output = !target ? "Укажите Target host для отправки." : data.send_error
    ? `Ошибка UDP · ${data.send_error}`
    : `TUIO ${config.protocol} → ${target}:${config.target_port} · UDP-пакеты: ${data.packets}`;
  feedback("output", output, Boolean(data.send_error));
}

async function poll() {
  clearTimeout(pollTimer);
  try {
    const data = await request("/api/status");
    failures = 0;
    status = data;
    if (!dirty && !saving) writeConfig(data.config);
    draw(data);
  } catch {
    if (++failures >= 2) {
      status = null;
      byId("online").textContent = "Нет связи с Pi";
      byId("online").dataset.state = "error";
    }
  } finally {
    controls();
    pollTimer = setTimeout(poll, status ? 220 : 1000);
  }
}

function edited() {
  dirty = true;
  feedback("feedback", "Есть изменения");
  feedback("testFeedback", "");
  controls();
}

form.addEventListener("input", edited);
byId("useIP").addEventListener("click", () => {
  byId("host").value = status.request_ip;
  edited();
});
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!status || saving) return;
  saving = true;
  controls();
  try {
    const { config } = await post("/api/config", readConfig());
    if (status) status.config = config;
    writeConfig(config);
    dirty = false;
    feedback("feedback", "Сохранено");
  } catch (error) {
    feedback("feedback", error.message, true);
  } finally {
    saving = false;
    controls();
  }
});
byId("test").addEventListener("click", async () => {
  testing = true;
  controls();
  try {
    await post("/api/test", {});
    feedback("testFeedback", "Тест запущен. Проверьте появление и отпускание курсора у получателя TUIO.");
  } catch (error) {
    feedback("testFeedback", error.message, true);
  } finally {
    testing = false;
    controls();
  }
});

controls();
poll();
