/* Claude API buttons: Pricing (Check with Claude, Write to customer; Draft with Claude is the page's own qdraft),
   the Videos tab and Website monitor (Ask Claude, the client report's note), Record (a plan before recording, Plan
   with Claude & edit, posting text) and the Video editor's clips (posting text). Each click is one paid request to
   the owner's own Claude Console key, refused by the server while the Paid API pill is off; every answer is a draft
   to check, never sent or posted from here. Hidden wherever the server has no Claude API (hides("claudeapi")). */
const CLAUDE = {box: {}, say: "", advice: null, plan: null, kind: "send", message: null, noteDraft: ""};
const claudeOn = () => !hides("claudeapi");
const claudeCost = r => typeof r?.usd === "number" ? "$" + r.usd.toFixed(r.usd < 0.1 ? 3 : 2) : "";
const claudeWarn = list => (list || []).map(w => `<p class="small" style="color:var(--warn);margin:4px 0">${esc(w)}</p>`).join("");
async function askClaude(task, body) {
  try { return await api("claude", {task, ...body}); } finally { drawPaid(); }  // the pill shows the new spend now
}
// a paid button says what it is doing; the click handler's _busy (its promise) keeps a second click from paying twice
async function claudeBusy(el, label, run) {
  const was = el?.textContent;
  if (el) { el.textContent = label; el.disabled = true; }
  try { return await run(); } catch (e) { toast(e.message, true); return null; }
  finally { if (el?.isConnected) { el.textContent = was; el.disabled = false; } }
}

// ---------- Ask Claude about the numbers: the Videos tab and each website
const CLAUDE_ASKS = {
  video: [["next", "What to post next"], ["week", "Read my week"], ["proof", "Proof for quotes"]],
  sites: [["changed", "What changed and why"], ["seo", "SEO fixes"], ["pitch", "What to pitch them"]]};
function claudeBox(scope) {
  const video = scope === "video", s = CLAUDE.box[scope] ||= {q: ""};
  return `<section class="surface" id="cbox" data-scope="${esc(scope)}" style="margin:14px 0">
    <div class="bar"><h3 class="grow" style="margin:0">Ask Claude <span class="tag warn" title="Billed to your Claude Console key">Paid API</span></h3>${CLAUDE_ASKS[video ? "video" : "sites"].map(([k, l]) => btn(l, {js: "claudeask", scope, preset: k}, "btn quiet")).join("")}</div>
    <div class="bar"><textarea id="cq" class="grow" rows="2" maxlength="1000" aria-label="Your question for Claude" placeholder="${video ? "Or ask your own question about these numbers…" : "Or ask your own question about this website…"}">${esc(s.q)}</textarea>${btn("Ask", {js: "claudeask", scope, preset: "ask"})}</div>
    <p class="small faint" style="margin:4px 0 0">Sends ${video ? "the computed video, website and shop numbers" : "this site's numbers"} to Claude Opus, never a login, file or customer contact · usually 3–10¢ an answer · a draft to check.</p>
    <div id="canswer">${claudeAnswer(s)}</div></section>`;
}
function claudeAnswer(s) {
  if (!s?.answer) return "";
  const jobs = (s.jobs || []).map(j => `<div class="item"><div class="grow"><div class="t">${esc(j.title)}</div><div class="s">${esc(j.say)}</div></div>${hides("pricing") ? "" : btn("Price it", {js: "claudeprice", say: j.say}, "btn quiet")}</div>`).join("");
  return `<div class="md" style="margin-top:12px">${md(s.answer)}</div>${claudeWarn(s.warn)}${jobs ? `<div class="list">${jobs}</div>` : ""}
    <div class="bar small faint" style="margin-top:6px"><span class="grow">Claude${s.usd !== undefined ? " · " + claudeCost(s) : ""}${s.at ? " · " + esc(s.at) : ""}</span>${btn("Copy", {js: "copytext", text: s.answer}, "btn quiet")}</div>`;
}
async function claudeHistory(scope, ledger) {  // the last answer, from the ledger: it survives a redraw and a restart
  const s = CLAUDE.box[scope] ||= {q: ""};
  if (s.answer || s.loaded) return;
  s.loaded = true;
  const h = (await api("claude", {task: "history", scope: ledger}).catch(() => null))?.history?.[0];
  if (h && !s.answer) { Object.assign(s, {answer: h.answer, jobs: h.jobs, at: h.at}); if ($("#cbox")?.dataset.scope === scope) put($("#canswer"), claudeAnswer(s)); }
}
const claudeVideos = VIEWS.analytics.loadVideos;
VIEWS.analytics.loadVideos = async function (...args) {
  await claudeVideos.apply(this, args);
  if (!claudeOn() || page !== "analytics" || !this.report?.available || !$("#avideo") || $("#cbox")) return;
  $("#avideo").insertAdjacentHTML("afterbegin", claudeBox("video"));
  claudeHistory("video", "analytics");
};
const claudeSites = VIEWS.sites.render;
VIEWS.sites.render = async function (...args) {
  await claudeSites.apply(this, args);
  if (!claudeOn() || page !== "sites" || !this.site || !$("#smnote") || $("#cbox")) return;
  $('[data-js="smreport"]')?.insertAdjacentHTML("beforebegin", btn("Draft with Claude", {js: "claudenote"}, "btn quiet"));
  $("#smnote").closest(".list")?.insertAdjacentHTML("afterend", claudeBox("sites:" + this.site));
  claudeHistory("sites:" + this.site, "sites:" + this.site);
};
document.addEventListener("input", e => {  // what Ben types in the question box rides along through redraws
  if (e.target.id === "cq") { const s = CLAUDE.box[$("#cbox")?.dataset.scope]; if (s) s.q = e.target.value; }
});

