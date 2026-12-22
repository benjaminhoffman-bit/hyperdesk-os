/* A guided local webcam take. Media is streamed to disk, never sent to a cloud model. */
I.studio = '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4" fill="currentColor"/>';
// A take ends itself, saved, before something else can end it unsaved. 2026-10-30: two 4K takes stopped being saved one
// fragment short of 4 GiB (about 15.7 minutes at 35 Mbps) and were never finished, with no error anywhere. So a take
// stops at 3.8 GiB of delivered video, at 30 minutes, or at 14:40 with visual review on: that reads up to 900 s
// (studio_vision.MAX_SECONDS), and the stop can come 20 s late: a hidden window's timer sleeps for up to a minute,
// and video arrives in pieces of about 100 frames (those takes), one every 20 s from a camera down to 5 fps in the dark.
const STUDIO = {bytes: 3.8 * 2**30, seconds: 1800, visual: 880, audio: 256000};
const STUDIO_ANSWERS = ['goal', 'audience', 'keep', 'remove', 'target', 'seconds'];
const studioRate = pixels => pixels > 2560*1440 ? 35000000 : pixels > 1280*720 ? 12000000 : 8000000;  // video bits a second
// How long a take can run, in seconds: its time limit, or sooner where the size limit comes first (4K: about 15 minutes).
const studioLength = (pixels, visual) => Math.min(visual ? STUDIO.visual : STUDIO.seconds, STUDIO.bytes*8 / (studioRate(pixels)+STUDIO.audio));
const studioState = {stream: null, recorder: null, busy: false, pending: [], count: 0, rid: '', why: '', bytes: 0, heard: 0, gap: 0,
  pumping: null, error: '', misses: 0, started: 0, timer: null, rows: [], form: {}, questionList: []};
