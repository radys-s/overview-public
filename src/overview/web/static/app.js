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
  const PAGES = ["/", "/plan", "/time", "/ai", "/projects"];
  const TASKS = ["tasks", "tasks-n", "plan"];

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
        if (row.classList.contains("s-group")) {
          row.innerHTML = li.innerHTML;
          return row;
        }
        if (li.dataset.status) row.dataset.status = li.dataset.status;
        const pick = $(".s-st", row), wantPick = $(".s-st", li);
        if (pick && wantPick) pick.setAttribute("aria-label", wantPick.getAttribute("aria-label"));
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

    /* The status of a task, picked like in Notion: not started, working on it, done.
       The row changes at once; the list regroups when the server has it. */
    const STATUS = [["todo", "Not started"], ["working", "Working on it"], ["done", "Done"]];
    let pick = null;

    function closePick(focus = true) {
      if (!pick) return;
      pick.menu.remove();
      if (focus && pick.button.isConnected) pick.button.focus({ preventScroll: true });
      pick = null;
    }

    async function setStatus(row, status) {
      const before = row.dataset.status;
      if (status === before) return;
      row.dataset.status = status;
      try {
        await send("PUT", `/api/tasks/${row.dataset.id}/status`, { status });
        setTimeout(() => refresh(TASKS), reduce.matches ? 0 : status === "done" ? 700 : 300);
      } catch (err) {
        row.dataset.status = before;
        restart(row, "is-shaking");
        toast(err.message, true);
      }
    }

    function openPick(button) {
      closePick(false);
      const row = button.closest("li");
      const now = row.dataset.status;
      const locked = now === "done" && Boolean(row.dataset.repeat);
      const menu = document.createElement("div");
      menu.className = "lmenu s-pick";
      menu.setAttribute("role", "menu");
      menu.setAttribute("aria-label", `Status of ${$(".s-title", row)?.textContent ?? "the task"}`);
      for (const [key, label] of STATUS) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "lm-item s-pick-item";
        b.setAttribute("role", "menuitemradio");
        b.setAttribute("aria-checked", String(key === now));
        b.disabled = locked && key !== "done";
        const glyph = document.createElement("span");
        glyph.className = "st";
        glyph.dataset.s = key;
        glyph.innerHTML = $("svg", button).outerHTML;
        b.append(glyph, label);
        b.addEventListener("click", () => { closePick(); setStatus(row, key); });
        menu.append(b);
      }
      if (locked) {
        const note = document.createElement("p");
        note.className = "s-pick-note";
        note.textContent = "It repeats: the next one is already planned.";
        menu.append(note);
      }
      document.body.append(menu);
      const at = button.getBoundingClientRect(), box = menu.getBoundingClientRect();
      menu.style.left = `${clamp(at.left - 6, 8, innerWidth - box.width - 8)}px`;
      menu.style.top = `${at.bottom + 6 + box.height > innerHeight - 8 ? at.top - box.height - 6 : at.bottom + 6}px`;
      pick = { menu, button };
      ($('[aria-checked="true"]:not(:disabled)', menu) ?? $(".lm-item:not(:disabled)", menu))?.focus();
    }

    todo.addEventListener("click", (e) => {
      const button = e.target.closest?.("[data-status-pick]");
      if (!button) return;
      if (pick?.button === button) closePick();
      else openPick(button);
    });
    document.addEventListener("pointerdown", (e) => {
      if (pick && !pick.menu.contains(e.target) && !pick.button.contains(e.target)) closePick(false);
    });
    document.addEventListener("scroll", (e) => { if (pick && !pick.menu.contains(e.target)) closePick(false); }, true);
    addEventListener("resize", () => closePick(false));
    document.addEventListener("keydown", (e) => {
      if (!pick) return;
      const all = $$(".lm-item:not(:disabled)", pick.menu);
      const at = all.indexOf(document.activeElement);
      if (e.key === "Escape") { e.preventDefault(); closePick(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); all[(at + 1) % all.length]?.focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); all[(at - 1 + all.length) % all.length]?.focus(); }
      else if (e.key === "Tab") closePick(false);
    }, true);
  }

  /* ---------- Plan: table or board, remembered in this browser ---------- */

  const planned = $(".p-plan");
  if (planned) {
    const KEY = "overview.plan-view";
    const show = (view) => {
      planned.dataset.view = view;
      for (const b of $$("[data-view-set]", planned)) b.setAttribute("aria-pressed", String(b.dataset.viewSet === view));
    };
    try {
      const kept = localStorage.getItem(KEY);
      if (kept === "table" || kept === "board") show(kept);
    } catch {}
    planned.addEventListener("click", (e) => {
      const b = e.target.closest?.("[data-view-set]");
      if (!b) return;
      show(b.dataset.viewSet);
      try { localStorage.setItem(KEY, b.dataset.viewSet); } catch {}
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

  /* ---------- the layout of Today: arrange on the page, save only when asked ---------- */

  // Every change is a preview: the panels move on the page and a bar asks whether to save.
  // Only "Save changes" sends the layout to /api/layout; "Discard" puts the page back.
  // A right click on a panel edits that panel; the gear in the header opens the settings.
  const STILL = "overview.still";
  const layoutData = (() => {
    try { return JSON.parse($("#layout-data")?.textContent || "null"); } catch { return null; }
  })();

  if (layoutData) {
    const { names } = layoutData;
    const title = Object.fromEntries(names.panels.map((p) => [p.name, p.title]));
    const PRESETS = {
      s: "Compact: only as tall as what it holds",
      m: "Standard: shares the column",
      l: "Tall: takes what is left",
    };
    const saved = JSON.stringify(layoutData.layout);
    let draft = JSON.parse(saved);
    let menu = null;
    let opener = null;
    let bar = null;
    let arranging = false;
    let leaving = false;

    const pod = (area) => $(`.d-grid > [data-area="${area}"]`);
    const panelEl = (name) => $(`.d-grid > [data-area] > [data-o="${name}"]`);
    const changed = () => JSON.stringify(draft) !== saved;

    const locate = (layout, name) => {
      for (const [area, items] of Object.entries(layout.areas)) {
        const index = items.findIndex((i) => i.name === name);
        if (index >= 0) return { area, index, item: items[index] };
      }
      return null;
    };

    const take = (layout, name) => {
      const at = locate(layout, name);
      if (at) return layout.areas[at.area].splice(at.index, 1)[0];
      layout.hidden = layout.hidden.filter((n) => n !== name);
      return { name, size: "m" };
    };

    // The page shows the draft: each panel in its area, in order, at its size.
    function show() {
      for (const [area, items] of Object.entries(draft.areas)) {
        const home = pod(area);
        for (const { name, size } of items) {
          const el = panelEl(name);
          if (!el || !home) continue;
          el.dataset.size = size;
          el.draggable = arranging;
          home.append(el);
        }
      }
      const tucked = pod("hidden");
      for (const name of draft.hidden) {
        const el = panelEl(name);
        if (el && tucked) { el.draggable = false; tucked.append(el); }
      }
      markMore();
      showBar();
    }

    // The draft read back from the page after a drag.
    function readPage() {
      for (const area of Object.keys(draft.areas)) {
        draft.areas[area] = $$(":scope > [data-o]", pod(area)).map((el) => ({
          name: el.dataset.o,
          size: el.dataset.size || "m",
        }));
      }
    }

    function showBar() {
      if (!changed() && !arranging) {
        bar?.remove();
        bar = null;
        return;
      }
      if (!bar) {
        bar = document.createElement("div");
        bar.className = "lbar";
        bar.setAttribute("role", "region");
        bar.setAttribute("aria-label", "Layout changes");
        bar.addEventListener("click", (e) => {
          const act = e.target.closest?.("[data-act]")?.dataset.act;
          if (act === "save") save();
          else if (act === "discard") discard();
          else if (act === "done") arrange(false);
        });
        document.body.append(bar);
      }
      bar.innerHTML = changed()
        ? `<p><b>Layout changed.</b> Save changes?</p><button type="button" class="ls-btn" data-act="discard">Discard</button><button type="button" class="ls-btn ls-save" data-act="save">Save changes</button>`
        : `<p>Drag a panel by its heading to move it.</p><button type="button" class="ls-btn" data-act="done">Done</button>`;
    }

    async function save(method = "PUT") {
      try {
        const answer = await fetch("/api/layout", {
          method,
          headers: { "Content-Type": "application/json" },
          body: method === "PUT" ? JSON.stringify(draft) : undefined,
        });
        if (!answer.ok) throw new Error(String(answer.status));
        try { sessionStorage.setItem(STILL, "1"); } catch { /* the opening plays once more */ }
        leaving = true;
        location.reload();
      } catch {
        toast("The layout could not be saved.", true);
      }
    }

    function discard() {
      draft = JSON.parse(saved);
      arrange(false);
      show();
    }

    /* Dragging on the page: a panel follows the pointer from pod to pod. */
    let dragged = null;
    function arrange(on) {
      arranging = on;
      html.classList.toggle("is-arranging", on);
      for (const el of $$(".d-grid > [data-area]:not([data-area='hidden']) > [data-o]")) el.draggable = on;
      showBar();
    }

    document.addEventListener("dragstart", (e) => {
      const el = arranging && e.target instanceof Element ? e.target.closest(".d-grid > [data-area] > [data-o]") : null;
      if (!el) return;
      dragged = el;
      el.classList.add("is-dragged");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", el.dataset.o);
    });
    document.addEventListener("dragover", (e) => {
      if (!dragged || !(e.target instanceof Element)) return;
      const home = e.target.closest(".d-grid > [data-area]:not([data-area='hidden'])");
      if (!home) return;
      e.preventDefault();
      const across = home.dataset.area === "strip";
      const others = $$(":scope > [data-o]", home).filter((el) => el !== dragged);
      const before = others.find((el) => {
        const r = el.getBoundingClientRect();
        return across ? e.clientX < r.left + r.width / 2 : e.clientY < r.top + r.height / 2;
      });
      if (before) { if (dragged.nextElementSibling !== before) home.insertBefore(dragged, before); }
      else if (home.lastElementChild !== dragged) home.append(dragged);
    });
    document.addEventListener("drop", (e) => { if (dragged) e.preventDefault(); });
    document.addEventListener("dragend", () => {
      if (!dragged) return;
      dragged.classList.remove("is-dragged");
      dragged = null;
      readPage();
      markMore();
      showBar();
    });

    /* The right-click menu of one panel. */
    function closeMenu() {
      if (!menu) return;
      menu.remove();
      menu = null;
      opener?.focus?.({ preventScroll: true });
      opener = null;
    }

    function item(label, act, { disabled = false, pressed = null, cls = "", note = "" } = {}) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `lm-item ${cls}`.trim();
      b.setAttribute("role", pressed === null ? "menuitem" : "menuitemradio");
      if (pressed !== null) b.setAttribute("aria-checked", String(pressed));
      b.textContent = label;
      if (note) {
        const small = document.createElement("small");
        small.textContent = note;
        b.append(small);
      }
      b.disabled = disabled;
      b.addEventListener("click", () => { closeMenu(); act(); });
      return b;
    }

    function group(label, children, cls = "") {
      const g = document.createElement("div");
      g.className = `lm-group ${cls}`.trim();
      g.setAttribute("role", "group");
      if (label) {
        g.setAttribute("aria-label", label);
        const h = document.createElement("p");
        h.className = "lm-label";
        h.textContent = label;
        g.append(h);
      }
      g.append(...children);
      return g;
    }

    function openMenu(x, y, name) {
      closeMenu();
      opener = document.activeElement;
      const at = locate(draft, name);
      const items = draft.areas[at.area];
      const edit = (fn) => () => { fn(draft); show(); };
      menu = document.createElement("div");
      menu.className = "lmenu";
      menu.setAttribute("role", "menu");
      menu.setAttribute("aria-label", `Edit ${title[name]}`);
      const head = document.createElement("p");
      head.className = "lm-title";
      head.textContent = `Edit ${title[name]}`;
      menu.append(
        head,
        group("Preset", names.sizes.map((z) =>
          item(PRESETS[z.key].split(": ")[0], edit((l) => { locate(l, name).item.size = z.key; }), { pressed: z.key === at.item.size, note: PRESETS[z.key].split(": ")[1] }))),
        group("Place", [
          item("Move up", edit((l) => { const a = l.areas[at.area]; [a[at.index - 1], a[at.index]] = [a[at.index], a[at.index - 1]]; }), { disabled: at.index === 0 }),
          item("Move down", edit((l) => { const a = l.areas[at.area]; [a[at.index + 1], a[at.index]] = [a[at.index], a[at.index + 1]]; }), { disabled: at.index === items.length - 1 }),
          item("Drag on the page", () => arrange(true)),
        ]),
        group("Move to", names.areas.filter((a) => a.key !== at.area).map((a) =>
          item(a.name, edit((l) => { l.areas[a.key].push(take(l, name)); })))),
        group("", [item("Hide this panel", edit((l) => { take(l, name); l.hidden.push(name); }), { cls: "lm-bad" })]),
      );
      document.body.append(menu);
      const box = menu.getBoundingClientRect();
      menu.style.left = `${clamp(x, 8, innerWidth - box.width - 8)}px`;
      menu.style.top = `${clamp(y, 8, innerHeight - box.height - 8)}px`;
      $(".lm-item:not(:disabled)", menu)?.focus();
    }

    // A right click in a gap between panels edits the panel closest to it.
    function nearestPanel(e) {
      if (!e.target.closest(".d-grid") || e.target.closest(".d-core")) return null;
      let best = null, far = Infinity;
      for (const el of $$(".d-grid > [data-area]:not([data-area='hidden']) > [data-o]")) {
        const r = el.getBoundingClientRect();
        if (!r.width) continue;
        const d = Math.hypot(Math.max(r.left - e.clientX, 0, e.clientX - r.right), Math.max(r.top - e.clientY, 0, e.clientY - r.bottom));
        if (d < far) { far = d; best = el; }
      }
      return best;
    }

    document.addEventListener("contextmenu", (e) => {
      if (e.shiftKey || !(e.target instanceof Element)) return;
      if (e.target.closest("a, input, textarea, select, button")) return;
      const panel = e.target.closest(".d-grid > [data-area] > [data-o]") ?? nearestPanel(e);
      if (!panel || !title[panel.dataset.o]) return;
      e.preventDefault();
      openMenu(e.clientX, e.clientY, panel.dataset.o);
    });
    document.addEventListener("pointerdown", (e) => { if (menu && !menu.contains(e.target)) closeMenu(); });
    addEventListener("blur", closeMenu);
    addEventListener("resize", closeMenu);
    document.addEventListener("scroll", closeMenu, true);
    document.addEventListener("keydown", (e) => {
      if (!menu) return;
      const all = $$(".lm-item:not(:disabled)", menu);
      const at = all.indexOf(document.activeElement);
      if (e.key === "Escape") { e.preventDefault(); closeMenu(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); all[(at + 1) % all.length]?.focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); all[(at - 1 + all.length) % all.length]?.focus(); }
      else if (e.key === "Tab") closeMenu();
    }, true);

    /* The settings, from the gear only: every area as a column of panels to drag, size and hide. */
    function openSheet() {
      const sheet = JSON.parse(JSON.stringify(draft));
      const dialog = document.createElement("dialog");
      dialog.className = "lsheet";
      dialog.setAttribute("aria-labelledby", "lsheet-title");
      dialog.innerHTML = `
        <form method="dialog" class="ls-frame">
          <header class="ls-head"><h2 id="lsheet-title">Layout settings</h2><p>Drag a panel to another area or place, pick its preset, or hide it. Nothing changes until you save it on the page. Far left and far right show from 2200 px wide.</p></header>
          <div class="ls-cols"></div>
          <footer class="ls-foot"><button type="button" class="ls-btn" data-act="reset">Default layout</button><span></span><button type="button" class="ls-btn" data-act="cancel">Cancel</button><button type="button" class="ls-btn ls-save" data-act="apply">Preview on the page</button></footer>
        </form>`;
      const cols = $(".ls-cols", dialog);
      let moving = null;

      const lists = () => [...names.areas.map((a) => [a.key, a.name, sheet.areas[a.key]]), ["hidden", "Hidden", sheet.hidden.map((n) => ({ name: n }))]];

      function place(name, area, index) {
        const at = locate(sheet, name);
        let size = "m";
        if (at) {
          size = sheet.areas[at.area].splice(at.index, 1)[0].size;
          if (at.area === area && at.index < index) index -= 1;
        } else {
          sheet.hidden = sheet.hidden.filter((n) => n !== name);
        }
        if (area === "hidden") sheet.hidden.splice(index, 0, name);
        else sheet.areas[area].splice(index, 0, { name, size });
        render(name);
      }

      function render(focusName) {
        cols.replaceChildren(...lists().map(([key, label, entries]) => {
          const col = document.createElement("section");
          col.className = `ls-col${key === "hidden" ? " is-hidden" : ""}`;
          col.dataset.area = key;
          col.innerHTML = `<h3>${label}</h3><ol class="ls-list"></ol>`;
          const list = $(".ls-list", col);
          for (const entry of entries) {
            const li = document.createElement("li");
            li.className = "ls-chip";
            li.draggable = true;
            li.dataset.name = entry.name;
            const name = document.createElement("span");
            name.className = "ls-name";
            name.textContent = title[entry.name];
            li.append(name);
            if (key !== "hidden") {
              const sizes = document.createElement("span");
              sizes.className = "ls-sizes";
              sizes.setAttribute("role", "group");
              sizes.setAttribute("aria-label", `Preset of ${title[entry.name]}`);
              for (const z of names.sizes) {
                const b = document.createElement("button");
                b.type = "button";
                b.textContent = z.key.toUpperCase();
                b.title = PRESETS[z.key];
                b.setAttribute("aria-pressed", String(entry.size === z.key));
                b.addEventListener("click", () => { entry.size = z.key; render(entry.name); });
                sizes.append(b);
              }
              li.append(sizes);
            }
            const where = document.createElement("select");
            where.setAttribute("aria-label", `Area of ${title[entry.name]}`);
            for (const [k, l] of lists()) where.append(new Option(l, k, false, k === key));
            where.addEventListener("change", () => place(entry.name, where.value, where.value === "hidden" ? sheet.hidden.length : sheet.areas[where.value].length));
            li.append(where);
            li.addEventListener("dragstart", (e) => { moving = entry.name; li.classList.add("is-dragged"); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", entry.name); });
            li.addEventListener("dragend", () => { moving = null; $$(".is-dragged, .is-over", dialog).forEach((x) => x.classList.remove("is-dragged", "is-over")); });
            list.append(li);
          }
          const indexAt = (y) => {
            const chips = $$(".ls-chip:not(.is-dragged)", list);
            const before = chips.find((c) => { const r = c.getBoundingClientRect(); return y < r.top + r.height / 2; });
            const all = $$(".ls-chip", list);
            return before ? all.indexOf(before) : all.length;
          };
          col.addEventListener("dragover", (e) => { if (!moving) return; e.preventDefault(); col.classList.add("is-over"); });
          col.addEventListener("dragleave", (e) => { if (!col.contains(e.relatedTarget)) col.classList.remove("is-over"); });
          col.addEventListener("drop", (e) => { if (!moving) return; e.preventDefault(); e.stopPropagation(); place(moving, key, indexAt(e.clientY)); });
          return col;
        }));
        if (focusName) $(`.ls-chip[data-name="${focusName}"] select`, cols)?.focus({ preventScroll: true });
      }

      dialog.addEventListener("click", (e) => {
        const act = e.target.closest?.("[data-act]")?.dataset.act;
        if (act === "cancel") dialog.close();
        else if (act === "apply") { dialog.close(); draft = sheet; show(); }
        else if (act === "reset") {
          const fresh = { areas: {}, hidden: [] };
          for (const a of names.areas) fresh.areas[a.key] = [];
          for (const p of names.panels) fresh.areas[p.area].push({ name: p.name, size: p.size });
          Object.assign(sheet, fresh);
          render();
        }
        else if (e.target === dialog) dialog.close();
      });
      dialog.addEventListener("close", () => dialog.remove());
      render();
      document.body.append(dialog);
      dialog.showModal();
    }

    $("[data-layout-settings]")?.addEventListener("click", openSheet);
    addEventListener("beforeunload", (e) => { if (changed() && !leaving) e.preventDefault(); });
  }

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