// ---------- Pricing: check the quote, write to the customer, and take a pitch idea's job from Website monitor
function claudeAdvice() {
  const a = CLAUDE.advice;
  if (!a || a.brand !== VIEWS.pricing.brand) return "";
  return `<div class="small" style="margin-top:8px">${a.stale ? '<p class="faint" style="margin:4px 0">The quote changed since Claude checked it.</p>' : ""}
    <p style="margin:4px 0"><span class="tag ${a.verdict === "ok" ? "ok" : "warn"}">${a.verdict === "ok" ? "Looks right" : "Have a look"}</span> ${esc(a.summary)}</p>
    ${a.findings.map(f => `<p style="margin:4px 0"><span class="tag ${f.severity === "fix" ? "bad" : ""}">${f.severity === "fix" ? "Fix" : "Consider"}</span>${f.line ? " " + btn("line " + f.line, {js: "claudeline", id: f.line}, "btn quiet") : ""} ${esc(f.says)}</p>`).join("")}
    <p class="faint" style="margin:4px 0">Claude · ${claudeCost(a)}</p></div>`;
}
const claudeDraw = VIEWS.pricing.draw;
VIEWS.pricing.draw = function (...args) {
  claudeDraw.apply(this, args);
  if (!claudeOn() || !this.r?.settings || !$("#qprev")) return;
  $("#qprev").insertAdjacentHTML("beforebegin", `<div class="bar" style="margin-top:8px">${btn("Check with Claude", {js: "claudecheck"}, "btn")}${this.r.brand.credit ? btn("Write to customer", {js: "claudewrite"}, "btn quiet") : ""}</div><div id="qadvice">${claudeAdvice()}</div>`);
};
const claudeEdited = VIEWS.pricing.edited;
VIEWS.pricing.edited = function (...args) {  // advice is about the quote as it was: say so once it changes
  if (CLAUDE.advice && !CLAUDE.advice.stale) { CLAUDE.advice.stale = true; put($("#qadvice"), claudeAdvice()); }
  return claudeEdited.apply(this, args);
};
const claudePricing = VIEWS.pricing.render;
VIEWS.pricing.render = async function (...args) {
  await claudePricing.apply(this, args);
  if (!CLAUDE.say || page !== "pricing" || !this.state || !$("#qsay")) return;
  // a pitch is SilvaDes work: its job goes on the first price list (the page's own default), never a client's
  if (this.brands[0] && this.brand !== this.brands[0].id) return JS.qbrand({v: this.brands[0].id});
  // a new job, as Clear job makes one: the job in progress has another customer's quote number, date, credit and
  // shoot spots, and a draft fills only the lines. Asked first, as opening a saved quote is
  const s = this.state, say = CLAUDE.say;
  CLAUDE.say = "";
  if (s.lines?.length && !s.example && !confirm("Start a new job from this idea? It replaces the job in progress; Copy or PDF it first to keep it in Saved quotes.")) return;
  this.state = {...this.empty(), say};
  this.draw(); this.send(); $("#qsay")?.focus();
  toast("A new job, with the idea in Describe the job: press a Draft button to lay out its lines.");
};
function claudeMessage(r) {
  return `<label class="small muted" for="cwsubject">Subject</label><input id="cwsubject" value="${esc(r.subject)}" style="width:100%">
    <textarea id="cwbody" rows="7" style="width:100%;margin-top:6px" aria-label="Message to the customer">${esc(r.body)}</textarea>${claudeWarn(r.warn)}
    ${r.credit ? `<p class="small">Suggested credit: <b>$${r.credit.amount.toFixed(2)}</b> · ${esc(r.credit.reason)} → new total ${esc(r.preview?.total || "")}. ${btn("Use this credit", {js: "claudecredit"}, "btn quiet")}</p>` : ""}
    <div class="bar">${btn("Copy message", {js: "claudecopymsg"}, "btn")}<span class="small faint grow">Claude · ${claudeCost(r)} · you send it yourself</span></div>`;
}

