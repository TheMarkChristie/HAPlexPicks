// The card's life across a Home Assistant restart, under Node with a stand-in DOM, clock and websocket connection.
// The connection does what home-assistant-js-websocket 9.7.1 does: it re-sends each old subscription on reconnect
// (with no catch, and a refused one is dropped) unless it was asked not to, then fires "ready". Every run of Home
// Assistant signs image addresses with a new secret, so an address signed before a restart is dead after it.
//
//   node tests/card_harness.js <scenario>        (tests/test_card.py runs them all)
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const CARD = path.join(__dirname, "..", "custom_components", "plex_picks", "www", "plex-picks-card.js");
const tick = () => new Promise((resolve) => setImmediate(resolve));
process.on("unhandledRejection", () => {});   // the library's own re-subscribe has no catch

function world() {
  let now = 1000000;
  let nextTimer = 1;
  const timers = new Map();
  const addTimer = (fn, ms, every) => { timers.set(nextTimer, { fn, at: now + ms, every }); return nextTimer++; };

  const server = { registered: true, loaded: true, run: 1, version: "v1", title: "Sample Film One", subs: new Set(), asked: [] };
  const listeners = {};
  const conn = {
    connected: true,
    socket: {},
    old: [],
    live: [],
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter((f) => f !== fn); },
    fire(type) { (listeners[type] || []).slice().forEach((fn) => fn(conn)); },
    listening() { return Object.values(listeners).reduce((n, list) => n + list.length, 0); },
    subscribeMessage(callback, message, options) {
      if (!conn.connected) return new Promise(() => {});
      if (!server.registered) return Promise.reject({ code: "unknown_command", message: "Unknown command." });
      const info = { callback };
      const send = () => conn.subscribeMessage(callback, message, options);
      info.again = options && options.resubscribe === false ? null : send;
      server.subs.add(info);
      conn.live.push(info);
      return Promise.resolve(async () => { server.subs.delete(info); conn.live = conn.live.filter((i) => i !== info); });
    },
    drop() {
      conn.connected = false;
      conn.socket = undefined;
      conn.old = conn.live;
      conn.live = [];
      server.subs.clear();
      conn.fire("disconnected");
    },
    reconnect() {
      conn.connected = true;
      conn.socket = {};
      const old = conn.old;
      conn.old = [];
      old.forEach((info) => { if (info.again) info.again().then(() => {}); });
      conn.fire("ready");
    },
  };

  const hass = {
    language: "en",
    states: {},
    connection: conn,
    callWS(message) {
      if (!conn.connected) return Promise.reject({ code: 3, message: "Connection lost" });
      server.asked.push(now);
      if (!server.registered) return Promise.reject({ code: "unknown_command", message: "Unknown command." });
      if (!server.loaded) return Promise.reject({ code: "not_ready", message: "Plex Picks has no data yet" });
      const item = { rating_key: "1", type: "movie", title: server.title, thumb: `/img/1?authSig=run${server.run}`, art: null };
      const row = { id: "continue", kind: "continue", title: "Continue watching", count: 1, items: [item] };
      return Promise.resolve({ version: server.version, players: [], server: {}, payload: { rows: [row], watchlist: [] } });
    },
  };

  class Content {
    constructor() { this.innerHTML = ""; }
    addEventListener() {}
    querySelectorAll() { return []; }
  }
  class Root {
    constructor() { this.content = null; this.activeElement = null; }
    set innerHTML(_) { this.content = new Content(); }
    querySelector(selector) { return selector === ".content" ? this.content : null; }
    querySelectorAll() { return []; }
  }
  class HTMLElement {
    constructor() { this.isConnected = false; this.shadowRoot = null; }
    attachShadow() { this.shadowRoot = new Root(); return this.shadowRoot; }
    setAttribute() {}
    removeAttribute() {}
    dispatchEvent() {}
  }

  let Card = null;
  vm.runInNewContext(fs.readFileSync(CARD, "utf8"), {
    HTMLElement,
    customElements: { get: (name) => (name === "home-assistant" ? HTMLElement : Card), define: (name, cls) => { Card = cls; } },
    window: {},
    console,
    Date: { now: () => now },
    setTimeout: (fn, ms) => addTimer(fn, ms || 0, 0),
    setInterval: (fn, ms) => addTimer(fn, ms, ms),
    clearTimeout: (id) => timers.delete(id),
    clearInterval: (id) => timers.delete(id),
  });

  async function settle() { for (let i = 0; i < 5; i++) await tick(); }

  async function advance(ms) {
    const end = now + ms;
    await settle();
    for (;;) {
      let due = null;
      for (const [id, t] of timers) if (t.at <= end && (!due || t.at < due[1].at)) due = [id, t];
      if (!due) break;
      const [id, t] = due;
      now = Math.max(now, t.at);
      if (t.every) t.at += t.every; else timers.delete(id);
      t.fn();
      await settle();
    }
    now = end;
  }

  const card = new Card();
  card.setConfig({ rows: ["continue"] });
  card.hass = hass;
  const mount = async () => { card.isConnected = true; card.connectedCallback(); await settle(); };
  const unmount = async () => { card.isConnected = false; card.disconnectedCallback(); await settle(); };
  const html = () => card.shadowRoot.content.innerHTML;
  const restart = (changes) => { conn.drop(); server.run += 1; Object.assign(server, changes || {}); };
  const change = async () => {             // the rows change on the server and every live subscription hears of it
    server.version = "v2";
    server.title = "Sample Film Two";
    server.subs.forEach((info) => info.callback({ version: "v2" }));
    await settle();
  };
  const showsRows = (run) => {
    assert.ok(html().includes(`authSig=run${run}`), `expected pictures signed by run ${run}, got: ${html().slice(0, 300)}`);
  };
  const live = async () => {
    assert.strictEqual(server.subs.size, 1, `live subscriptions: ${server.subs.size}`);
    await change();
    assert.ok(html().includes("Sample Film Two"), "a change on the server did not reach the card");
  };
  return { server, conn, card, mount, unmount, advance, settle, html, restart, change, showsRows, live };
}

