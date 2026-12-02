const $ = (s) => document.querySelector(s);
const chat = $("#chat");
let biz = null;
let key = null;
const auth = () => ({ "Content-Type": "application/json", "X-Business-Key": key });

function el(tag, props = {}, ...kids) {
  const n = Object.assign(document.createElement(tag), props);
  for (const k of kids) if (k != null) n.append(k);
  return n;
}

function bubble(who, ...kids) {
  const m = el("div", { className: `msg ${who}` }, ...kids);
  chat.append(m);
  chat.scrollTop = chat.scrollHeight;
  return m;
}

function buttons(list) {
  if (!list?.length) return null;
  return el("div", { className: "acts" }, ...list.map((b) => {
    const btn = el("button", { type: "button", textContent: b.title });
    btn.onclick = () => {
      btn.parentElement.querySelectorAll("button").forEach((x) => (x.disabled = true));
      send({ button: b.id }, b.title);
    };
    return btn;
  }));
}

// Inline the SVG (not <img>) so it renders with the page's Hindi and display fonts.
function artwork(url) {
  const box = el("div", { className: "art" });
  fetch(url).then((r) => r.text()).then((t) => {
    const svg = new DOMParser().parseFromString(t, "image/svg+xml").documentElement;
    box.replaceChildren(document.importNode(svg, true));
    chat.scrollTop = chat.scrollHeight;
  });
  return box;
}

const WAIT = {
  hi: ["आपके ऑफर पर कौन सी पोस्ट वायरल हैं, देख रहे हैं…", "आपके जैसे बिज़नेस में क्या चला, देख रहे हैं…", "हफ़्ते का प्लान बना रहे हैं…", "पोस्ट डिज़ाइन कर रहे हैं…"],
  en: ["Finding posts going viral for your offer…", "Checking what worked for businesses like yours…", "Planning your week…", "Designing your post…"],
};