// ---------- Record (Studio): a plan before recording, Claude's edit plan, posting text for each export
const claudePlanText = p => [p.hook, ...p.beats.map((b, i) => `${i + 1}. ${b.say}${b.show ? ` (show: ${b.show})` : ""}`), p.close].filter(Boolean).join("\n");
function claudePlan() {
  const p = CLAUDE.plan;
  if (!p) return "";
  return `<div class="surface" style="margin-top:8px"><p><b>Hook:</b> ${esc(p.hook)}</p><ol>${p.beats.map(b => `<li>${esc(b.say)}${b.show ? `<div class="small muted">Show: ${esc(b.show)}</div>` : ""}${b.clip_title ? `<div class="small faint">Clip: ${esc(b.clip_title)}</div>` : ""}</li>`).join("")}</ol><p><b>Close:</b> ${esc(p.close)}</p>
    <div class="bar">${btn("Use for my brief", {js: "claudeuseplan"}, "btn quiet")}${btn("Copy plan", {js: "copytext", text: claudePlanText(p)}, "btn quiet")}<span class="small faint grow">Claude · ${claudeCost(p)}</span></div></div>`;
}
function claudeKit(p) {
  const row = (label, text) => text ? `<div class="item"><div class="grow"><div class="t">${label}</div><div class="s" style="white-space:pre-wrap">${esc(text)}</div></div>${btn("Copy", {js: "copytext", text}, "btn quiet")}</div>` : "";
  const chapters = (p.chapters || []).map(c => `${c.time} ${c.title}`).join("\n");
  return `<div class="list">${row("YouTube title", p.title)}${row("YouTube description", p.description + (chapters ? "\n\n" + chapters : ""))}${row("TikTok", p.tiktok)}${row("Instagram", p.instagram)}${row("Shorts", p.shorts)}${row("Hashtags", (p.hashtags || []).map(t => "#" + t).join(" "))}</div>${claudeWarn(p.warn)}`;
}
const claudeStudio = VIEWS.studio.render;
VIEWS.studio.render = function (...args) {
  const done = claudeStudio.apply(this, args);  // its brief is drawn before its first await, so it is on the page now
  if (claudeOn() && $("#stfollowup") && !$("#stplanbox")) $("#stfollowup").insertAdjacentHTML("afterend", `<div id="stplanbox" style="margin-top:8px"><button class="btn quiet" data-js="claudescript">Write my plan with Claude</button><p class="help">Paid API, a few cents: a hook, talking points with what to show, and a close from your brief, plus Keep, Cut and Notes for the editor. Only the brief's text is sent.</p><div id="stplan">${claudePlan()}</div></div>`);
  return done;
};
const claudeCard = VIEWS.studio.card;
VIEWS.studio.card = function (r) {
  const html = claudeCard.call(this, r);
  if (!claudeOn() || !r.bytes || ["queued", "editing", "recording"].includes(r.state)) return html;
  const kits = (r.exports || []).filter(e => e.captions).map(e => `<details class="disclosure"><summary>Posting text · ${esc(e.title)}</summary>${e.publish ? claudeKit(e.publish) : '<p class="small muted">YouTube title and description, TikTok, Instagram and Shorts captions and hashtags, from what you say in it.</p>'}${btn(e.publish ? "Write it again with Claude" : "Write it with Claude", {js: "claudepublish", id: r.id, file: e.file}, "btn quiet")}</details>`).join("");
  return html + `<div class="bar" style="margin-top:8px">${btn("Plan with Claude & edit", {js: "claudeedit", id: r.id}, "btn quiet")}<span class="small faint grow">Paid API, about 5–20¢ · sends the transcript, your brief and the notes on what the camera saw, as text; never the video or its frames</span></div>${kits}`;
};

