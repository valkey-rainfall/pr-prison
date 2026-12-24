// Runs the room screen's own script in node against one state.json, with a
// small stub DOM, and prints what the page put on screen as JSON.
//
//   node page_harness.js <page.js> <state.json> <query string>
//
// Used by tests/test_web_page.py. The stub covers only the DOM calls the page
// makes; it has no layout, so sizes are fixed numbers.
"use strict";
var fs = require("fs");
var pageJs = fs.readFileSync(process.argv[2], "utf8");
var stateText = fs.readFileSync(process.argv[3], "utf8");
var query = process.argv[4] || "";

function ClassList() { this._s = new Set(); }
ClassList.prototype.add = function (c) { this._s.add(c); };
ClassList.prototype.remove = function (c) { this._s.delete(c); };
ClassList.prototype.contains = function (c) { return this._s.has(c); };
ClassList.prototype.toggle = function (c, force) {
  var on = force === undefined ? !this._s.has(c) : !!force;
  if (on) this._s.add(c); else this._s.delete(c);
  return on;
};

function El(tag) {
  this.tagName = tag;
  this.children = [];
  this.parentNode = null;
  this.attrs = {};
  this.style = {};
  this.classList = new ClassList();
  this._text = "";
  this.clientWidth = 1200;
  this.clientHeight = 300;
  this.scrollHeight = 0;
  this.offsetWidth = 100;
}
Object.defineProperty(El.prototype, "className", {
  get: function () { return Array.from(this.classList._s).join(" "); },
  set: function (v) { var cl = this.classList; cl._s.clear(); String(v).split(/\s+/).filter(Boolean).forEach(function (c) { cl.add(c); }); }
});
Object.defineProperty(El.prototype, "textContent", {
  get: function () { return this.children.length ? this.children.map(function (c) { return c.textContent; }).join("") : this._text; },
  set: function (v) { this.children.forEach(function (c) { c.parentNode = null; }); this.children = []; this._tn = null; this._text = v === null || v === undefined ? "" : String(v); }
});
// Text nodes: a "#text" El is one; an El with text and no children shows its
// text as one text node child (a new one each time textContent is set).
Object.defineProperty(El.prototype, "nodeType", { get: function () { return this.tagName === "#text" ? 3 : 1; } });
Object.defineProperty(El.prototype, "nodeValue", {
  get: function () { return this._text; }, set: function (v) { this._text = String(v); }
});
Object.defineProperty(El.prototype, "childNodes", {
  get: function () {
    if (this.children.length || this.tagName === "#text" || !this._text) return this.children;
    var owner = this;
    if (!this._tn) this._tn = {nodeType: 3, get nodeValue() { return owner._text; }, set nodeValue(v) { owner._text = String(v); }};
    return [this._tn];
  }
});
Object.defineProperty(El.prototype, "firstChild", { get: function () { return this.children[0] || null; } });
Object.defineProperty(El.prototype, "lastElementChild", { get: function () { return this.children[this.children.length - 1] || null; } });
Object.defineProperty(El.prototype, "previousElementSibling", {
  get: function () { if (!this.parentNode) return null; var s = this.parentNode.children, i = s.indexOf(this); return i > 0 ? s[i - 1] : null; }
});
El.prototype.appendChild = function (c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; };
El.prototype.removeChild = function (c) { var i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); c.parentNode = null; return c; };
El.prototype.insertBefore = function (c, ref) {
  if (c.parentNode) c.parentNode.removeChild(c);
  var i = this.children.indexOf(ref);
  c.parentNode = this;
  if (i < 0) this.children.push(c); else this.children.splice(i, 0, c);
  return c;
};
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); if (k === "id") this.id = String(v); };
El.prototype.getAttribute = function (k) { return k in this.attrs ? this.attrs[k] : null; };
El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
El.prototype.getBBox = function () { return {x: 0, y: 0, width: 10 * this._text.length, height: 20}; };
El.prototype.addEventListener = function (type, f) { this._ls = this._ls || {}; (this._ls[type] = this._ls[type] || []).push(f); };
var listeners = {};
function matches(el, sel) {   // "tag", ".cls", "#id", "tag.cls"
  var m = /^([a-z0-9]*)(?:#([\w-]+))?(?:\.([\w-]+))?$/i.exec(sel.trim());
  if (!m) return false;
  return (!m[1] || el.tagName === m[1]) && (!m[2] || el.id === m[2]) && (!m[3] || el.classList.contains(m[3]));
}
El.prototype.querySelectorAll = function (sel) {
  var out = [], parts = sel.split(",");
  (function walk(n) { n.children.forEach(function (c) { if (parts.some(function (p) { return matches(c, p); })) out.push(c); walk(c); }); })(this);
  return out;
};
El.prototype.querySelector = function (sel) { return this.querySelectorAll(sel)[0] || null; };

var byId = {}, root = new El("body");
function getById(id) {
  if (!byId[id]) { var e = new El("div"); e.setAttribute("id", id); root.appendChild(e); byId[id] = e; }
  return byId[id];
}
global.window = global;
global.addEventListener = function () {};
global.document = {
  hidden: false,
  documentElement: new El("html"),
  body: root,
  getElementById: getById,
  createElement: function (tag) { return new El(tag); },
  createElementNS: function (ns, tag) { var e = new El(tag); e.namespaceURI = ns; return e; },
  createTextNode: function (t) { var e = new El("#text"); e._text = String(t); return e; },
  querySelectorAll: function (sel) { return root.querySelectorAll(sel); },
  addEventListener: function (type, f) { (listeners[type] = listeners[type] || []).push(f); }
};
global.location = {search: query ? "?" + query : ""};
global.getComputedStyle = function () { return {fontSize: "22px", getPropertyValue: function () { return "#808080"; }}; };
// reduced motion: no animation frames; PAGE_MOTION=1 turns reduced motion off
global.matchMedia = function (q) { return {matches: !(process.env.PAGE_MOTION && /reduced-motion/.test(q))}; };
// PAGE_SESSION: sessionStorage at load (JSON object).
var store = JSON.parse(process.env.PAGE_SESSION || "{}");
global.sessionStorage = {getItem: function (k) { return k in store ? store[k] : null; }, setItem: function (k, v) { store[k] = String(v); }};
global.requestAnimationFrame = function () { return 0; };
global.setInterval = function () { return 0; };
global.setTimeout = function () { return 0; };
global.clearTimeout = function () {};
// PAGE_CLOCK=<ms>: timers run on a fake clock up to that time (else they never
// fire). A PAGE_KEYS entry may carry "at" (ms) to happen at that time.
var clock = 0, timers = [], tid = 0, useClock = !!process.env.PAGE_CLOCK;
if (useClock) {
  global.setTimeout = function (f, ms) { timers.push({id: ++tid, at: clock + (ms || 0), f: f}); return tid; };
  global.clearTimeout = function (id) { timers = timers.filter(function (x) { return x.id !== id; }); };
}
function advance(to) {
  for (;;) {
    timers.sort(function (a, b) { return a.at - b.at || a.id - b.id; });
    if (!timers.length || timers[0].at > to) break;
    var x = timers.shift(); clock = x.at; x.f();
  }
  clock = Math.max(clock, to);
}
// PAGE_STORE: localStorage at load (JSON object). PAGE_KEYS: keys pressed after
// the first render (JSON list of {key, tag}), tag being the focused element.
var local = JSON.parse(process.env.PAGE_STORE || "{}");
global.localStorage = {getItem: function (k) { return k in local ? local[k] : null; }, setItem: function (k, v) { local[k] = String(v); }};
// PAGE_AUDIO: "run" adds a stub AudioContext that starts running, "blocked"
// one that stays suspended (the browser refuses to start it). audioLog
// records what the page asked of it.
var audioLog = null;
if (process.env.PAGE_AUDIO) {
  audioLog = {created: 0, resumed: 0, osc: [], noise: 0, stopped: 0, masterGain: null, silent: 0};
  var param = function (log) {
    return {value: 0, setValueAtTime: function (v) { if (log) log.push(v); }, linearRampToValueAtTime: function (v) { if (log) log.push(v); },
      exponentialRampToValueAtTime: function (v) { if (log) log.push(v); }};
  };
  var node = function (extra) {
    var n = {connect: function () {}, disconnect: function () {}, start: function () {}, stop: function () { audioLog.stopped++; }};
    for (var k in extra) n[k] = extra[k];
    return n;
  };
  global.AudioContext = function () {
    audioLog.created++;
    this.state = process.env.PAGE_AUDIO === "run" ? "running" : "suspended";
    this.currentTime = 0; this.sampleRate = 8000; this.destination = {};
  };
  global.AudioContext.prototype.resume = function () { audioLog.resumed++; return Promise.resolve(); };
  global.AudioContext.prototype.createGain = function () {
    var g = node({gain: param(null)});
    if (audioLog.masterGain === null) { audioLog.masterGain = g.gain; }
    return g;
  };
  global.AudioContext.prototype.createOscillator = function () {
    var rec = {type: null, freqs: []};
    audioLog.osc.push(rec);
    var o = node({frequency: param(rec.freqs)});
    Object.defineProperty(o, "type", {set: function (v) { rec.type = v; }, get: function () { return rec.type; }});
    return o;
  };
  global.AudioContext.prototype.createBufferSource = function () { audioLog.noise++; return node({buffer: null}); };
  global.AudioContext.prototype.createBiquadFilter = function () { return node({type: "", frequency: param(null)}); };
  global.AudioContext.prototype.createBuffer = function (ch, len) { if (len === 1) audioLog.silent++; var d = new Float32Array(len); return {getChannelData: function () { return d; }}; };
}
var fetched = [];
global.fetch = function (url) {
  fetched.push(url);
  return Promise.resolve({ok: true, status: 200, json: function () { return Promise.resolve(JSON.parse(stateText)); }});
};

// Indirect eval in sloppy mode makes the page's top-level vars globals, so they
// can be read back below; strict eval code would keep them local.
(0, eval)(pageJs.replace(/^\s*"use strict";/, ""));
// What the overlay played (with its style), when an unlock scene started
// (sceneLog: [time, title, stamp]) and when the level stamp showed (lvlLog),
// by clock time.
var jbLog = [], lvlLog = [], sceneLog = [], soundLog = [], crowdLog = [];
(function () {
  var show = global.showJailbreak, stamp = global.showLevelStamp, scene = global.showLevelScene;
  global.showJailbreak = function (e) {
    var r = show(e);
    jbLog.push([clock, String(e.number), e.kind, global.jailbreakVariant(e), getById("jb").getAttribute("data-style"),
      getById("jb").querySelectorAll(".jb-siren").length]);
    return r;
  };
  global.showLevelStamp = function (level) {
    stamp(level);
    lvlLog.push([clock, getById("lvlstamp").textContent]);
  };
  var slide = global.sndDoorSlide, clank = global.sndClank;
  global.sndDoorSlide = function (t, d, p) { soundLog.push(["slide", p]); return slide(t, d, p); };
  global.sndClank = function (t) { soundLog.push(["clank"]); return clank(t); };
  global.showLevelScene = function (level, crowd) {
    scene(level, crowd);
    var h = getById("lvlscene");
    var figs = h.querySelectorAll(".crowd-fig");
    sceneLog.push([clock, (h.querySelector(".lvl-title") || {}).textContent || null,
      (h.querySelector(".lvl-bigstamp") || {}).textContent || null]);
    // crowd: {figs, tags, more, line, kinds of figure markup, last walk end (s)}
    crowdLog.push(figs.length ? {figs: figs.length,
      tags: figs.map(function (f) { return f.children[1].textContent; }),
      more: (h.querySelector(".crowd-more") || {}).textContent || null,
      line: (h.querySelector(".crowd-line") || {}).textContent || null,
      shapes: Array.from(new Set(figs.map(function (f) { return f.className + "|" + f.children.map(function (c) { return c.className; }).join(","); }))),
      lastEnd: Math.max.apply(null, figs.map(function (f) { return parseFloat(f.style.animationDelay); })) + global.CROWD_WALK_S,
      left: global.lvlScene && global.lvlScene.left} : null);
  };
})();

setImmediate(function () { setImmediate(function () {
  // A key with "after2": true is pressed after the PAGE_STATE2 poll instead.
  var allKeys = JSON.parse(process.env.PAGE_KEYS || "[]");
  allKeys.filter(function (k) { return !k.after2; }).forEach(press);
  function press(k) {
    if (useClock) advance(k.at || 0);
    if (k.js) { (0, eval)(k.js); return; }   // {js: "..."}: run page code at that time
    // {event: "touchend"} (or pointerdown, click) is a tap; anything else is a key press.
    // A tap on an element by id ({event: "click", id: "tourreplay"}) also runs that element's listeners.
    if (k.hidden !== undefined) document.hidden = k.hidden;   // with {event: "visibilitychange"}
    if (k.event) {
      var tg = k.id ? getById(k.id) : k.tag === "sndbtn" ? getById("sndbtn") : new El(k.tag || "body"), ev = {type: k.event, target: tg};
      (listeners[k.event] || []).forEach(function (f) { f(ev); });
      ((tg._ls || {})[k.event] || []).forEach(function (f) { f(ev); });
      return;
    }
    (listeners.keydown || []).forEach(function (f) { f({type: "keydown", key: k.key, target: new El(k.tag || "body"), ctrlKey: !!k.ctrl}); });
  }
  if (useClock) advance(Number(process.env.PAGE_CLOCK));
  function text(id) { return getById(id).textContent; }
  function hidden(id) { return getById(id).classList.contains("hidden"); }
  // Page text without the data (data-raw) parts, one entry per text node.
  function labelText(n, out) {
    (n.childNodes || []).forEach(function (k) {
      if (k.nodeType === 3) { if (String(k.nodeValue).trim()) out.push(String(k.nodeValue)); }
      else if (k.getAttribute("data-raw") === null) labelText(k, out);
    });
    return out;
  }
  var g = global;
  // PAGE_STATE2: a second state.json the next poll returns (after the keys).
  if (process.env.PAGE_STATE2) {
    stateText = fs.readFileSync(process.env.PAGE_STATE2, "utf8");
    // PAGE_CLOCK2: run the fake clock on to this time after that poll
    global.refresh().then(function () {
      allKeys.filter(function (k) { return k.after2; }).forEach(press);
      if (useClock && process.env.PAGE_CLOCK2) advance(Number(process.env.PAGE_CLOCK2));
      report();
    });
  } else report();
  function report() {
  process.stdout.write(JSON.stringify({
    prison: document.documentElement.classList.contains("prison"), store: local, session: store,
    stateHash: require("crypto").createHash("sha256").update(JSON.stringify(global.state)).digest("hex"), jbLog: jbLog, lvlLog: lvlLog, sceneLog: sceneLog, soundLog: soundLog, crowdLog: crowdLog, clock: clock,
    sceneShown: !hidden("lvlscene") && !!getById("lvlscene").children.length,
    sceneText: getById("lvlscene").textContent,
    previewShown: !hidden("preview"), tourHint: !hidden("tourhint"), tourReplay: !hidden("tourreplay"),
    light: document.documentElement.getAttribute("data-theme") === "light", allText: root.textContent, labelText: labelText(root, []),
    pageError: g.pageError, loadError: g.loadError, fetched: fetched,
    big: text("big"), bigNote: getById("big").classList.contains("bignote"), biglabel: text("biglabel"),
    biglabelHidden: hidden("biglabel"), bigsub: text("bigsub"),
    stale: hidden("stale") ? null : text("stale"), clock: text("clock"), win: text("win"),
    lvl: text("lvl"), lvlnext: text("lvlnext"), lfrom: text("lfrom"), lto: text("lto"), facts: text("facts"), legend: text("clegend"),
    feed: getById("feed").children.map(function (li) { return li.textContent; }),
    cistrip: getById("cistrip").children.map(function (d) { return d.textContent; }),
    repos: text("repos"), repoCells: getById("repos").children.map(function (d) { return (d.children || []).length; }),
    other: text("other"), otherh: text("otherh"), commentary: text("commentary"),
    rereview: getById("rereview").children.map(function (li) { return li.textContent; }),
    pool: getById("pool").children.map(function (li) { return li.textContent; }),
    bountyTags: getById("pool").children.map(function (li) {
      var tag = li.children.filter(function (c) { return c.classList.contains("bounty"); })[0];
      return tag ? tag.textContent : null;
    }),
    bountyNote: hidden("bountynote") ? null : text("bountynote"),
    rulesNote: hidden("rulesnote") ? null : text("rulesnote"),
    rulesWarn: getById("rulesnote").classList.contains("warn"),
    marksEmpty: getById("marks").classList.contains("empty"),
    courtsTitle: (getById("courts").children.filter(function (c) {
      return /^Whose turn/.test(c.textContent || ""); })[0] || {}).textContent || null,
    courtsSvg: getById("courts").children.length,
    courtsPaths: getById("courts").children.filter(function (n) { return n.tagName === "path"; }).map(function (n) { return n.getAttribute("d"); }),
    burnSvg: getById("burn").children.length,
    pblock: text("pblock"), ptally: text("ptally"),
    keys: getById("pkeys").children.filter(function (c) { return c.tagName === "svg"; }).map(function (c) {
      return c.children[0].getAttribute("stroke-dasharray") ? "next" : "key"; }),
    tallyMarks: getById("ptally").children.filter(function (c) { return c.tagName === "svg"; }).map(function (c) {
      return c.children.length; })[0] || 0,
    stamps: getById("feed").querySelectorAll(".stamp").map(function (c) { return c.className + ":" + c.textContent; }),
    viewHref: {room: getById("v-room").getAttribute("href"), world: getById("v-world").getAttribute("href")},
    chead: text("chead"),
    final: document.documentElement.classList.contains("final"), finalHidden: hidden("final"),
    preview: !hidden("preview"), ftitle: text("ftitle"), fwin: text("fwin"), fthanks: text("fthanks"),
    fprs: text("fprs"), fkinds: text("fkinds"), fpts: text("fpts") + " " + text("fptsl"), flvl: text("flvl"),
    fwait: text("fwait"), fwaitl: text("fwaitl"), levelh: text("levelh"),
    burnTitle: (getById("burn").children.filter(function (c) { return c.tagName === "text" && /^(Points|Review points)/.test(c.textContent || ""); })[0] || {}).textContent || null,
    burnMarks: getById("burn").children.filter(function (n) { return n.tagName === "g"; }).map(function (n) { return n.textContent; })
      .filter(function (t) { return /^(Level|Block) /.test(t); }),
    xLabels: getById("courts").children.filter(function (n) { return n.tagName === "text"; }).map(function (n) { return n.textContent; }),
    jbHidden: hidden("jb"),
    jbText: text("jb"),
    jbRunner: (getById("jb").querySelector(".jb-runner-num") || {}).textContent || null,
    jbBadge: (getById("jb").querySelector(".jb-badge") || {}).textContent || null,
    jbWardenImg: (function () {
      var img = getById("jb").querySelector("img");
      return img ? {src: img.getAttribute("src"), referrerpolicy: img.getAttribute("referrerpolicy"), alt: img.getAttribute("alt")} : null;
    })(),
    jbSirens: getById("jb").querySelectorAll(".jb-siren").length,
    jbVariant: getById("jb").getAttribute("data-variant"),
    jbClasses: getById("jb").querySelectorAll("div").map(function (d) { return d.className; }).join(" "),
    slPaused: document.documentElement.classList.contains("sl-paused"),
    // the stub DOM does not read the HTML, so an element never shown is empty
    lvlStamp: hidden("lvlstamp") || !text("lvlstamp") ? null : text("lvlstamp"),
    lvlUp: hidden("lvlup") || !text("lvlup") ? null : text("lvlup"),
    jbTitle: (getById("jb").querySelector(".jb-title") || {}).textContent || null,
    jbStamp: (getById("jb").querySelector(".jb-freed") || {}).textContent || null,
    jbDemoHidden: hidden("jbdemo"),
    sndState: getById("sndbtn").getAttribute("data-state"),
    audio: audioLog ? {created: audioLog.created, resumed: audioLog.resumed, silent: audioLog.silent, noise: audioLog.noise, stopped: audioLog.stopped,
      volume: audioLog.masterGain ? audioLog.masterGain.value : null,
      osc: audioLog.osc.map(function (o) { return {type: o.type, freqs: o.freqs}; })} : null
  }));
}
}); });
