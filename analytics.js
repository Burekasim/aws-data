/* analytics.js — usage tracking for aws-data.avi.co.il
 *
 * Put this ONE line in the <head> of index.html, ec2/index.html and
 * rds/index.html, in place of the whole "Google Tag Manager" block:
 *
 *     <script src="/analytics.js" defer></script>
 *
 * Inside the iframe it does nothing, so each visit is counted once.
 *
 * Talks straight to GA4 (gtag.js) so the custom dimensions/metric registered
 * in the property actually populate — no GTM container in between.
 *
 * Events sent to GA4:
 *   view_search_results  Ask box question  search_term*, search_result, search_source
 *   tab_view             EC2 / RDS / ElastiCache tab shown
 *   filter_use           filter changed    filter_name, filter_value
 *   instance_view        instance opened   instance_type
 *   section_time         active seconds on a section   section, active_seconds
 * Every event also carries service and aws_region.
 *   (*) search_term also feeds GA4's built-in "Search term" report, because
 *       view_search_results is a GA4 recommended event name.
 */
(function () {
  "use strict";
  if (window.self !== window.top) return;   // iframe → do nothing (no double count)

  var GA_ID = "G-DFFLQD64LM";
  var IDLE_MS = 60000;   // stop the clock after a minute without activity
  var SETTLE_MS = 1500;  // wait for typing to stop before recording a filter

  // ---------- GA4 (gtag.js) ----------
  window.dataLayer = window.dataLayer || [];
  if (!window.gtag) window.gtag = function () { window.dataLayer.push(arguments); };
  if (!document.querySelector('script[src*="googletagmanager.com/gtag/js"]')) {
    var s = document.createElement("script");
    s.async = true;
    s.src = "https://www.googletagmanager.com/gtag/js?id=" + GA_ID;
    document.head.appendChild(s);
    window.gtag("js", new Date());
    window.gtag("config", GA_ID); // one automatic page_view, on the top page only
  }

  // GA4 cuts parameter values at 100 characters; email addresses are removed.
  function clean(v) {
    return String(v == null ? "" : v).replace(/\S+@\S+/g, "[email]")
      .replace(/\s+/g, " ").trim().toLowerCase().slice(0, 100);
  }
  function send(name, params) {
    var out = {};
    Object.keys(params).forEach(function (k) {
      var v = params[k];
      if (v !== "" && v != null) out[k] = typeof v === "number" ? v : clean(v);
    });
    window.gtag("event", name, out);
  }

  // ---------- current state ----------
  var frame = document.getElementById("frame"); // null when a page is opened directly
  var FILTERS = {
    region: "region", os: "os", engine: "engine", deploy: "deployment", storage: "storage",
    filter: "instance filter", arch: "arch", vcpu: "vcpu", ram: "ram", year: "year",
    coremark: "coremark", price: "price", net: "network", cur: "current gen only", ebs: "ebs columns"
  };
  function appWindow() { return frame ? frame.contentWindow : window; }
  function appHash() {
    try { return new URLSearchParams(appWindow().location.hash.slice(1)); }
    catch (e) { return new URLSearchParams(); }
  }
  // Taken from the page the iframe really shows, not the highlighted tab, which changes first.
  function service(h) {
    var path = "";
    try { path = appWindow().location.pathname; } catch (e) { /* still loading */ }
    if (/\/rds\//.test(path)) return h.get("svc") === "cache" ? "ElastiCache" : "RDS";
    return /\/ec2\//.test(path) ? "EC2" : "";
  }
  function read() {
    var h = appHash(), svc = service(h), inst = h.get("instance") || "";
    if (!svc || !h.get("region")) return null; // still loading
    var filters = {};
    Object.keys(FILTERS).forEach(function (k) { filters[k] = h.get(k) || ""; });
    if (svc === "EC2" && filters.region && !filters.os) filters.os = "linux"; // default is left out of the URL
    return {
      service: svc, region: filters.region, instance: inst, filters: filters,
      section: svc + (inst ? " - detail: " + (h.get("tab") || "options") : " - price table")
    };
  }

  // ---------- activity (the iframe gets a new window on every tab switch) ----------
  var lastActive = Date.now();
  var touched = false; // has the visitor used this view yet? Restored filters don't count.
  var hooked = null;
  function hookApp() {
    var d;
    try { d = appWindow().document; } catch (e) { return; }
    if (!d || d === hooked) return;
    hooked = d;
    touched = false;
    base = null;
    pending = {};
    ["pointerdown", "keydown"].forEach(function (t) {
      d.addEventListener(t, function () { lastActive = Date.now(); touched = true; }, true);
    });
    ["pointermove", "wheel", "touchmove"].forEach(function (t) {
      d.addEventListener(t, function () { lastActive = Date.now(); }, { capture: true, passive: true });
    });
  }
  ["pointerdown", "keydown", "pointermove", "wheel"].forEach(function (t) {
    document.addEventListener(t, function () { lastActive = Date.now(); }, { capture: true, passive: true });
  });

  // ---------- time, tabs, instances, filters ----------
  var base = null, pending = {};
  var cur = null, seconds = 0, lastTick = Date.now();
  function flushTime() {
    if (cur && seconds >= 1) {
      send("section_time", {
        section: cur.section, service: cur.service, aws_region: cur.region,
        instance_type: cur.instance, active_seconds: Math.round(seconds)
      });
      seconds = 0;
    }
  }
  function flushFilters(st, force) {
    var now = Date.now();
    Object.keys(pending).forEach(function (k) {
      if (!force && now - pending[k].at < SETTLE_MS) return;
      send("filter_use", {
        filter_name: FILTERS[k], filter_value: pending[k].value,
        service: st.service, aws_region: st.region
      });
      delete pending[k];
    });
  }
  function tick() {
    var now = Date.now();
    if (document.visibilityState === "visible" && now - lastActive < IDLE_MS) {
      seconds += Math.min(now - lastTick, 2000) / 1000;
    }
    lastTick = now;
    hookApp();
    var st = read();
    if (!st) return;
    if (!cur || st.service !== cur.service) {
      flushTime();
      send("tab_view", { service: st.service, aws_region: st.region });
    } else if (st.section !== cur.section || st.instance !== cur.instance) {
      flushTime();
    }
    if (st.instance && (!cur || st.instance !== cur.instance || st.service !== cur.service)) {
      send("instance_view", { instance_type: st.instance, service: st.service, aws_region: st.region });
    }
    if (base && touched) {
      Object.keys(FILTERS).forEach(function (k) {
        if (st.filters[k] === base[k]) return;
        if (st.filters[k]) pending[k] = { value: st.filters[k], at: now };
        else delete pending[k]; // cleared
      });
    }
    base = st.filters;
    cur = st;
    flushFilters(st, false);
  }
  function leave() {
    if (document.visibilityState === "hidden" && cur) {
      tick();
      flushFilters(cur, true);
      flushTime();
    }
  }

  // ---------- Ask box ----------
  function trackAsk(q, source) {
    q = (q || "").trim();
    var body = document.getElementById("answerBody");
    if (!q || !body) return;
    var lower = q.toLowerCase(), type = "", region = "", done = false;
    try { type = window.parseType(lower) || ""; region = window.parseRegion(lower) || ""; } catch (e) { /* optional */ }
    var obs = new MutationObserver(function () {
      // A successful answer renders a ".big" price; an ".err" with no ".big" is a miss.
      if (body.querySelector(".big")) finish("answered");
      else if (body.querySelector(".err")) finish("no answer");
    });
    var timer = setTimeout(function () { finish("timeout"); }, 8000);
    function finish(result) {
      if (done) return;
      done = true;
      obs.disconnect();
      clearTimeout(timer);
      send("view_search_results", {
        search_term: q, search_result: result, search_source: source,
        instance_type: type, aws_region: region, service: (read() || cur || {}).service
      });
    }
    obs.observe(body, { childList: true, subtree: true });
  }
  // Capture phase: start watching before the page's own handler writes the answer.
  document.addEventListener("submit", function (e) {
    if (e.target.id === "askform") trackAsk(document.getElementById("askq").value, "typed");
  }, true);
  document.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest(".ex a[data-q]");
    if (a) trackAsk(a.dataset.q, "example");
  }, true);

  document.addEventListener("visibilitychange", leave);
  tick();
  setInterval(tick, 1000);
})();