Object.assign(JS, {
  claudeask: (d, el) => claudeBusy(el, "Asking Claude…", async () => {
    const s = CLAUDE.box[d.scope] ||= {q: ""}, q = ($("#cq")?.value || "").trim(), video = d.scope === "video";
    if (d.preset === "ask" && q.length < 3) throw Error("Type your question for Claude first.");
    s.q = q;
    const ask = d.preset === "ask" ? q : "";
    const r = await askClaude(video ? "video.ask" : "sites.ask", video ? {preset: d.preset, q: ask}
      : {site: d.scope.slice(6), preset: d.preset, q: ask, days: $("#smdays")?.value || VIEWS.sites.form.days});
    Object.assign(s, {answer: r.answer, jobs: r.jobs, warn: r.warn, usd: r.usd, at: new Date().toLocaleTimeString([], {hour: "numeric", minute: "2-digit"})});
    if ($("#cbox")?.dataset.scope === d.scope) put($("#canswer"), claudeAnswer(s));
  }),
  claudeprice: d => { CLAUDE.say = d.say; openPage("pricing"); },
  claudenote: (d, el) => claudeBusy(el, "Drafting…", async () => {
    const f = VIEWS.sites.form, site = VIEWS.sites.site, typed = ($("#smnote")?.value || "").trim();
    // what Ben typed is his wish for the note; Claude's own last draft is not (its numbers may be another period's)
    const r = await askClaude("sites.note", {site, days: $("#smdays")?.value || f.days, hint: typed === CLAUDE.noteDraft ? "" : typed});
    if (VIEWS.sites.site !== site) return;  // written for the site being left: it must not ride along to another client's
    f.note = CLAUDE.noteDraft = r.note;
    if (page === "sites" && $("#smnote")) $("#smnote").value = r.note;
    toast(r.warn?.length ? r.warn.join(" ") : `Drafted by Claude (${claudeCost(r)}): read it before you export`, !!r.warn?.length);
  }),
  claudecheck: (d, el) => claudeBusy(el, "Checking…", async () => {
    const v = VIEWS.pricing, brand = v.brand, asked = JSON.stringify(v.state);
    const r = await askClaude("pricing.check", {state: v.state, brand});
    // kept even when Ben looked at another page meanwhile (it was paid for); stale if the quote changed while asking
    CLAUDE.advice = {...r, brand, stale: brand === v.brand && JSON.stringify(v.state) !== asked};
    if (page === "pricing" && brand === v.brand) put($("#qadvice"), claudeAdvice());
  }),
  claudeline: d => { const el = $("#qq-" + d.id); el?.focus(); el?.scrollIntoView({block: "center"}); },
  claudewrite: () => {
    CLAUDE.kind = "send"; CLAUDE.message = null;
    modal("Write to the customer", `<p class="small muted" style="margin-top:0">Claude writes it from the quote on screen; you read it and send it yourself. Paid API, about 2¢.</p>
      <div class="seg" role="group" aria-label="What to write">${[["send", "With the quote"], ["followup", "Follow-up"], ["pushback", "They pushed back on price"]].map(([k, l]) => `<button data-js="claudekind" data-v="${k}" aria-pressed="${k === "send"}" class="${k === "send" ? "on" : ""}">${l}</button>`).join("")}</div>
      <textarea id="cwsaid" rows="3" maxlength="2000" hidden aria-label="What the customer said" placeholder="Paste what the customer said about the price…" style="width:100%;margin-top:8px"></textarea><div id="cwout"></div>`,
      btn("Close", {js: "close"}, "btn quiet") + btn("Write it", {js: "claudewriteit"}, "btn go"));
  },
  claudekind: d => {
    CLAUDE.kind = d.v;
    document.querySelectorAll('[data-js="claudekind"]').forEach(b => { b.classList.toggle("on", b.dataset.v === d.v); b.setAttribute("aria-pressed", String(b.dataset.v === d.v)); });
    $("#cwsaid").hidden = d.v !== "pushback";
  },
  claudewriteit: (d, el) => claudeBusy(el, "Writing…", async () => {
    const v = VIEWS.pricing, r = await askClaude("pricing.message", {state: v.state, brand: v.brand, kind: CLAUDE.kind, said: $("#cwsaid")?.value || ""});
    CLAUDE.message = r;
    put($("#cwout"), claudeMessage(r));
  }),
  claudecopymsg: () => navigator.clipboard.writeText(`${$("#cwsubject").value}\n\n${$("#cwbody").value}`).then(() => toast("Copied: paste it into your email")),
  claudecredit: () => {
    const v = VIEWS.pricing, c = CLAUDE.message?.credit;
    if (!c || page !== "pricing") return;
    v.state.credit = {reason: c.reason, amount: c.amount};
    closeModal(); v.draw(); v.edited();
    toast("Credit added with its reason: check the new total before you send.");
  },
  claudescript: (d, el) => claudeBusy(el, "Writing your plan…", async () => {
    const brief = {};
    for (const k of ["goal", "audience", "keep", "remove", "notes", "seconds"]) brief[k] = $("#st" + k)?.value || "";
    CLAUDE.plan = await askClaude("studio.script", {brief});
    if (page === "studio") put($("#stplan"), claudePlan());
  }),
  claudeuseplan: () => {
    const p = CLAUDE.plan;
    if (!p) return;
    for (const k of ["keep", "remove", "notes"]) if (p[k] && $("#st" + k)) $("#st" + k).value = p[k].slice(0, 2000);
    toast("Keep, Cut and Notes are filled in from the plan: check them before you record.");
  },
  claudeedit: (d, el) => claudeBusy(el, "Starting…", async () => {
    await api("studio/edit", {id: d.id, planner: "claude"});
    toast("Editing: Claude plans the cut once the transcript is ready.");
    VIEWS.studio.refresh();
  }),
  claudepublish: (d, el) => claudeBusy(el, "Writing…", async () => {
    const r = await askClaude("studio.publish", {id: d.id, file: d.file});
    toast(`Posting text written by Claude (${claudeCost(r)})`);
    if (page === "studio") VIEWS.studio.refresh();
  }),
  claudepost: (d, el) => claudeBusy(el, "Writing…", async () => {
    const r = await askClaude("clip.post", {run: d.run, file: d.file});
    toast(`Post written by Claude (${claudeCost(r)})`);
    if (page === "video") VIEWS.video.render();
  })
});
