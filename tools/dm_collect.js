// Reel Radar — collect reel links from an Instagram DM thread (instagram.com/direct/t/<id>/).
//
// How it is used: open the thread in a logged-in browser, run this in the page (devtools console or the
// assistant's JavaScript tool). It scrolls up until the start of the chat (or until it meets a code in
// STOP_AT, for incremental runs) and reads each shared card's React props, which carry
// {shortCode, isReel, sharedInThread.timestampMs}. Text bubbles right after a card are kept as its note.
// Nothing is sent anywhere; the result stays in window.__rr. Turn it into links.jsonl with
// `window.__rrJsonl()` and save that for `python -m reel_radar.pipeline import`.
//
// Why React props: shared reels in web DMs are rendered without <a href>, and the private DM API is closed
// to web pages, so the props are the only place the shortcode is visible.

(() => {
  const STOP_AT = new Set(window.__rrStopAt || []);   // codes already in the queue (incremental run)
  const ME = window.__rrMe || "owner.account", OTHER = window.__rrOther || "second.account";
  window.__rr = { reels: {}, order: [] };
  const fiber = el => { const k = Object.keys(el).find(k => k.startsWith("__reactFiber")); return k ? el[k] : null; };

  function collect() {
    const sc = [...document.querySelectorAll("main div")].find(
      d => getComputedStyle(d).overflowY === "scroll" && d.scrollHeight > d.clientHeight * 2);
    if (!sc) return { error: "no scroller" };
    window.__rrSc = sc;
    let list = sc; while (list.children.length < 3 && list.children[0]) list = list.children[0];
    const mid = sc.getBoundingClientRect().left + sc.clientWidth / 2;
    let cur = null, hitStop = false;
    for (const row of list.children) {
      let info = null;
      for (const el of row.querySelectorAll("img,video,div[role=button]")) {
        let f = fiber(el);
        for (let i = 0; i < 30 && f; i++) { if (f.memoizedProps && f.memoizedProps.shortCode) { info = f.memoizedProps; break; } f = f.return; }
        if (info) break;
      }
      if (info) {
        const code = info.shortCode, im = row.querySelector("img");
        const side = im && (im.getBoundingClientRect().left + im.getBoundingClientRect().width / 2) > mid ? "me" : "other";
        if (STOP_AT.has(code)) hitStop = true;
        if (!window.__rr.reels[code]) {
          window.__rr.reels[code] = { code, isReel: !!info.isReel, ts: info.sharedInThread && info.sharedInThread.timestampMs, side, notes: [] };
          window.__rr.order.push(code);
        }
        cur = code; continue;
      }
      const bub = row.querySelector('div[dir="auto"]');
      if (bub && cur) {
        const t = bub.innerText.trim(), rec = window.__rr.reels[cur];
        if (t && t.length < 500 && !rec.notes.includes(t)) rec.notes.push(t);
      }
    }
    return { hitStop };
  }

  window.__rrJsonl = () => window.__rr.order.map(c => {
    const r = window.__rr.reels[c];
    return JSON.stringify({
      url: `https://www.instagram.com/${r.isReel ? "reel" : "p"}/${c}/`,
      note: r.notes.join(" / "),
      sender: r.side === "me" ? ME : OTHER,
      sent_at: r.ts ? new Date(r.ts).toISOString() : "",
    });
  }).join("\n");

  window.__rrDone = false;
  (async () => {
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    let stuck = 0, last = null;
    while (stuck < 8) {
      const res = collect();
      if (res.hitStop) break;
      window.__rrSc.scrollTop -= window.__rrSc.clientHeight * 0.7;
      await sleep(1000);
      stuck = window.__rrSc.scrollTop === last ? stuck + 1 : 0;
      last = window.__rrSc.scrollTop;
    }
    collect();
    window.__rrDone = true;
  })();
  return "started";
})();