function render(card) {
  const h = (t) => el("h4", { textContent: t });
  switch (card.type) {
    case "text":
      return bubble("bot", card.text);
    case "insights":
      return bubble("bot wide", h("📊 " + card.title), el("div", { className: "peers", textContent: card.peers }),
        el("ul", {}, ...card.items.map((x) => el("li", { textContent: x }))));
    case "trends":
      return bubble("bot wide", h("🔥 " + card.title),
        el("ul", {}, ...card.items.map((x) => el("li", {}, el("b", { textContent: x.format }), " " + x.hook + " ",
          /^https?:\/\//.test(x.url) ? el("a", { href: x.url, target: "_blank", rel: "noopener", textContent: "↗" }) : ""))),
        card.hashtags.length ? el("div", { className: "chips" }, ...card.hashtags.map((t) => el("span", { className: "chip", textContent: t }))) : "");
    case "plan":
      return bubble("bot wide", h("🗓️ " + card.title), el("ul", { className: "plan" },
        ...card.items.map(([d, a]) => el("li", {}, el("b", { textContent: d }), " " + a))));
    case "post":
      return bubble("bot wide", h("🎨 " + card.title), card.style ? el("div", { className: "note", textContent: "✨ " + card.style }) : "", artwork(card.image),
        el("div", { textContent: card.caption }),
        el("div", { className: "chips" }, ...card.channels.map((c) => el("span", { className: "chip", textContent: c }))),
        ...card.checks.map((c) => el("div", { className: "check", textContent: "🛡️ " + c })),
        buttons(card.buttons));
    case "published":
      return bubble("bot wide", h("🚀 " + card.title),
        el("ul", { className: "chans" }, ...card.channels.map((c) => el("li", {},
          el("b", { textContent: c.name }), " ",
          c.url ? el("a", { href: c.url, target: "_blank", rel: "noopener", textContent: c.status }) : c.status,
          c.error ? el("small", { className: "err", textContent: " " + c.error }) : ""))),
        el("p", {}, card.link_label + ": ", el("a", { href: card.link, target: "_blank", rel: "noopener", textContent: card.link })),
        el("div", {}, card.code_label + ": ", el("b", { textContent: card.code })),
        card.note ? el("p", { className: "note", textContent: card.note }) : "", buttons(card.buttons));
    case "report":
      return bubble("bot wide", h("📈 " + card.title),
        el("div", { className: "kpis" }, ...card.metrics.map((m) =>
          el("div", { className: "kpi" }, el("b", { textContent: m.value }), el("small", { textContent: m.label }), el("small", { textContent: m.note })))),
        el("div", { className: "money" }, el("small", { textContent: card.sales_label }), el("b", { textContent: card.sales }),
          el("small", { textContent: card.sales_note })));
  }
}

async function send(body, shown) {
  bubble("me", shown ?? body.text);
  const steps = body.text ? WAIT[biz.lang] : ["…"];
  let i = 0;
  const typing = bubble("bot typing", steps[0]);
  const tick = setInterval(() => (typing.textContent = steps[Math.min(++i, steps.length - 1)]), 3500);
  try {
    const r = await fetch(`/api/businesses/${biz.id}/messages`, {
      method: "POST", headers: auth(), body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(await r.text());
    typing.remove();
    for (const c of (await r.json()).cards) render(c);
  } catch (e) {
    typing.textContent = "Could not reach PracharAI. Check the server is running and try again.";
  } finally {
    clearInterval(tick);
  }
}

$("#send").onsubmit = (e) => {
  e.preventDefault();
  const t = $("#msg").value.trim();
  if (!t) return;
  $("#msg").value = "";
  send({ text: t });
};

// Voice: the browser's own speech recognition, in the owner's language.
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!SR) $("#mic").hidden = true;
$("#mic").onclick = () => {
  const rec = new SR();
  rec.lang = biz.lang === "hi" ? "hi-IN" : "en-IN";
  rec.interimResults = false;
  $("#mic").classList.add("rec");
  rec.onresult = (e) => send({ text: e.results[0][0].transcript }, "🎤 " + e.results[0][0].transcript);
  rec.onend = () => $("#mic").classList.remove("rec");
  rec.onerror = () => $("#mic").classList.remove("rec");
  rec.start();
};

function showApp() {
  $("#onboard").hidden = true;
  $("#app").hidden = false;
  $("#switch").hidden = false;
  $("#biz-line").textContent = `${biz.name} · ${biz.city}`;
  $("#msg").placeholder = biz.lang === "hi" ? "अपना ऑफर लिखें या बोलें…" : "Type or say your offer…";
  if (!chat.childElementCount)
    bubble("bot", biz.lang === "hi"
      ? `नमस्ते ${biz.name}! इस हफ़्ते क्या प्रमोट करना है? एक छोटा वॉइस नोट भेजिए।`
      : `Hi ${biz.name}! What should we promote this week? Send a short voice note.`);
}

function showOnboard() {
  $("#app").hidden = true;
  $("#switch").hidden = true;
  $("#onboard").hidden = false;
  const phone = new URLSearchParams(location.search).get("phone");
  if (phone) $("#f-phone").value = "+" + phone;
}

$("#sample").onclick = () => {
  Object.entries({ "f-name": "Glow Studio", "f-category": "salon", "f-city": "Bhopal", "f-phone": "+91 9" + String(Math.floor(Math.random() * 1e9)).padStart(9, "0"),
    "f-lang": "hi", "f-ticket": 1200, "f-base": 9 }).forEach(([id, v]) => ($("#" + id).value = v));
};

$("#form").onsubmit = async (e) => {
  e.preventDefault();
  const data = Object.fromEntries(new FormData(e.target));
  data.avg_ticket = +data.avg_ticket || 0;
  data.baseline_enquiries = +data.baseline_enquiries || 0;
  const r = await fetch("/api/businesses", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
  if (!r.ok) {
    const d = (await r.json()).detail;
    $("#form-err").textContent = Array.isArray(d) ? d.map((x) => `${x.loc.at(-1)}: ${x.msg}`).join(" · ") : String(d);
    return;
  }
  biz = await r.json();
  key = biz.token;
  try { localStorage.setItem("prachar_biz", JSON.stringify({ id: biz.id, key })); } catch {}
  chat.replaceChildren();
  showApp();
};

$("#switch").onclick = () => {
  try { localStorage.removeItem("prachar_biz"); } catch {}
  biz = null;
  key = null;
  chat.replaceChildren();
  showOnboard();
};

(async () => {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem("prachar_biz")); } catch {}
  if (saved?.id && saved?.key) {
    key = saved.key;
    const r = await fetch(`/api/businesses/${saved.id}`, { headers: auth() });
    if (r.ok) { biz = await r.json(); return showApp(); }
  }
  showOnboard();
})();
