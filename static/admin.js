"use strict";
const el = id => document.getElementById(id);
let token = "", latest, timer, failures = false;
function node(tag, text) {
  const n = document.createElement(tag);
  n.textContent = text;
  return n;
}
function notice(text) {
  clearTimeout(timer);
  el("notice").textContent = text;
  timer = setTimeout(() => el("notice").textContent = "", 6000);
}
function row(parent, label, title, payload, enabled) {
  const line = node("div", "");
  line.className = "row";
  line.append(node("span", label));
  if (payload) {
    const button = node("button", title);
    if (enabled) button.className = "on";
    button.onclick = () => update(payload);
    line.append(button);
  }
  el(parent).append(line);
}
function chart(days) {
  const canvas = el("chart"), w = canvas.clientWidth, scale = window.devicePixelRatio || 1;
  canvas.width = w * scale; canvas.height = 210 * scale;
  const c = canvas.getContext("2d");
  c.scale(scale, scale);
  const max = Math.max(1, ...days.flatMap(d => [d.messages_processed || 0, d.discord_to_telegram || 0]));
  const step = (w-35)/7;
  c.font = "11px system-ui";
  for (let i=0; i<=Math.min(max,4); i++) {
    const v = Math.round(max*i/Math.min(max,4)), y = 178-155*v/max;
    c.fillStyle = "#a1afc0"; c.fillText(v, 0, y, 34);
    c.fillStyle = "#2a3845"; c.fillRect(35,y,w-35,1);
  }
  c.textAlign = "center";
  days.forEach((d,i) => {
    const x = 35+step*(i+.5);
    c.fillStyle = "#a1afc0"; c.fillText(d.day.slice(5).split("-").reverse().join("."),x,201);
    [d.messages_processed || 0,d.discord_to_telegram || 0].forEach((v,j) => {
      const h = 155*v/max;
      c.fillStyle = j ? "#ae9aff" : "#65e8c1";
      c.fillRect(x+(j ? 1 : -step*.31),178-h,step*.28,h);
    });
  });
}
function render(data) {
  latest = data;
  if (!designerReady) resetDesigner();
  el("login").hidden = true; el("app").hidden = el("logout").hidden = false;
  const h = data.health, s = data.stats;
  el("pause").textContent = h.paused ? "Возобновить" : "На паузу";
  el("status").textContent = [h.paused ? "Пауза" : "Пересылка включена",
    "Telegram " + (h.telegram ? "● онлайн" : "○ офлайн"),
    "Discord " + (h.discord ? "● онлайн" : "○ офлайн")].join("   ·   ");
  for (const id of ["metrics","days","routes","options","users","words"]) el(id).replaceChildren();
  for (const [label,value] of [["Переслано",s.messages_processed],["Реакций",s.reactions || 0],
      ["В очереди",h.queue_depth],["Ошибок",s.errors]]) {
    const item = node("article",label);
    item.append(node("b",value.toLocaleString("ru-RU"))); el("metrics").append(item);
  }
  const series = failures ? data.daily.map(d => ({
    day:d.day, messages_processed:d.errors, discord_to_telegram:d.retries
  })) : data.daily;
  el("mode").textContent = failures ? "Пересылки" : "Сбои";
  const labels = failures ? ["Ошибки","Повторные попытки"] : ["Telegram → Discord","Ответы"];
  document.querySelectorAll(".legend span").forEach((item,i) => item.textContent = "● "+labels[i]);
  el("chart").setAttribute("aria-label",labels.join(" / "));
  chart(series);
  for (const d of series) row("days",d.day+" · "+(d.messages_processed || 0)+" / "+(d.discord_to_telegram || 0));
  const options = {two_way:"Ответы в Telegram",strip_links:"Удаление ссылок",use_webhook:"Вебхуки",reactions:"Реакции"};
  for (const [key,label] of Object.entries(options)) {
    const on = data.settings[key];
    row("options",label,on?"Вкл":"Выкл",{action:"setting",key,value:!on},on);
  }
  if (data.default) row("routes","Основной → "+data.default);
  for (const [chat,channel] of data.routes) row("routes",chat+" → "+channel,"Отключить",{action:"unroute",chat});
  for (const [chat,thread] of data.topics) row("routes","Тема "+chat+" → "+thread);
  for (const [user,end] of data.mutes) row("users",user+" до "+new Date(end*1000).toLocaleString("ru-RU"),"Снять",{action:"unmute",user});
  for (const uid of data.banned) row("users","Бан · "+uid,"Снять",{action:"unban",user:String(uid)});
  for (const value of data.words) row("words",value,"Убрать",{action:"removeword",value});
}
async function request(payload) {
  const response = await fetch("/admin/api", {
    method:payload?"POST":"GET", headers:{"Authorization":"Bearer "+token,"Content-Type":"application/json"},
    body:payload?JSON.stringify(payload):undefined, redirect:"error"
  });
  if (!response.ok) throw Error(response.status === 401 ? "Неверный ключ" :
    response.status === 400 ? "Проверьте параметры и права бота" : "Панель временно недоступна");
  return response.json();
}
async function update(payload) {
  try {
    if (payload) notice(await request(payload));
    render(await request());
  } catch (error) { notice(error.message); }
}
el("login").onsubmit = event => {
  event.preventDefault();
  if (!window.isSecureContext) return notice("Для входа нужен HTTPS");
  token = event.target.elements.token.value;
  event.target.reset(); update();
};
el("logout").onclick = () => location.reload();
el("pause").onclick = () => update({action:"pause",value:!latest.health.paused});
for (const form of document.querySelectorAll("form[data-action]")) {
  form.onsubmit = event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    data.action = event.submitter?.dataset.alt || form.dataset.action;
    if (["route","ban"].includes(data.action) && !confirm("Применить изменение для "+(data.chat || data.user)+"?")) return;
    update(data);
  };
}
el("mode").onclick = () => { failures = !failures; render(latest); };
window.onresize = () => { if (latest) render(latest); };
setInterval(() => { if (latest && !document.hidden) update(); },15000);

