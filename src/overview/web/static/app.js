/* Overview pages: the opening, figures that roll, readouts under the pointer, and logging on
   Today. One plain script with no build step; without it every page still reads correctly. */
(() => {
  "use strict";

  const html = document.documentElement;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const EASE = "cubic-bezier(.16, 1, .3, 1)";
  const OPENED = "overview.opening";
  const OPENING_MS = { full: 11000, quick: 3600 };
  const REFRESH_MS = 5 * 60 * 1000;
  const STALE_MS = 60 * 1000;
  const DAY = 1440;
  const CLOSE_AT = 840;
  const PAGES = ["/", "/time", "/ai", "/projects"];
  const TASKS = ["tasks", "tasks-n"];

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const clamp = (v, low, high) => Math.min(high, Math.max(low, v));
  const restart = (el, name) => {
    el.classList.remove(name);
    void el.offsetWidth;
    el.classList.add(name);
  };

  /* What the server sent for each live region, taken before this script changes anything:
     a refresh replaces a region only when the server's copy of it changed. */
  const served = new Map($$("[data-region]").map((r) => [r.dataset.region, r.innerHTML]));

  /* ---------- Today on one screen: panels that scroll say so, the news keeps its pace ---------- */

  // A panel with more below its edge fades out at the bottom until it is scrolled there.
  const more = (body) => body.classList.toggle("is-more", body.scrollHeight - body.scrollTop - body.clientHeight > 4);
  function markMore() {
    $$(".d-body").forEach(more);
  }
  // The ticker moves at a reading pace, however many headlines it carries.
  function pace() {
    for (const run of $$(".d-tick > .d-run:first-child")) {
      run.parentElement.style.setProperty("--tick-s", `${Math.max(30, run.offsetWidth / 42).toFixed(1)}s`);
    }
  }
  let fitting = 0;
  addEventListener("resize", () => { fitting ||= requestAnimationFrame(() => { fitting = 0; markMore(); }); });
  document.addEventListener("scroll", (e) => {
    if (e.target instanceof Element && e.target.classList.contains("d-body")) more(e.target);
  }, { capture: true, passive: true });
  document.fonts.ready.then(() => { pace(); markMore(); });

  /* ---------- the opening ---------- */

  // Every digit becomes a wheel that turns from 0 to its value; the right-hand wheels turn
  // the most, as on an odometer. CSS turns them while <html> has .entering.
  function roll() {
    for (const node of $$("[data-odo]")) {
      let seen = 0;
      node.replaceChildren(...[...node.textContent].map((c) => {
        if (c < "0" || c > "9") return c;
        const wheel = document.createElement("span");
        wheel.className = "odo-d";
        wheel.textContent = c;
        wheel.style.cssText = `--k:${c}; --turns:${Math.min(2, seen)}; --j:${seen++}`;
        return wheel;
      }));
    }
  }

  let swallowUntil = 0;
  function endOpening() {
    if (html.classList.contains("entering") && html.dataset.opening === "full") {
      try { localStorage.setItem(OPENED, html.dataset.day); } catch { /* a private window forgets it */ }
    }
    html.classList.remove("entering");
    for (const node of $$("[data-odo]")) if ($(".odo-d", node)) node.textContent = node.textContent;
    clearHours();
    markMore();
  }

  // Any key, click or wheel ends the long opening: the page fades in at its final state.
  function skip() {
    if (!html.classList.contains("entering")) return;
    swallowUntil = performance.now() + 500;
    if (!document.startViewTransition || reduce.matches) return endOpening();
    html.classList.add("is-skipping");
    document.startViewTransition(endOpening).finished.finally(() => html.classList.remove("is-skipping"));
  }

  if (html.classList.contains("entering")) {
    roll();
    setTimeout(endOpening, OPENING_MS[html.dataset.opening] ?? OPENING_MS.quick);
    if (html.dataset.opening === "full") {
      const kinds = ["keydown", "pointerdown", "wheel", "touchstart"];
      const once = (e) => {
        if (e.type === "keydown") e.preventDefault();
        kinds.forEach((k) => removeEventListener(k, once, true));
        skip();
      };
      kinds.forEach((k) => addEventListener(k, once, { capture: true, passive: k !== "keydown" }));
      // A click during the opening only ends it; it never reaches the page still hidden.
      addEventListener("click", (e) => {
        if (html.classList.contains("entering") || performance.now() < swallowUntil) {
          e.preventDefault();
          e.stopPropagation();
        }
      }, true);
    }
  }

  /* ---------- figures that change roll to the new value ---------- */

  const amount = (text) => Number(text.replace(/[^0-9.-]/g, "")) || 0;
  function slot(from, to, down, whole, delay) {
    const cell = document.createElement("span");
    cell.className = `odo-s${down ? " down" : ""}${whole ? " whole" : ""}`;
    cell.dataset.from = from;
    cell.dataset.to = to;
    cell.textContent = to;
    if (delay) cell.style.setProperty("--d", `${delay}ms`);
    return cell;
  }

  // `node` already holds the new text; its changed characters turn from `old`, the
  // right-hand ones first. Up rolls up, down rolls down. A new length turns as a whole.
  let slides = 0;
  function slide(node, old) {
    const text = node.textContent;
    if (reduce.matches || old === text) return;
    const down = amount(text) < amount(old);
    const now = [...text], before = [...old];
    if (now.length === before.length) {
      node.replaceChildren(...now.map((c, i) =>
        c === before[i] ? c : slot(before[i], c, down, false, (now.length - 1 - i) * 45)));
    } else {
      node.replaceChildren(slot(old, text, down, true, 0));
    }
    const token = String(++slides);
    node.dataset.slide = token;
    setTimeout(() => {
      if (node.dataset.slide !== token) return;
      node.textContent = node.textContent;
      delete node.dataset.slide;
    }, 1500);
  }

  /* ---------- fresh figures every five minutes ---------- */

  let lastRefresh = Date.now();
  let queue = Promise.resolve();
  const refresh = (only) => (queue = queue.then(() => load(only)).catch((err) => console.error(err)));

  // A new lived day reloads the page, and the reload plays the morning's opening. A window
  // left open overnight waits for the person (an input, focus, or the window shown again),
  // so the opening does not play at 04:00 to an empty room.
  let dayOver = false;
  function newDay() {
    if (dayOver) return;
    dayOver = true;
    const back = () => location.reload();
    for (const type of ["pointermove", "pointerdown", "keydown", "wheel", "touchstart", "focus"]) {
      addEventListener(type, back, { once: true, passive: true });
    }
    document.addEventListener("visibilitychange", () => { if (!document.hidden) back(); });
  }

  // After a deploy the page names new asset versions. An open window takes the new code the
  // next time it is focused or shown, never in the middle of typing a task.
  const assets = (root) => $('script[src*="app.js"]', root)?.getAttribute("src");
  let newCode = false;
  function reloadOnReturn() {
    if (newCode) return;
    newCode = true;
    addEventListener("focus", () => location.reload(), { once: true });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) location.reload(); });
  }

  async function load(only) {
    lastRefresh = Date.now();
    let doc;
    try {
      const res = await fetch(location.pathname, { cache: "no-store" });
      if (!res.ok) return;
      doc = new DOMParser().parseFromString(await res.text(), "text/html");
    } catch {
      return; // the service is restarting; the next refresh tries again
    }
    if (doc.documentElement.dataset.day !== html.dataset.day) return newDay();
    if (assets(doc) !== assets(document)) reloadOnReturn();
    for (const region of $$("[data-region]")) {
      const key = region.dataset.region;
      if (!region.isConnected || (only && !only.includes(key))) continue;
      const fresh = $(`[data-region="${key}"]`, doc);
      if (!fresh || fresh.innerHTML === served.get(key)) continue;
      served.set(key, fresh.innerHTML);
      if (key === "tasks") reconcileTasks(region, fresh);
      else patch(region, fresh);
    }
    anchorClock();
    clearHours();
    sortRows();
    markNews();
    pace();
    markMore();
  }

  const wheel = (drum, name) => Number(drum.style.getPropertyValue(name));
  function patch(region, fresh) {
    const before = new Map($$("[data-live]", region).map((n) => [n.dataset.live, n.textContent]));
    const wheels = new Map($$(".drum", region).map((d) => [wheel(d, "--k"), wheel(d, "--p")]));
    for (const { name, value } of fresh.attributes) {
      if (region.getAttribute(name) !== value) region.setAttribute(name, value);
    }
    region.replaceChildren(...[...fresh.childNodes].map((n) => document.importNode(n, true)));
    for (const node of $$("[data-live]", region)) {
      const old = before.get(node.dataset.live);
      if (old !== undefined) slide(node, old);
    }
    turn(region, wheels);
  }

  // The odometer's wheels turn on to the new count and only forward: a digit that drops has
  // turned past 9, so on its strip of 0-9 three times over it starts a band lower, or, in the
  // first band, ends a band higher on the same digit it then rests on.
  function turn(region, wheels) {
    if (reduce.matches) return;
    for (const drum of $$(".drum", region)) {
      const k = wheel(drum, "--k"), to = wheel(drum, "--p"), from = wheels.get(k);
      if (from === undefined || from === to) continue;
      const [start, end] = from < to ? [from, to] : from >= 10 ? [from - 10, to] : [from, to + 10];
      drum.firstElementChild.animate(
        [{ transform: `translateY(${-start * 1.14}em)` }, { transform: `translateY(${-end * 1.14}em)` }],
        { duration: 1400 + 300 * Math.max(0, 3 - k), easing: EASE },
      );
    }
  }

  // Tasks keep their rows: a new one slides in, the others glide to their new places.
  function reconcileTasks(region, fresh) {
    const list = $("[data-tasks]", region), next = $("[data-tasks]", fresh);
    if (!list || !next) return patch(region, fresh);
    const rows = new Map([...list.children].map((li) => [li.dataset.id, li]));
    flip(list, () => {
      list.replaceChildren(...[...next.children].map((li) => {
        const row = rows.get(li.dataset.id);
        if (!row) {
          const added = document.importNode(li, true);
          added.classList.add("is-new");
          return added;
        }
        const due = $(".s-due", row), want = $(".s-due", li);
        if (due && want && due.textContent !== want.textContent) {
          const old = due.textContent;
          due.className = want.className;
          due.textContent = want.textContent;
          slide(due, old);
        }
        return row;
      }));
    });
    $(".s-more", region)?.remove();
    const more = $(".s-more", fresh);
    if (more) region.append(document.importNode(more, true));
  }

  function flip(list, change) {
    const tops = new Map([...list.children].map((row) => [row, row.getBoundingClientRect().top]));
    change();
    if (reduce.matches) return;
    for (const row of list.children) {
      const top = tops.get(row);
      if (top === undefined) continue;
      const dy = top - row.getBoundingClientRect().top;
      if (dy) row.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 560, easing: EASE });
    }
  }

  /* ---------- the account in the order asked for ---------- */

  // The server sends the rows by API price, most first. A column's name sorts by it, a second
  // click turns the order round, and the choice is kept for the next refresh and the next day.
  const SORTED = "overview.sort";
  const SORT_KEYS = ["name", "active", "tokens", "cost", "week"];
  let choice = null;
  try {
    const [key, dir] = (localStorage.getItem(SORTED) || "").split(":");
    if (SORT_KEYS.includes(key) && ["asc", "desc"].includes(dir)) choice = { key, dir };
  } catch { /* a private window starts from the server's order */ }
  function sortRows(glide = false) {
    const body = $("tbody[data-sorted]");
    if (!body || !choice) return;
    const field = `s${choice.key[0].toUpperCase()}${choice.key.slice(1)}`;
    const sign = choice.dir === "asc" ? 1 : -1;
    const rows = [...body.children].sort((a, b) => {
      const x = a.dataset[field], y = b.dataset[field];
      // A row with nothing in the column goes last in either direction.
      if (x === undefined || y === undefined) return (x === undefined) - (y === undefined) || a.dataset.n - b.dataset.n;
      const order = choice.key === "name" ? x.localeCompare(y) : x - y;
      return sign * order || a.dataset.n - b.dataset.n;
    });
    for (const th of $$("th", body.closest("table"))) {
      const mine = $(".s-sort", th)?.dataset.sort === choice.key;
      if (mine) th.setAttribute("aria-sort", `${choice.dir}ending`);
      else th.removeAttribute("aria-sort");
    }
    if (rows.every((row, i) => row === body.children[i])) return;
    const place = () => body.replaceChildren(...rows);
    if (glide) flip(body, place);
    else place();
    markMore();
  }
  document.addEventListener("click", (e) => {
    const button = e.target.closest?.(".s-sort");
    if (!button) return;
    const now = button.parentElement.getAttribute("aria-sort");
    const first = button.dataset.sort === "name" ? "asc" : "desc";
    const dir = now === "descending" ? "asc" : now === "ascending" ? "desc" : first;
    choice = { key: button.dataset.sort, dir };
    try { localStorage.setItem(SORTED, `${choice.key}:${dir}`); } catch { /* kept for this visit only */ }
    sortRows(true);
  });
  sortRows();

  /* ---------- news read since the last look ---------- */

  // The News page marks what Overview first read after the last time this browser showed
  // the page. The moment of the last look is read once per page, so a refresh keeps the marks.
  const NEWS = "overview.news";
  let lastLook = null;
  try { lastLook = localStorage.getItem(NEWS); } catch { /* a private window marks nothing */ }

  function markNews() {
    const list = $("[data-news]");
    if (!list) return;
    let newest = lastLook || "";
    for (const group of $$(".nw-group", list)) {
      let fresh = 0;
      for (const item of $$("li[data-seen]", group)) {
        const seen = item.dataset.seen;
        if (seen > newest) newest = seen;
        if (lastLook && seen > lastLook) {
          item.classList.add("is-new");
          fresh += 1;
        }
      }
      const count = $("[data-news-count]", group);
      if (count) {
        count.textContent = fresh ? `${fresh} new` : "";
        count.hidden = !fresh;
      }
    }
    try { localStorage.setItem(NEWS, newest); } catch { /* marked for this visit only */ }
  }

  markNews();

  setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
  document.addEventListener("visibilitychange", () => {
    html.classList.toggle("paused", document.hidden);
    if (!document.hidden && Date.now() - lastRefresh > STALE_MS) refresh();
  });
  addEventListener("focus", () => { if (Date.now() - lastRefresh > STALE_MS) refresh(); });

  /* ---------- the clock: the now marker moves every minute ---------- */

  let dayStart = null;
  let minutesNow = 0;
  function anchorClock() {
    const line = $("[data-line][data-now]");
    dayStart = line ? Date.now() - Number(line.dataset.now) * 60000 : null;
    minutesNow = line ? Number(line.dataset.now) : 0;
  }
  function tick() {
    if (dayStart !== null) {
      const minutes = (Date.now() - dayStart) / 60000;
      if (minutes >= DAY) return newDay();
      for (const line of $$("[data-line][data-now]")) {
        line.dataset.now = minutes.toFixed(1);
        line.style.setProperty("--now", minutes.toFixed(1));
      }
      if (minutesNow < CLOSE_AT && minutes >= CLOSE_AT) refresh();
      minutesNow = minutes;
    }
    setTimeout(tick, 60000 - (Date.now() % 60000) + 50);
  }
  anchorClock();
  setTimeout(tick, 60000 - (Date.now() % 60000) + 50);

  // An hour mark under the "now" tag hides instead of peeking out beside it.
  function clearHours() {
    for (const l of $$(".s-line")) {
      const hours = $$(".line-hours span", l), tag = $(".line-now span", l);
      for (const h of hours) h.style.visibility = "";
      if (!tag) continue;
      const r = tag.getBoundingClientRect();
      for (const h of hours) {
        const q = h.getBoundingClientRect();
        if (q.width && q.right > r.left - 6 && q.left < r.right + 6) h.style.visibility = "hidden";
      }
    }
  }
  document.fonts.ready.then(clearHours);
  addEventListener("resize", clearHours);
  document.addEventListener("transitionend", (e) => {
    if (e.target instanceof Element && e.target.classList.contains("line-now")) clearHours();
  });

  /* ---------- pointing at one thing lights its matches everywhere ---------- */

  let lit = [];
  function unlight() {
    for (const el of lit) el.classList.remove("is-lit");
    for (const line of $$("[data-line].is-focus")) line.classList.remove("is-focus");
    lit = [];
  }
  function light(selector) {
    unlight();
    lit = $$(selector);
    for (const el of lit) el.classList.add("is-lit");
    if (lit.some((el) => el.classList.contains("line-seg"))) {
      for (const line of $$("[data-line]")) line.classList.add("is-focus");
    }
  }
  const byKey = (key) => {
    const q = `[data-key="${CSS.escape(key)}"]`;
    return `.line-seg${q}, tr${q}, li${q}`;
  };
  const byArea = (area) => {
    const q = `[data-area="${CSS.escape(area)}"]`;
    return `.line-seg${q}, tr${q}, .line-legend span${q}`;
  };

  // The trip computer: a figure with a second reading rolls to it while pointed at.
  function showAlt(el, on) {
    const value = $("[data-v]", el);
    if (!value || !el.isConnected) return;
    el.dataset.base ??= value.textContent;
    const old = value.textContent;
    value.textContent = on ? el.dataset.alt : el.dataset.base;
    slide(value, old);
    el.classList.toggle("is-alt", on);
  }

  function readout(el, text) {
    if (!el || el.textContent === text) return;
    el.textContent = text;
    if (!reduce.matches) restart(el, "is-swap");
  }

  const STATES = { kept: "kept", broken: "broken", missed: "not answered", open: "not answered yet", future: "still to come" };
  function tickText(tick) {
    const habit = tick.closest("[data-first]");
    const index = [...tick.parentElement.children].indexOf(tick);
    const day = new Date(`${habit.dataset.first}T12:00:00`);
    day.setDate(day.getDate() + index);
    const label = day.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
    const state = Object.keys(STATES).find((s) => tick.classList.contains(s)) ?? "future";
    return `Day ${index + 1}, ${label}${tick.classList.contains("today") ? ", today" : ""}: ${STATES[state]}`;
  }

  // The commit grid names the pointed square's day, and the swatch takes its level.
  function readCommits(square) {
    const said = $("[data-cg-read]");
    if (!said) return;
    const swatch = said.previousElementSibling;
    said.dataset.rest ??= said.textContent;
    swatch.dataset.rest ??= swatch.dataset.l;
    readout(said, square ? square.dataset.cg : said.dataset.rest);
    swatch.dataset.l = square ? square.dataset.l : swatch.dataset.rest;
  }

  let source = null, alt = null;
  document.addEventListener("pointerover", (e) => {
    const t = e.target;
    if (!(t instanceof Element)) return;

    const nextAlt = t.closest(".alt");
    if (nextAlt !== alt) {
      if (alt) showAlt(alt, false);
      alt = nextAlt;
      if (alt) showAlt(alt, true);
    }

    const bars = $("[data-bar-read]");
    if (bars) {
      bars.dataset.rest ??= bars.textContent;
      const bar = t.closest(".bar");
      readout(bars, bar ? `${bar.dataset.date}: ${bar.dataset.cost} at API prices, ${bar.dataset.tokens} fresh tokens.` : bars.dataset.rest);
    }

    readCommits(t.closest(".cg [data-cg]"));

    // A provider's bar names its share of today and how much of it came from cache.
    const pv = t.closest(".pv[data-read]");
    for (const out of $$(".pv-read")) {
      out.dataset.rest ??= out.textContent;
      readout(out, pv ? pv.dataset.read : out.dataset.rest);
    }

    const tick = t.closest(".ruler i");
    for (const out of $$("[data-ruler-read]")) {
      out.dataset.rest ??= out.textContent;
      const mine = tick && out.closest("[data-habit]") === tick.closest("[data-habit]");
      readout(out, mine ? tickText(tick) : out.dataset.rest);
    }

    // The day lines light their own matches while they are read.
    if (lineAt(t)) return;
    const next = t.closest("tr[data-key], li[data-key], .line-legend span[data-area]");
    if (next === source) return;
    source = next;
    if (!next) unlight();
    else light(next.dataset.key ? byKey(next.dataset.key) : byArea(next.dataset.area));
  });

  /* ---------- reading the day lines ---------- */

  let line = null, hot = null, rest = null;
  const clock = (m) => {
    const t = (240 + Math.floor(m)) % DAY;
    return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`;
  };
  function lineAt(t) {
    if (!(t instanceof Element)) return null;
    const day = t.closest(".week-day");
    if (day) return $("[data-line]", day);
    if (t.closest(".line-key")) return null;
    return t.closest("[data-line]");
  }
  const readOf = (l) => $(".line-read", l) ?? $(".line-read", l.closest(".s-sec") ?? document);
  function say(out, time, label) {
    if (!out) return;
    $(".read-t", out).textContent = time;
    readout($(".read-l", out), label);
  }
  function enterLine(next) {
    line = next;
    const out = readOf(line);
    rest = out ? [$(".read-t", out).textContent, $(".read-l", out).textContent] : null;
  }
  function leaveLine() {
    if (!line) return;
    line.classList.remove("is-scrubbing");
    hot?.classList.remove("is-hot");
    hot = null;
    unlight();
    const out = readOf(line);
    if (out && rest) say(out, ...rest);
    line = null;
    source = null;
  }
  // A hairline follows the pointer along the day; the readout names that minute and the
  // stretch under it, and every other stretch of the same project lights up.
  function scrub(e) {
    const next = lineAt(e.target);
    const track = next && $(".line-track", next);
    const box = track?.getBoundingClientRect();
    const inside = box && e.clientX >= box.left - 12 && e.clientX <= box.right + 12;
    if (next !== line || !inside) leaveLine();
    if (!inside) return;
    if (!line) enterLine(next);
    const x = clamp(e.clientX - box.left, 0, box.width);
    const minute = (x / box.width) * DAY, reach = (6 / box.width) * DAY;
    let near = null, best = Infinity;
    for (const seg of $$(".line-seg", track)) {
      const s = Number(seg.style.getPropertyValue("--s")), end = Number(seg.style.getPropertyValue("--e"));
      const gap = minute < s ? s - minute : minute > end ? minute - end : 0;
      if (gap <= reach && gap < best) { near = seg; best = gap; }
    }
    line.classList.add("is-scrubbing");
    $(".line-scrub", line)?.style.setProperty("--x", `${x}px`);
    if (near !== hot) {
      hot?.classList.remove("is-hot");
      near?.classList.add("is-hot");
      hot = near;
      if (near) light(`${byKey(near.dataset.key)}, .line-legend span[data-area="${CSS.escape(near.dataset.area)}"]`);
      else unlight();
    }
    const out = readOf(line), name = line.dataset.name ? `${line.dataset.name}, ` : "";
    const now = line.dataset.now === undefined ? DAY : Number(line.dataset.now);
    if (near) say(out, name + near.dataset.span, `${near.dataset.label}, ${near.dataset.length}`);
    else say(out, name + clock(minute), minute > now ? "still ahead" : "nothing recorded");
  }

  /* ---------- light under the pointer, buttons that lean toward it ---------- */

  const glow = $(".backlight");
  let px = -999, py = -999, overPanel = false, frame = 0;
  function paint() {
    frame = 0;
    if (glow) {
      glow.style.setProperty("--mx", `${px}px`);
      glow.style.setProperty("--my", `${py}px`);
      glow.classList.toggle("is-on", overPanel);
    }
    for (const el of $$(".magnetic")) {
      const box = el.getBoundingClientRect();
      const dx = Number(el.dataset.px || 0), dy = Number(el.dataset.py || 0);
      const cx = box.left - dx + box.width / 2, cy = box.top - dy + box.height / 2;
      const near = !el.disabled && Math.abs(px - cx) < box.width / 2 + 28 && Math.abs(py - cy) < box.height / 2 + 28;
      const x = near ? clamp((px - cx) * 0.3, -8, 8) : 0, y = near ? clamp((py - cy) * 0.3, -6, 6) : 0;
      el.dataset.px = x.toFixed(1);
      el.dataset.py = y.toFixed(1);
      el.style.setProperty("--pull-x", `${x.toFixed(1)}px`);
      el.style.setProperty("--pull-y", `${y.toFixed(1)}px`);
    }
  }
  document.addEventListener("pointermove", (e) => {
    scrub(e);
    if (e.pointerType !== "mouse" || reduce.matches) return;
    px = e.clientX;
    py = e.clientY;
    overPanel = e.target instanceof Element && !!e.target.closest(".s-sec, .s-head, .line");
    frame ||= requestAnimationFrame(paint);
  }, { passive: true });
  document.addEventListener("pointerup", (e) => { if (e.pointerType !== "mouse") leaveLine(); });
  document.addEventListener("pointercancel", leaveLine);
  html.addEventListener("pointerleave", () => {
    leaveLine();
    unlight();
    readCommits(null);
    for (const out of $$(".pv-read")) if (out.dataset.rest) readout(out, out.dataset.rest);
    source = null;
    overPanel = false;
    px = py = -999;
    frame ||= requestAnimationFrame(paint);
  });

  /* ---------- telling the user what happened ---------- */

  let toastTimer = 0;
  function toast(text, bad = false) {
    const el = $("[data-toast]");
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("is-bad", bad);
    el.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("is-on"), 4200);
  }

  async function send(method, url, body) {
    let res;
    try {
      res = await fetch(url, {
        method,
        headers: body ? { "Content-Type": "application/json" } : {},
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch {
      throw new Error("Overview is not answering.");
    }
    if (res.ok) return res;
    let detail = "That did not work.";
    try {
      const data = await res.json();
      if (typeof data.detail === "string") detail = data.detail;
    } catch { /* not JSON */ }
    throw new Error(detail);
  }

  function leave(row) {
    return new Promise((done) => {
      const list = row.parentElement;
      const finish = () => {
        flip(list, () => row.remove());
        done();
      };
      if (reduce.matches || !list) return finish();
      row.addEventListener("animationend", function end(e) {
        if (e.target !== row) return;
        row.removeEventListener("animationend", end);
        finish();
      });
      row.classList.add("is-leaving");
    });
  }

  /* ---------- Today: tasks ---------- */

  const todo = $("[data-todo]");
  if (todo) {
    const form = $("form[data-add]", todo), input = $("input", form), hint = $("[data-hint]", todo);
    const placeholder = input.placeholder;
    let busy = false;

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      let text = input.value.trim();
      if (!text || busy) return;
      if (todo.classList.contains("is-evening") && !/(^|\s)@\S/.test(text)) text += " @tomorrow";
      busy = true;
      try {
        await send("POST", "/api/tasks", { text });
        input.value = "";
        hint.textContent = "";
        await refresh(TASKS);
      } catch (err) {
        hint.textContent = err.message;
        restart(form, "is-error");
      } finally {
        busy = false;
      }
    });

    // A ticked task waits a moment, so a mis-tick can be taken back, then leaves the list.
    todo.addEventListener("change", (e) => {
      const box = e.target.closest?.("input[data-done]");
      if (!box?.checked) return;
      const row = box.closest("li");
      setTimeout(async () => {
        if (!box.checked || !row.isConnected) return;
        try {
          await send("POST", `/api/tasks/${row.dataset.id}/done`);
          await leave(row);
          refresh(TASKS);
        } catch (err) {
          box.checked = false;
          restart(row, "is-shaking");
          toast(err.message, true);
        }
      }, 900);
    });

    todo.addEventListener("click", async (e) => {
      const act = e.target.closest?.("[data-act]");
      if (act) {
        const row = act.closest("li");
        try {
          if (act.dataset.act === "drop") {
            await send("DELETE", `/api/tasks/${row.dataset.id}`);
            await leave(row);
          } else {
            await send("PATCH", `/api/tasks/${row.dataset.id}`, { due: todo.dataset.tomorrow });
          }
          refresh(TASKS);
        } catch (err) {
          restart(row, "is-shaking");
          toast(err.message, true);
        }
        return;
      }
      // Closing the day: every task offers Tomorrow and Drop, new ones go to tomorrow.
      const close = e.target.closest?.("[data-close]");
      if (close) {
        const on = !todo.classList.contains("is-evening");
        todo.classList.toggle("is-evening", on);
        close.setAttribute("aria-pressed", String(on));
        close.textContent = on ? "Done closing" : "Close the day";
        input.placeholder = on ? "Plan tomorrow: Hand in notes #project" : placeholder;
        if (on) input.focus();
      }
    });
  }

  /* ---------- Today: habits ---------- */

  function setSeg(seg, value) {
    if (value) seg.dataset.v = value;
    else delete seg.dataset.v;
    for (const b of $$("button", seg)) b.setAttribute("aria-pressed", String(b.dataset.v === value));
    if (value === "broke" && !reduce.matches) restart(seg, "is-shaking");
  }
  function markTick(seg, value) {
    const habit = seg.closest("[data-first]");
    const ruler = habit && $(".ruler", habit);
    if (!ruler) return;
    const index = Math.round((Date.parse(seg.dataset.day) - Date.parse(habit.dataset.first)) / 86400000);
    const tick = ruler.children[index];
    if (!tick) return;
    tick.classList.remove("kept", "broken", "missed", "open");
    const unanswered = tick.classList.contains("today") ? "open" : "missed";
    tick.classList.add(value === "kept" ? "kept" : value === "broke" ? "broken" : unanswered);
    if (!reduce.matches) restart(tick, "is-pop");
  }
  document.addEventListener("click", async (e) => {
    const button = e.target.closest?.("[data-seg] button");
    if (!button) return;
    const seg = button.closest("[data-seg]");
    const before = seg.dataset.v ?? "";
    const value = before === button.dataset.v ? "" : button.dataset.v;
    setSeg(seg, value);
    try {
      await send("PUT", `/api/habits/${seg.dataset.habit}/days/${seg.dataset.day}`, {
        kept: value ? value === "kept" : null,
      });
      markTick(seg, value);
      setTimeout(() => refresh(["habits"]), 700);
    } catch (err) {
      setSeg(seg, before);
      restart(seg, "is-shaking");
      toast(err.message, true);
    }
  });

  /* ---------- Time: copy an assign command ---------- */

  document.addEventListener("click", async (e) => {
    const copy = e.target.closest?.("[data-copy]");
    if (!copy) return;
    try {
      await navigator.clipboard.writeText(copy.dataset.copy);
      toast("Copied. Paste it in a terminal and add the project's slug.");
    } catch {
      toast("The clipboard is not available here.", true);
    }
  });

  /* ---------- keys: 1 to 4 change the page, / starts a task ---------- */

  document.addEventListener("keydown", (e) => {
    if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target instanceof Element && e.target.closest("input, textarea, [contenteditable]")) {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    const page = PAGES[Number(e.key) - 1];
    if (page && page !== location.pathname) {
      location.href = page;
      return;
    }
    const input = $("#task-new");
    if (e.key === "/" && input) {
      e.preventDefault();
      input.focus();
    }
  });
})();
