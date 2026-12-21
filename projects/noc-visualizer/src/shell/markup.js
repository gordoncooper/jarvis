// shell/markup.js: the interface's markup, built inside the root element by createShell. Ids are looked up
// within that root only.
export const MARKUP = `
<div class="stage" id="stage">
  <div class="labels" id="labels"></div>
  <div class="tip" id="tip" hidden></div>
  <div class="load" id="load"><span>loading…</span></div>
</div>

<header class="top glass" id="top">
  <div class="brand"><i class="logo" aria-hidden="true"></i><b>jarvis</b><span>atlas</span></div>
  <div class="ctx"><span id="ctxName">k3s</span><button type="button" class="src" id="srcBtn" aria-haspopup="dialog" title="Where this data comes from"><i></i><span id="srcName">SAMPLE DATA</span></button></div>
  <div class="health" title="Health: 100 minus open findings and alerts, weighted by severity"><canvas id="hRing" width="60" height="60"></canvas><div><b id="hScore" class="num">–</b><small>health</small></div></div>
  <div class="kpis" id="kpis"></div>
  <div class="tools">
    <button type="button" class="cmdbtn refresh" id="refreshBtn" hidden title="Refresh cluster topology snapshot"><span class="spin" aria-hidden="true">↻</span><span id="refreshAge"></span></button>
    <button type="button" class="live" id="live" aria-pressed="true" title="Pause or resume live data (Space)"><i></i><span>LIVE</span></button>
    <button type="button" class="cmdbtn" id="cmdOpen" title="Search and commands"><span>Search</span><span class="kbd">⌘K</span></button>
    <button type="button" class="cmdbtn" id="helpOpen" title="Shortcuts and key (?)"><span class="kbd">?</span></button>
  </div>
</header>

<nav class="alti" id="alti" aria-label="Altitude"></nav>
<nav class="nav glass" id="nav" aria-label="Where you are">
  <button type="button" class="nb" id="navBack" title="Back (Alt+←, Backspace, mouse back button)" aria-label="Back" disabled><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10 3 5 8l5 5"/></svg></button><button type="button" class="nb" id="navFwd" title="Forward (Alt+→)" aria-label="Forward" disabled><svg viewBox="0 0 16 16" aria-hidden="true"><path d="m6 3 5 5-5 5"/></svg></button>
  <ol class="crumbs" id="crumbs"></ol>
</nav>
<div class="camtools glass" id="camtools" role="toolbar" aria-label="Camera and view">
  <button type="button" data-cam="in" title="Zoom in (wheel)" aria-label="Zoom in"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg></button>
  <button type="button" data-cam="out" title="Zoom out (wheel)" aria-label="Zoom out"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8h10"/></svg></button>
  <button type="button" data-cam="home" title="Reset the view (R)" aria-label="Reset the view"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 7.5 8 3l5.5 4.5M4 6.5V13h8V6.5"/></svg></button>
  <button type="button" data-cam="focus" title="Fly to the selection (F)" aria-label="Fly to the selection" disabled><svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="2.2"/><path d="M8 1.5v2.5M8 12v2.5M1.5 8H4M12 8h2.5"/></svg></button>
  <span class="sep" aria-hidden="true"></span>
  <button type="button" data-cam="xray" title="X-ray: while something is selected, the rest turns see-through (X)" aria-label="X-ray" aria-pressed="true"><svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2.5" y="4" width="6" height="8.5" rx="1" stroke-dasharray="1.6 1.4"/><rect x="7.5" y="3.5" width="6" height="9" rx="1"/></svg></button>
  <button type="button" data-cam="labels" title="Labels (L)" aria-label="Labels" aria-pressed="true"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4.5h7l3 3.5-3 3.5h-7z"/></svg></button>
  <button type="button" data-cam="fx" title="Glow and shadows (E)" aria-label="Glow and shadows" aria-pressed="true"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v3M8 11v3M2 8h3M11 8h3M3.8 3.8l2 2M10.2 10.2l2 2M3.8 12.2l2-2M10.2 5.8l2-2"/></svg></button>
</div>
<aside class="panel left glass" id="left" aria-label="Controls"><div class="pin"><button type="button" class="fold" data-fold="left" aria-label="Hide controls" title="Hide (\)">‹</button></div><div class="body" id="leftBody"></div></aside>
<aside class="panel right glass" id="right" aria-label="Inspector" aria-live="polite"><div class="body" id="rightBody"></div></aside>
<button type="button" class="pill glass" id="fndPill" title="What is worth a look (W)"><span>Worth a look</span><b class="badge" id="fndN">0</b></button>
<button type="button" class="unfold left glass" data-fold="left" aria-label="Show controls" hidden>›</button>
<section class="tl glass" id="tl" aria-label="Timeline"></section>

<div class="modal" id="palM" hidden><div class="pal" role="dialog" aria-label="Search and commands"><input id="palIn" placeholder="Find a node, pod, Service, hostname or IP, or a command…" aria-label="Search" autocomplete="off"><ul id="palList" role="listbox"></ul></div></div>

<dialog class="dlg" id="helpDlg" aria-labelledby="helpH"><div class="dlgh"><h2 id="helpH">How Atlas works</h2><button class="x" type="button" data-close aria-label="Close">×</button></div><div id="helpBody"></div></dialog>

<dialog class="dlg" id="srcDlg" aria-labelledby="srcH"><div class="dlgh"><h2 id="srcH">Where this data comes from</h2><button class="x" type="button" data-close aria-label="Close">×</button></div>
  <p id="srcSub" class="made"></p><div class="det" id="srcDet"></div>
  <h3>Load your own cluster</h3>
  <p class="note">Run this where kubectl reaches the cluster. It asks for each kind in turn and skips any the cluster doesn't have, so the same line works on any k3s cluster. Then drop the file here or paste it. Everything stays in this browser tab.</p>
  <div class="cmd"><code id="dumpCmd"></code><button class="btn sm" type="button" data-copy="dumpCmd">Copy</button></div>
  <p class="note">Pod specs can carry plain environment values, so treat the file as sensitive and delete it afterwards. Secrets are never read, and source URLs are never shown.</p>
  <div class="drop" id="drop"><label class="note" for="files">Drop the JSON files here, or choose them:</label> <input type="file" id="files" accept=".json,application/json" multiple></div>
  <label class="note" for="paste">Or paste one or more JSON documents:</label>
  <textarea id="paste" spellcheck="false"></textarea>
  <div class="acts"><button class="btn" type="button" id="loadBtn">Show this cluster</button><button class="btn" type="button" id="backBtn">Back to the sample</button></div>
  <p class="note" id="loadMsg" role="status"></p>
  <p class="note">A cluster you load has no lab layout: its nodes stand on the Floor as generic machines, and the Hardware altitude is off until the env has a layout file. The sample is a seven-node home lab: its addresses, placement, apps, telemetry and the problems Health shows are examples.</p>
</dialog>
`;