const designer = el("designer"), fields = designer.elements;
let designerReady = false, previewTimer, revision = 0;
function resetDesigner() {
  for (const [key,value] of Object.entries(latest.appearance)) {
    const field = fields.namedItem(key);
    if (typeof value === "boolean") field.checked = value;
    else field.value = value;
  }
  designerReady = true;
  preview();
}
function draft() {
  return Object.fromEntries([...fields].filter(f => f.name).map(f =>
    [f.name, f.type === "checkbox" ? f.checked : f.value]));
}
function preview() {
  const value = draft(), ticket = ++revision;
  el("newsFlags").hidden = value.mode !== "news";
  el("custom").hidden = value.mode !== "custom";
  el("pick").hidden = value.mode !== "embed";
  designer.querySelector(".accent").disabled = true;
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    try {
      const result = await request({action:"preview",value});
      if (ticket !== revision) return;
      const example = el("example");
      example.classList.toggle("embed", value.mode === "embed");
      example.style.borderLeftColor = value.color;
      example.replaceChildren();
      for (const part of result.text.split(/(\*\*[^*]+\*\*)/g)) {
        if (part.startsWith("**") && part.endsWith("**")) example.append(node("strong",part.slice(2,-2)));
        else example.append(document.createTextNode(part));
      }
      el("styleNote").textContent = latest.settings.use_webhook ?
        "Для вебхука имя и username отображаются в подписи отправителя." : "Время сообщения указано в UTC.";
      designer.querySelector(".accent").disabled = false;
    } catch (error) {
      if (ticket === revision) el("styleNote").textContent = "Проверьте шаблон и подключение. Нужен ровно один {text}.";
    }
  },180);
}
designer.oninput = event => {
  if (event.target.name === "mode") {
    const mode = event.target.value;
    for (const key of ["name","username","time","id","source"]) {
      fields.namedItem(key).checked = (["name","source"].includes(key) && mode !== "news") ||
        (key === "username" && ["classic","detail","custom"].includes(mode)) ||
        (key === "time" && ["detail","embed"].includes(mode));
    }
    if (mode !== "custom") fields.namedItem("template").value = latest.appearance.template;
  }
  preview();
};
designer.onsubmit = event => {
  event.preventDefault();
  update({action:"appearance",value:draft()});
};
el("undo").onclick = resetDesigner;
