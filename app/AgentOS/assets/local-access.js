/* Internet permissions are independent of recording analysis and cloud APIs. */
const localWeb = {enabled:false,unrestricted:false,busy:false};
function drawLocalWeb() {
  const button = $('#webstate');
  if (button) {
    button.textContent = localWeb.enabled ? 'Web search: on' : 'Web search: off';
    button.setAttribute('aria-checked',String(localWeb.enabled));
    button.disabled = localWeb.busy;
  }
  for (const key of ['enabled','unrestricted']) {
    const el = $('#web-' + key);
    if (el) { el.checked=localWeb[key]; el.disabled=localWeb.busy; }
  }
  // the second switch only means something while the first is on and such a model is installed (models.table says so)
  if ($('#web-also')) $('#web-also').hidden = !(localWeb.enabled && VIEWS.models.unrestricted);
}
async function loadLocalWeb() {
  try { Object.assign(localWeb,await api('local-web')); drawLocalWeb(); }
  catch { if ($('#webstate')) { $('#webstate').textContent='Web search: not available'; $('#webstate').disabled=true; } }
}
async function saveLocalWeb(next) {
  if (localWeb.busy) return;
  localWeb.busy=true; drawLocalWeb();
  try {
    await api('action',{do:'localweb.save',settings:next});
    Object.assign(localWeb,next);
    toast(next.enabled ? 'The AI on this PC can look things up online.' : 'The AI on this PC stays offline.');
  } catch(e) { toast(e.message,true); }
  finally { localWeb.busy=false; drawLocalWeb(); }
}
const WEBASK = 'Turn on web search? HyperDesk then sends a search made from your question to Bing and reads up to two public pages. Your files and saved notes are never sent.';
// the switch by the message box: what it sends is said once, the first time it is turned on (Settings says it beside its own switch)
JS.localwebtoggle = async () => {
  if (!localWeb.enabled && !localStorage.webtold) { if (!await sure(WEBASK,'Turn it on')) return; localStorage.webtold='1'; }
  return saveLocalWeb({enabled:!localWeb.enabled,unrestricted:localWeb.unrestricted});
};
const originalModelsRender = VIEWS.models.render;
VIEWS.models.render = async function() {
  await originalModelsRender.call(this);
  if (page!=='models' || !$('#mtable')) return;
  // Models opened twice in a row (a double-click on its row) runs this twice over one page: without this the second
  // panel's switches did nothing, since every id here finds the first
  $('.access-panel')?.remove();
  $('#mtable').insertAdjacentHTML('afterend',`<section class="access-panel" aria-label="Looking things up online">
    <label class="access-switch"><span><strong>Let the AI on this PC look things up online</strong><small>One search and up to two pages for each question, with links to them. Free.</small></span><input id="web-enabled" type="checkbox" role="switch"></label>
    <label class="access-switch" id="web-also" hidden><span><strong>Also for the unrestricted ones</strong></span><input id="web-unrestricted" type="checkbox" role="switch"></label>
    <details><summary>What gets sent?</summary><p class="small muted">A search made from your question goes to Bing, and up to two public pages are opened from this PC. Attached files, saved notes and earlier messages are never part of it. It never signs in anywhere or posts anything.</p></details></section>`);
  await loadLocalWeb();
  if (!$('#web-enabled')) return;  // the page was left while it loaded
  for (const key of ['enabled','unrestricted']) $('#web-'+key).onchange = e => {
    const next={enabled:localWeb.enabled,unrestricted:localWeb.unrestricted}; next[key]=e.target.checked; saveLocalWeb(next);
  };
};
loadLocalWeb();
