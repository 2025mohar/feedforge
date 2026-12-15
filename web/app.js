// FeedForge web client.
// Notes on security:
//  - The user_id is *never* stored in localStorage or sent in the URL.
//    The server issues an HttpOnly signed session cookie; we use
//    `credentials: "same-origin"` to make sure it travels.
//  - Story URLs are validated to http(s) only before being used as href
//    (defense vs. javascript: / data: scheme XSS).
//  - Item fields are inserted as text nodes / attribute properties,
//    never via innerHTML, so even a malicious title can't break out.

const $ = (sel) => document.querySelector(sel);
const API_BASE = ""; // same-origin

function safeUrl(rawUrl, itemId) {
  if (typeof rawUrl === "string") {
    try {
      const u = new URL(rawUrl);
      if (u.protocol === "http:" || u.protocol === "https:") return u.toString();
    } catch (_) {
      /* fall through */
    }
  }
  return `https://news.ycombinator.com/item?id=${encodeURIComponent(itemId)}`;
}

function fmtAge(h) {
  if (h < 1) return `${Math.round(h * 60)}m`;
  if (h < 24) return `${Math.round(h)}h`;
  return `${Math.round(h / 24)}d`;
}

async function whoami() {
  const r = await fetch(`${API_BASE}/auth/whoami`, { credentials: "same-origin" });
  if (!r.ok) return null;
  const d = await r.json();
  return d.user_id;
}

async function logEvent(payload) {
  try {
    await fetch(`${API_BASE}/event`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (e) {
    console.warn("event log failed", e);
  }
}

async function logout() {
  await fetch(`${API_BASE}/auth/logout`, {
    method: "POST",
    credentials: "same-origin",
  });
  await loadFeed();
}

function buildRow(item, idx, feedId) {
  const li = document.createElement("li");
  li.className = "row";

  const rank = document.createElement("div");
  rank.className = "rank";
  rank.textContent = `${idx + 1}.`;
  li.appendChild(rank);

  const body = document.createElement("div");

  const a = document.createElement("a");
  a.className = "title";
  a.href = safeUrl(item.url, item.item_id);   // property assignment is safe
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = item.title ?? "";           // text node — no HTML parsing
  a.addEventListener("click", () => {
    logEvent({
      item_id: item.item_id,
      event_type: "click",
      feed_id: feedId,
      rank_position: idx + 1,
    });
  });
  body.appendChild(a);

  const meta = document.createElement("div");
  meta.className = "meta";
  meta.append(
    document.createTextNode(
      `${item.score} pts · ${item.descendants} comments · ${fmtAge(item.age_hours)} `
    )
  );
  const srcTag = document.createElement("span");
  srcTag.className = "tag";
  srcTag.textContent = item.source;
  meta.appendChild(srcTag);

  const scoreTag = document.createElement("span");
  scoreTag.className = "tag";
  scoreTag.textContent = `score ${Number(item.rank_score).toFixed(3)}`;
  meta.appendChild(scoreTag);

  body.appendChild(meta);
  li.appendChild(body);

  // Log impression
  logEvent({
    item_id: item.item_id,
    event_type: "impression",
    rank_position: idx + 1,
  });
  return li;
}

async function loadFeed() {
  $("#status").textContent = "Loading…";
  const t0 = performance.now();
  const r = await fetch(`${API_BASE}/feed?k=25`, { credentials: "same-origin" });
  if (!r.ok) {
    $("#status").textContent = `Error: ${r.status}`;
    return;
  }
  const data = await r.json();
  const ms = Math.round(performance.now() - t0);
  $("#status").textContent = `Served ${data.items.length} items in ${ms}ms · user=${data.user_id}`;
  if (data.demo_snapshot) {
    $("#status").textContent += " · Hacker News snapshot";
  }
  $("#uid").textContent = data.user_id;

  const ol = $("#feed");
  ol.replaceChildren();
  data.items.forEach((item, idx) => ol.appendChild(buildRow(item, idx, data.feed_id)));
}

document.addEventListener("DOMContentLoaded", async () => {
  $("#reload").addEventListener("click", loadFeed);
  $("#logout").addEventListener("click", logout);
  await loadFeed();
});