const SCENARIOS = {
  // Home Assistant answers the websocket before Plex Picks has registered its commands
  async restart_integration_registers_late() {
    const w = world();
    await w.mount();
    w.showsRows(1);
    w.restart({ registered: false, loaded: false });
    await w.advance(5000);
    w.conn.reconnect();
    await w.advance(15000);
    assert.ok(!w.html().includes("not set up"), "rows already on screen were replaced by 'not set up' during start-up");
    w.server.registered = true;
    w.server.loaded = true;
    await w.advance(120000);
    w.showsRows(2);
    await w.live();
  },

  // everything is ready by the time the connection is back: the same rows, but every picture address is new
  async restart_integration_ready() {
    const w = world();
    await w.mount();
    w.restart();
    await w.advance(5000);
    w.conn.reconnect();
    await w.advance(0);
    w.showsRows(2);
    await w.live();
  },

  // the commands are there, the entry has not finished loading
  async restart_entry_loads_late() {
    const w = world();
    await w.mount();
    w.restart({ loaded: false });
    w.conn.reconnect();
    await w.advance(10000);
    w.server.loaded = true;
    await w.advance(60000);
    w.showsRows(2);
    await w.live();
  },

  // a card made while Plex Picks is still loading
  async card_made_during_start_up() {
    const w = world();
    Object.assign(w.server, { registered: false, loaded: false });
    await w.mount();
    assert.ok(w.html().includes("not set up"));
    await w.advance(20000);
    w.server.registered = true;
    w.server.loaded = true;
    await w.advance(61000);
    w.showsRows(1);
    await w.live();
  },

  // off screen across a restart, back within five minutes of the last read
  async off_screen_across_a_restart() {
    const w = world();
    await w.mount();
    await w.unmount();
    w.restart();
    w.conn.reconnect();
    await w.advance(60000);
    await w.mount();
    w.showsRows(2);
    await w.live();
  },

  // retries slow down, and never stop while the card is on screen
  async retries_back_off() {
    const w = world();
    Object.assign(w.server, { registered: false, loaded: false });
    await w.mount();
    await w.advance(10 * 60000);
    const gaps = w.server.asked.slice(1).map((t, i) => t - w.server.asked[i]);
    assert.ok(gaps.length >= 8 && gaps.length <= 20, `retries in ten minutes: ${gaps.length}`);
    assert.ok(gaps[0] <= 5000, `first retry after ${gaps[0]} ms`);
    gaps.forEach((gap, i) => assert.ok(gap <= 60000 && (!i || gap >= gaps[i - 1]), `gaps: ${gaps}`));
  },

  // a card taken off screen stops listening and stops asking
  async off_screen_card_is_quiet() {
    const w = world();
    Object.assign(w.server, { registered: false, loaded: false });
    await w.mount();
    await w.unmount();
    const asked = w.server.asked.length;
    await w.advance(10 * 60000);
    assert.strictEqual(w.server.asked.length, asked);
    assert.strictEqual(w.conn.listening(), 0, "connection listeners left behind");
    Object.assign(w.server, { registered: true, loaded: true });
    await w.mount();
    await w.mount();
    assert.strictEqual(w.conn.listening(), 2, "listeners are added once");
    await w.unmount();
    assert.strictEqual(w.conn.listening(), 0);
    assert.strictEqual(w.server.subs.size, 0);
  },
};

if (require.main === module) {
  const name = process.argv[2];
  if (name === "--list") {
    console.log(Object.keys(SCENARIOS).join("\n"));
  } else if (!SCENARIOS[name]) {
    console.error(`no such scenario: ${name}`);
    process.exit(2);
  } else {
    SCENARIOS[name]().then(() => { console.log(`ok ${name}`); process.exit(0); }, (err) => { console.error(err.message); process.exit(1); });
  }
}