try { studioState.form = JSON.parse(localStorage.getItem('studio-brief') || '{}'); } catch {}
const studioUrl = (id, name) => `/api/studio/file?id=${id}&name=${encodeURIComponent(name)}&t=${T}`;
const studioMessage = message => { if ($('#stmessage')) $('#stmessage').textContent = message; };
function studioTracksOff() {
  studioState.stream?.getTracks().forEach(track => track.stop());
  studioState.stream = null;
}
// A take that ends by itself says why, and keeps saying it: the save messages would replace it within a second.
function studioEnd(why) {
  const s = studioState;
  s.why = why; studioMessage(why + ' Saving what was recorded…');
  if (s.recorder?.state === 'recording') s.recorder.stop();
}
window.studioCanLeave = () => {
  if (studioState.busy || studioState.recorder || studioState.pending.length) {
    toast('Finish recording and saving before leaving this page.', true); return false;
  }
  if ($('#stgoal')) studioState.form = studioRead('st');  // kept for when Ben comes back
  studioTracksOff(); return true;
};
addEventListener('beforeunload', e => {
  if (studioState.busy || studioState.recorder || studioState.pending.length) { e.preventDefault(); e.returnValue = ''; }
  else studioTracksOff();
});
// the answers in the boxes `p` (st: the page, sb: the Create edit box), with answered questions folded into the notes
function studioRead(p) {
  const f = {};
  for (const key of STUDIO_ANSWERS) f[key] = $(`#${p}${key}`).value.trim();
  f.notes = [$(`#${p}notes`).value, ...(p === 'st' ? studioState.questionList.map((q, i) => $('#stanswer' + i)?.value.trim() ? `${q} ${$('#stanswer' + i).value.trim()}` : '') : [])].filter(Boolean).join('\n').slice(0, 2000);
  f.visual = $(`#${p}visual`)?.checked === true;
  return f;
}
// a take can start without a word about it (`whole` off): its edit can't
function studioBrief(p = 'st', whole = true) {
  const f = studioRead(p);
  if (whole && !(f.goal && f.keep)) throw Error('Say what this video is and what must stay in.');
  if (+f.seconds < 10 || +f.seconds > 180) throw Error('The longest clip must be between 10 and 180 seconds.');
  if (p === 'st') { studioState.form = f; if ($('#stremember').checked) localStorage.setItem('studio-brief', JSON.stringify(f)); }
  return f;
}
function studioControls() {
  const s = studioState, recording = !!s.recorder, now = recording ? 'ststop' : s.stream ? 'strecord' : 'stconnect';
  if (!$('#stconnect')) return;
  for (const id of ['stconnect', 'strecord', 'ststop']) { $('#' + id).hidden = id !== now; $('#' + id).disabled = s.busy && !recording; }
  $('#stmark').hidden = !recording;
  $('#stmicbox').hidden = !s.stream; $('#stdisconnect').hidden = !s.stream || recording;
  $('#stoff').hidden = !!s.stream;
  $('#stretry').hidden = !s.error;
  $('#stretry').classList.toggle('go', !!s.error); $('#strecord').classList.toggle('go', !s.error);  // an end not saved yet comes first
  // what the take was started with can't change under it; the answers about the video can, until its edit starts
  for (const id of ['stcamera', 'stmicrophone', 'stquality', 'stvisual', 'stdisconnect']) $('#' + id).disabled = recording || s.busy;
}
async function studioDevices() {
  const devices = await navigator.mediaDevices.enumerateDevices();
  for (const [id, kind, noun] of [['stcamera', 'videoinput', 'Camera'], ['stmicrophone', 'audioinput', 'Microphone']]) {
    const el = $('#' + id), previous = el.value;
    el.innerHTML = devices.filter(d => d.kind === kind).map((d, i) => `<option value="${esc(d.deviceId)}">${esc(d.label || noun + ' ' + (i+1))}</option>`).join('');
    if ([...el.options].some(o => o.value === previous)) el.value = previous;
  }
}
async function studioCamera() {
  const s = studioState;
  if (s.recorder || s.busy) return;
  s.busy = true; studioControls();
  studioTracksOff();
  try {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) throw Error('Open HyperDesk in Microsoft Edge to record with a webcam.');
    const camera = $('#stcamera').value, mic = $('#stmicrophone').value;
    const height = Number($('#stquality').value) || 2160;
    s.stream = await navigator.mediaDevices.getUserMedia({
      video: {width: {ideal: Math.round(height*16/9)}, height: {ideal: height}, frameRate: {ideal: 30, max: 30}, ...(camera ? {deviceId: {exact: camera}} : {})},
      audio: {echoCancellation: true, ...(mic ? {deviceId: {exact: mic}} : {})}});
    if (page !== 'studio') { studioTracksOff(); return; }
    $('#stpreview').srcObject = s.stream;
    await studioDevices();
    const actualCamera = s.stream.getVideoTracks()[0]?.getSettings().deviceId;
    const actualMic = s.stream.getAudioTracks()[0]?.getSettings().deviceId;
    if (actualCamera) $('#stcamera').value = actualCamera;
    if (actualMic) $('#stmicrophone').value = actualMic;
    for (const track of s.stream.getTracks()) track.addEventListener('ended', () => {
      if (s.recorder?.state === 'recording') return studioEnd('A camera or microphone disconnected, so recording stopped.');
      if (s.busy || !s.stream?.getTracks().includes(track)) return;
      studioTracksOff(); studioControls(); studioMessage('The camera or microphone was unplugged. Turn the camera on again when it is back.');
    });
    const settings = s.stream.getVideoTracks()[0]?.getSettings() || {};
    studioMessage(`Camera ready, ${settings.height >= 2160 ? '4K' : settings.height >= 1080 ? 'Full HD' : settings.height >= 720 ? 'HD' : `${settings.width || '?'} × ${settings.height || '?'}`}. Say something: the mic bar should move.`);
    // A live level meter makes the selected microphone visible without playing it back.
    s.audio?.close(); s.audio = new AudioContext();
    const input = s.audio.createMediaStreamSource(s.stream), analyser = s.audio.createAnalyser();
    analyser.fftSize = 256; input.connect(analyser);
    const levels = new Uint8Array(analyser.fftSize);
    clearInterval(s.meter);
    s.meter = setInterval(() => {
      if (!s.stream) { clearInterval(s.meter); s.audio?.close(); s.audio = null; return; }
      analyser.getByteTimeDomainData(levels);
      const peak = Math.max(...levels.map(v => Math.abs(v-128))) / 128;
      if ($('#stlevel')) $('#stlevel').value = peak;
    }, 150);
  } catch(e) { studioTracksOff(); studioMessage(({NotAllowedError: 'The camera or microphone is blocked. Allow both for HyperDesk (the icon at the left of the title bar), then try again.', NotFoundError: 'No camera with a microphone was found. Plug one in, then try again.', NotReadableError: 'Another program is using the camera. Close it, then try again.', OverconstrainedError: 'The camera or microphone you picked is not connected. Plug it in, or pick another under More options, then try again.'})[e.name] || 'The camera could not open: ' + e.message);
    if (e.name === 'OverconstrainedError') await studioDevices(); }
  finally { s.busy = false; studioControls(); }
}
async function studioDrain() {
  const s = studioState;
  if (s.pumping) return s.pumping;
  s.pumping = (async () => {
    while (s.pending.length) {
      const blob = s.pending[0];
      await api('studio/chunk', {id: s.rid, number: s.count, data: await toBase64(blob)});
      s.count++; s.pending.shift();
    }
  })();
  // counted once per pump: callers that join a running pump return above
  try { await s.pumping; s.misses = 0; } catch (e) { s.misses++; throw e; } finally { s.pumping = null; }
}
// toBase64 rejects with FileReader's error event, which has no message: "Saving paused: undefined", and no Retry button
const studioWhy = e => e.message || 'part of the recording could not be read.';
async function studioSaved() {
  const s = studioState, why = s.why && s.why + ' ';
  s.busy = true; s.error = ''; studioControls(); studioMessage(why + 'Saving the last part of your recording…');
  try {
    await studioDrain();
    await api('studio/finish', {id: s.rid, count: s.count});
    studioMessage(why + 'Recording saved on this PC.');
    let editing = false;
    if ($('#stauto').checked) {
      // the answers as they are now: they could be typed while the take ran
      try { await api('studio/edit', {id: s.rid, brief: studioBrief()}); editing = true; studioMessage(why + 'Recording saved, and your edit is queued.'); }
      catch(e) { studioMessage(why + 'Recording saved. No edit yet: ' + e.message); }
    }
    $('#stnext').innerHTML = `<div class="bar">${editing ? '' : btn('Create edit', {now: 1, js: 'stedit', id: s.rid})}${btn('See my recordings', {page: 'studio', tab: 'takes'}, 'btn quiet')}</div>`;
    await VIEWS.studio.refresh();
  } catch(e) { s.error = studioWhy(e); studioMessage('Saving paused: ' + s.error + ' Keep this window open and press Retry saving.'); }
  finally { s.busy = false; studioControls(); }
}
async function studioRecord() {
  const s = studioState;
  if (s.busy || s.recorder || !s.stream) return;
  if (s.pending.length && !await sure('The end of your last recording is not saved yet. A new recording throws that part away. Retry saving keeps it.', 'Throw it away and start')) return;
  try {
    const brief = studioBrief('st', false);
    s.busy = true; studioControls(); $('#stnext').innerHTML = '';
    const mime = ['video/mp4;codecs=avc1.640033,mp4a.40.2', 'video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm', 'video/mp4'].find(x => MediaRecorder.isTypeSupported(x));
    if (!mime) throw Error('This browser cannot record a supported video format. Try Edge.');
    const r = await api('studio/start', {brief, mime});
    Object.assign(s, {rid: r.id, count: 0, pending: [], error: '', misses: 0, why: '', bytes: 0, gap: 0, started: performance.now()});
    s.heard = s.started;
    const settings = s.stream.getVideoTracks?.()[0]?.getSettings?.() || {width:1920,height:1080};
    const pixels = settings.width*settings.height, about = Math.round(studioLength(pixels, brief.visual)/60);
    const recorder = new MediaRecorder(s.stream, {mimeType: mime, videoBitsPerSecond: studioRate(pixels), audioBitsPerSecond: STUDIO.audio});
    s.recorder = recorder;
    // The take's own limits, asked on every piece of video as well as by the timer: a hidden window's timer can run a
    // minute late, the video still arrives.
    const limits = () => {
      const now = performance.now();
      if (recorder.state !== 'recording') return;
      if (s.bytes >= STUDIO.bytes) studioEnd(`This take reached the ${STUDIO.bytes/2**30} GB size limit, so recording stopped. Start another take to keep going.`);
      else if (now-s.started >= (brief.visual ? STUDIO.visual : STUDIO.seconds)*1000) studioEnd(brief.visual
        ? 'Recording stopped at the 15-minute limit for takes with visual review. Start another take to keep going.'
        : 'Recording stopped at the 30-minute limit. Start another take to keep going.');
      // Quiet for 10 s, or for three times the longest wait so far: the 2026-10-30 takes hold one MP4 fragment per
      // 3.3 s at 30 fps (about 100 frames), which is one per 10 s from a camera that drops to 10 fps in a dark room.
      // A recorder that has delivered nothing yet gets 30 s.
      else if (now-s.heard > (s.gap ? Math.max(10000, 3*s.gap) : 30000)) studioEnd('The recorder stopped delivering video, so recording ended early.');
    };
    recorder.ondataavailable = e => {
      if (e.data.size) {
        const now = performance.now();
        if (s.bytes) s.gap = Math.max(s.gap, now-s.heard);
        s.heard = now; s.bytes += e.data.size;
      }
      for (let offset = 0; offset < e.data.size; offset += 1024*1024) s.pending.push(e.data.slice(offset, offset + 1024*1024));
      if (s.pending.reduce((sum, b) => sum + b.size, 0) > 64*1024*1024 && recorder.state === 'recording') studioEnd('Saving fell behind the camera, so recording stopped.');
      studioDrain().catch(e => {  // the failed chunk stays queued and the server skips a resend: retry on the next events
        s.error = studioWhy(e);
        if (s.misses >= 3 && recorder.state === 'recording') studioEnd('Saving failed three times in a row, so recording stopped.');
      });
      limits();
    };
    recorder.onerror = e => { if (s.recorder === recorder) studioEnd('The recorder stopped unexpectedly.'); };
    recorder.onstop = async () => {
      clearInterval(s.timer); s.recorder = null;
      // the camera stays on for the next take, unless a part of it is gone
      if (s.stream?.getTracks().some(t => t.readyState === 'ended')) studioTracksOff();
      await studioSaved();
    };
    recorder.start(1500);
    s.timer = setInterval(() => {
      if (recorder.state !== 'recording') return;  // stopping: the reason stays on screen
      const elapsed = Math.floor((performance.now()-s.started)/1000);
      studioMessage(`Recording · ${Math.floor(elapsed/60)}:${String(elapsed%60).padStart(2,'0')} of about ${about} min · saving to this PC`);
      limits();
    }, 500);
    studioMessage('Recording…');
  } catch(e) { toast(e.message, true); }
  finally { s.busy = false; studioControls(); }
}
// the two answers an edit needs, and everything else about it: on the page (ids st…) and in the box Create edit opens (sb…)
const studioAsk = (p, f) => `<div class="field say"><label for="${p}goal">What is this video?</label><textarea id="${p}goal" rows="3" maxlength="2000" placeholder="A walkthrough of my new product, for YouTube and a few short clips.">${esc(f.goal || '')}</textarea>${micBtn(`#${p}goal`, 'Speak what this video is')}</div>
  <div class="field say"><label for="${p}keep">What must stay in?</label><textarea id="${p}keep" rows="2" maxlength="2000" placeholder="The reveal, the three main steps and the result.">${esc(f.keep || '')}</textarea>${micBtn(`#${p}keep`, 'Speak what must stay in')}</div>`;
const studioOptions = (p, f) => `<div class="field"><label for="${p}remove">What should be cut?</label><textarea id="${p}remove" rows="2" maxlength="2000">${esc(f.remove || 'Long pauses, repeated takes and off-topic filler.')}</textarea></div>
  <div class="field"><label for="${p}audience">Who is it for?</label><input id="${p}audience" maxlength="2000" value="${esc(f.audience || '')}" placeholder="New customers, beginners, my followers"></div>
  <div class="field"><label for="${p}notes">Anything else?</label><textarea id="${p}notes" rows="2" maxlength="2000" placeholder="Tone and pace">${esc(f.notes || '')}</textarea></div>
  <div class="cols"><div class="field"><label for="${p}target">What do you want back?</label><select id="${p}target">${[['both','The video and short clips'],['full','Only the video'],['clips','Only short clips']].map(([v,l])=>`<option value="${v}" ${f.target===v?'selected':''}>${l}</option>`).join('')}</select></div>
  <div class="field"><label for="${p}seconds">Longest clip, in seconds</label><input id="${p}seconds" type="number" min="10" max="180" value="${esc(f.seconds || 45)}"></div></div>
  <label class="vtick"><input type="checkbox" id="${p}visual" ${f.visual!==false?'checked':''}><span>Watch what happens on screen<small>The AI on this PC also looks at the picture, so silent moments that matter stay in. Slower, and a take stops at 15 minutes.</small></span></label>`;
const studioWords = {recorded: 'Ready to edit', queued: 'Waiting to edit', editing: 'Editing', done: 'Done', failed: 'Did not finish', recording: 'Recording'};
const studioWhen = t => new Date(t*1000).toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'});
VIEWS.studio = {
  loading: false, last: '',
  async render() {
    const f = studioState.form;
    studioState.questionList = [];
    show(`${head('Record', 'Film yourself or this screen. Every recording stays on this PC.')}<div id="sttabs"></div><div id="stlive"></div>
      <div id="stcam" class="stcam"><div>
        <div class="stview"><video id="stpreview" autoplay muted playsinline></video><p id="stoff">Your camera is off</p></div>
        <div class="bar stgo"><button class="btn go" id="stconnect" data-js="stconnect">Turn on camera</button><button class="btn go" id="strecord" data-js="strecord" hidden>Start recording</button><button class="btn go" id="ststop" data-js="ststop" hidden>Finish recording</button>
          <button class="btn" id="stmark" data-js="stmark" hidden title="Keeps the 10 seconds before it and the 5 after, whatever the edit does">Mark this moment</button><button class="btn" id="stretry" data-js="stretry" hidden>Retry saving</button>
          <label class="stmic small muted" for="stlevel" id="stmicbox" hidden>Mic <meter id="stlevel" min="0" max="1" value="0"></meter></label><button class="btn quiet" id="stdisconnect" data-js="stdisconnect" hidden>Turn off</button></div>
        <p id="stmessage" role="status" aria-live="polite" class="note">Nothing is recorded until you press Start recording.</p><div id="stnext"></div>
      </div><section class="surface" aria-label="About this video">${studioAsk('st', f)}
        <p class="help">Only the edit needs these. You can answer while you record, or after.</p>
        <label class="vtick"><input id="stauto" type="checkbox" checked><span>Make my edit when I finish</span></label>
        <details class="disclosure"><summary>More options</summary>
          <div class="field"><label for="stcamera">Webcam</label><select id="stcamera"><option value="">Turn on the camera to see names</option></select></div>
          <div class="field"><label for="stmicrophone">Microphone</label><select id="stmicrophone"><option value="">Turn on the camera to see names</option></select></div>
          <div class="field"><label for="stquality">Quality</label><select id="stquality"><option value="2160">Best the camera has, up to 4K</option><option value="1080">Full HD, smaller files</option><option value="720">HD, smallest files</option></select><p class="help">A take saves and stops by itself at its limit: ${[['4K', 3840*2160], ['Full HD', 1920*1080], ['HD', 1280*720]].map(([name, pixels]) => { const seconds = studioLength(pixels); return `${name} about ${Math.round(seconds/60)} minutes (${(seconds*(studioRate(pixels)+STUDIO.audio)/8/2**30).toFixed(1)} GB)`; }).join(', ')}.</p></div>
          ${studioOptions('st', f)}
          <button class="btn quiet" id="stquestions" data-js="stquestions">Ask me questions</button><p class="help">The AI on this PC asks up to three about your video.</p><div id="stfollowup"></div>
          <label class="vtick"><input type="checkbox" id="stremember"><span>Remember these answers for next time</span></label>
        </details></section></div>
      <div id="stscreen" hidden></div><div id="sttakes" hidden><div id="sttools"></div><div id="stlibrary"></div><p class="small muted" id="stelse"></p></div>`);
    for (const id of ['stcamera', 'stmicrophone', 'stquality']) $('#' + id).onchange = () => { if (studioState.stream) studioCamera(); };
    this.draw(); studioControls();
    const r = await api('studio?tools=1').catch(e => (toast(e.message,true), null));
    if (!r || page !== 'studio') return;
    this.screen = r.screen;
    const t = r.tools || {}, missing = t.ffmpeg === false || t.ffprobe === false ? 'FFmpeg is not installed yet, so a recording can be saved but not edited.' : t.transcription === false || t.quality_model === false ? 'Speech to text is not set up yet, so a recording can be saved but not edited.' : '';
    put($('#sttools'), missing && `<div class="note warn">${missing}<div class="bar">${btn('Open Health', {page: 'system', tab: 'health'})}</div></div>`);
    this.list(r.recordings); this.draw();
  },
  async refresh() {
    if (this.loading || page !== 'studio') return;
    this.loading = true;
    try { const r = await api('studio' + (this.screen?.obs ? '?tools=1' : '')); if (page === 'studio') { this.screen = r.screen || this.screen; this.list(r.recordings); this.draw(); } }  // while it says to close OBS: is it closed?
    catch(e) { toast(e.message,true); } finally { this.loading = false; }
  },
  live() { if (studioState.recorder || studioState.busy) this.draw(); else this.refresh(); },
  // the tabs show and hide: the camera's picture, a take being recorded and a video playing are never drawn again
  draw() {
    const at = this.tab || 'camera', s = studioState;
    // nothing films, records or plays behind another tab without a word
    if (at !== 'takes') document.querySelectorAll('#sttakes video').forEach(v => v.pause());
    if (at !== 'camera' && s.stream && !s.recorder && !s.busy) { studioTracksOff(); studioControls(); if (/^Camera ready/.test($('#stmessage').textContent)) studioMessage('Your camera is off.'); }  // how a take ended stays readable
    put($('#stlive'), at === 'camera' || !s.recorder ? '' : `<div class="note"><span class="busydot"></span> Your camera is recording. ${btn('Finish recording', {js: 'ststop'})}</div>`);
    put($('#sttabs'), tabs('studio', [['camera', 'Camera'], ['screen', 'Screen'], ['takes', 'My recordings', studioState.rows.length]]));
    for (const [id, tab] of [['#stcam', 'camera'], ['#stscreen', 'screen'], ['#sttakes', 'takes']]) if ($(id)) $(id).hidden = tab !== at;
    put($('#stscreen'), this.screens());
    if (this.screen) put($('#stelse'), `Screen recordings are files in ${esc(this.screen.folder)}. ${btn('Open folder', {do: 'screen.folder'}, 'btn quiet')}`);
  },
  screens() {  // OBS records the screen (screenrec.py); S.screen says since when, and is missing on an older server
    const s = this.screen, since = S?.screen?.since, stop = btn('Stop recording', {do: 'screen.stop'}, 'btn danger');
    return `${since ? `<section class="surface strec"><h3>Recording ${S.screen.mode === '3d' ? 'your screen' : 'your game'}</h3><p><span class="sttime" data-since="${since}"></span></p>${stop}<p class="small">You can leave this page: Stop recording stays at the top of HyperDesk. F18 and F19 stop it too.</p></section>`
      : `<div class="stmodes">${[['gaming', 'Record a game', 'Smooth motion (60 frames a second), with the game’s sound and your microphone.', 'video'], ['3d', 'Record 3D work', 'The whole screen at 30 frames a second. Half the size, for modeling and tutorials.', 'sites']].map(([mode, name, say, pic]) => `<button class="stmode" data-do="screen.start" data-mode="${mode}">${icon(pic)}<b>${name}</b><span>${say}</span></button>`).join('')}</div>
        ${s?.obs ? '<p class="note warn">OBS is open. Close it first, then start from here.</p>' : ''}${S && S.screen === undefined ? stop : ''}`}
      <p class="small muted">Saves to ${s ? `${esc(s.folder)}, ${s.free_gb} GB free` : 'your recordings folder'}. ${btn('Open folder', {do: 'screen.folder'}, 'btn quiet')}</p>`;
  },
  list(rows) {
    studioState.rows = rows;
    const box = $('#stlibrary');
    if (!box) return;
    if (!rows.length) { box.innerHTML = `<div class="empty"><h3>No recordings yet</h3><p>Your camera takes and their edits show up here.</p>${btn('Record with my camera', {page: 'studio', tab: 'camera'})}</div>`; return; }
    // one card per take, redrawn only when that take changed: an edit's progress must not stop a video playing in another
    const old = new Map([...box.children].filter(c => c.dataset.id).map(c => [c.dataset.id, c]));
    box.querySelector('.empty')?.remove();
    let prev = null;
    for (const r of rows) {
      const sig = JSON.stringify(r);
      let el = old.get(r.id);
      old.delete(r.id);
      if (!el) { el = document.createElement('article'); el.className = 'projectcard'; el.dataset.id = r.id; }
      if (el._sig !== sig) {  // what was open in it stays open
        const open = [...el.querySelectorAll('details[open] > summary')].map(s => s.textContent);
        el._sig = sig; el.innerHTML = this.card(r);
        for (const s of el.querySelectorAll('details > summary')) if (open.includes(s.textContent)) s.parentElement.open = true;
      }
      if ((prev ? prev.nextElementSibling : box.firstElementChild) !== el) prev ? prev.after(el) : box.prepend(el);
      prev = el;
    }
    old.forEach(el => el.remove());
  },
  card(r) {
    // A take whose page closed or died before it was finished (two from 2026-10-30 are): "Recording" was all it said.
    const stuck = r.state==='recording' && r.id!==studioState.rid && r.bytes && Date.now()/1000-(r.updated || r.created)>60;
    const free = !['queued','editing','recording'].includes(r.state), first = r.exports?.[0], long = r.analytics?.original_seconds || r.updated-r.created;
    const main = stuck ? btn('Recover saved portion', {js: 'strecover', id: r.id, count: r.next}) : r.job ? btn('Stop editing', {js: 'stcancel', job: r.job}, 'btn quiet')
      : !free ? '' : r.state==='done' && first ? btn('Watch', {js: 'stwatch', id: r.id}) : btn(r.state==='failed' ? 'Try again' : 'Create edit', {js: 'stedit', id: r.id});
    const files = r.bytes ? `<a class="btn quiet" href="${studioUrl(r.id,r.source)}" download>Save the original</a>${btn('Show in folder', {do: 'studio.show', id: r.id, file: r.source}, 'btn quiet')}` : '';
    const edited = (r.exports || []).map((e, i) => `<details class="sttake"${i ? '' : ' data-first'}><summary>${esc(e.title)} <span class="muted">${clock(e.seconds)}${e.edit !== first.edit ? ' · earlier edit' : ''}</span></summary>${e.reason?`<p class="small">${esc(e.reason)}</p>`:''}<video controls preload="none" playsinline src="${studioUrl(r.id,e.file)}">${e.captions ? `<track kind="captions" label="English" srclang="en" default src="${studioUrl(r.id,e.captions)}">` : ''}</video><div class="bar"><a class="btn quiet" href="${studioUrl(r.id,e.file)}" download>Save the video</a>${e.captions ? `<a class="btn quiet" href="${studioUrl(r.id,e.captions)}" download>Save the captions</a>` : ''}${btn('Show in folder', {do: 'studio.show', id: r.id, file: e.file}, 'btn quiet')}</div>${free ? VIEWS.studio.post(r, e) : ''}</details>`);
    const say = r.state==='done' ? (r.message || '').replace('Your edit is ready. Preview it below; your original is kept.', '').trim() : ['recorded', 'recording'].includes(r.state) ? '' : r.message, now = edited.filter((_, i) => r.exports[i].edit === first.edit);
    const state = stuck ? 'Unfinished' : studioWords[r.state] || r.state;
    return `<div class="bar"><div class="grow"><h3>${esc(r.brief.goal ? r.brief.goal.length > 90 ? r.brief.goal.slice(0, 88).trimEnd() + '…' : r.brief.goal : 'Camera recording')}</h3><p class="small muted">${[studioWhen(r.created), long > 0 && clock(long)].filter(Boolean).join(' · ')}</p></div><span class="tag ${stuck || r.state==='failed' ? 'warn' : r.state==='done' ? 'ok' : ''}">${esc(state)}</span>${main}${more((free ? btn(r.state==='recorded' ? 'Create edit with other answers' : 'Edit again with new instructions', {js: 'strevise', id: r.id}, 'btn quiet') : '') + files + (free && r.bytes ? VIEWS.studio.paid(r) : ''))}</div>
      ${stuck ? `<p class="small">This take was never finished: recording stopped before it was saved to the end. Recover saved portion keeps the ${(r.bytes/2**30).toFixed(1)} GB that was saved, ready to edit.</p>` : say ? `<p class="small">${esc(say)}</p>` : ''}
      ${now.join('')}${edited.length > now.length ? `<details class="sttake"><summary>Earlier edits (${edited.length - now.length})</summary>${edited.slice(now.length).join('')}</details>` : ''}
      ${r.analytics || r.visual_events?.length ? `<details class="sttake"><summary>What the editor saw and heard</summary>
        ${r.analytics ? `<p class="small">${clock(r.analytics.removed_seconds)} was cut from the full video. You speak ${r.analytics.words_per_minute} words a minute. ${r.analytics.uncertain_words} words were hard to hear: check them in the captions.</p>` : ''}
        ${r.visual_events?.length ? `<p class="help">${esc(r.visual_coverage?.note || '')} The AI can be wrong about what it saw.</p><div class="evidence-grid">${r.visual_events.map(e=>`<article class="evidence-card"><img loading="lazy" alt="The picture at ${clock(e.frame_times[0])}" src="${studioUrl(r.id,e.thumbnail)}"><div><span class="mono">${clock(e.start)} to ${clock(e.end)}</span> ${e.confidence==='low'?'<span class="tag warn">not sure</span>':''}<p>${esc(e.description)}</p><p class="small muted">${esc(e.reason)}</p><span class="tag ${e.keep?'ok':''}">${e.keep?'Kept':'Not needed'}</span></div></article>`).join('')}</div>` : ''}</details>` : ''}`;
  },
  paid: () => '', post: () => ''  // claude.js: the paid edit in a take's More, and each edited video's posting text
};
// Create edit without the two answers, or with new ones: they are asked for here, filled in with what this take or the page has
function studioInstruct(id, planner = '', now) {
  const r = studioState.rows.find(r => r.id === id), f = now || (r?.brief.goal ? r.brief : studioRead('st'));
  modal('What should the edit be?', studioAsk('sb', f) + `<details class="disclosure"><summary>More options</summary>${studioOptions('sb', f)}</details>`, btn('Cancel', {js: 'close'}, 'btn quiet') + btn('Create edit', {js: 'stinstruct', id, planner}, 'btn go'));
  $(f.goal ? '#sbkeep' : '#sbgoal').focus();
}
const studioTry = async (path, body) => { try { await api(path, body); if (path === 'studio/edit') $('#stnext').innerHTML = ''; await VIEWS.studio.refresh(); return true; } catch(e) { toast(e.message, true); return false; } };
// the big button changes under the pointer: the keyboard's place goes on to the one that took its place
const studioPress = run => async () => { await run(); if ([null, document.body].includes(document.activeElement)) ['stconnect', 'strecord', 'ststop'].map(id => $('#' + id)).find(b => b && !b.hidden)?.focus(); };
Object.assign(JS, {
  stconnect: studioPress(studioCamera), strecord: studioPress(studioRecord),
  ststop: studioPress(async () => {
    if (studioState.recorder?.state === 'recording') studioState.recorder.stop();
    while (studioState.recorder || studioState.busy) await sleep(100);  // until it is saved
  }),
  stdisconnect: studioPress(async () => { studioTracksOff(); studioControls(); studioMessage('Your camera is off.'); }),
  stcancel: async d => { await act({do:'job.cancel',id:d.job},true); VIEWS.studio.refresh(); },
  stretry: studioSaved,
  stmark: async () => { try { await api('studio/mark', {id:studioState.rid,seconds:(performance.now()-studioState.started)/1000}); toast('Marked: the 10 seconds before and the 5 after stay in.'); } catch(e) { toast(e.message,true); } },
  stwatch: d => { const take = document.querySelector(`#stlibrary [data-id="${d.id}"] [data-first]`); take.open = true; take.querySelector('video').play(); },
  stedit: async d => {
    const b = d.now ? studioRead('st') : studioState.rows.find(r => r.id === d.id)?.brief;  // now: the button beside the answers takes them as they are
    if (b && !(b.goal && b.keep)) return studioInstruct(d.id, '', d.now && b);
    let brief;
    try { if (d.now) brief = studioBrief(); } catch(e) { return toast(e.message, true); }
    if (await studioTry('studio/edit', {id:d.id, brief})) toast('Your edit is queued.');
  },
  strevise: d => studioInstruct(d.id),
  stinstruct: async d => {
    let brief;
    try { brief = studioBrief('sb'); } catch(e) { return toast(e.message, true); }
    if (await studioTry('studio/edit', {id:d.id, brief, planner:d.planner})) { closeModal(); toast('Your edit is queued.'); }
  },
  strecover: d => studioTry('studio/finish', {id:d.id, count:+d.count}),
  stquestions: async () => {
    if (!$('#stgoal').value.trim()) { $('#stgoal').focus(); return toast('Say what this video is first.', true); }
    const button = $('#stquestions'); button.disabled = true; button.textContent = 'Thinking of questions…';
    try {
      const r = await api('studio/questions', {goal:$('#stgoal').value});
      if (page !== 'studio') return;
      studioState.questionList = r.questions;
      $('#stfollowup').innerHTML = r.questions.map((q,i)=>`<div class="field"><label for="stanswer${i}">${esc(q)}</label><textarea id="stanswer${i}" rows="2" maxlength="600"></textarea></div>`).join('');
    } catch(e) { toast(e.message,true); }
    finally { button.disabled = false; button.textContent = 'Ask me questions'; }
  }
});
renderTools();
