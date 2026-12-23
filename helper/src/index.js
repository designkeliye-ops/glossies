// Glossies helper (Cloudflare Worker).
// POST /ask  {q, card?}      -> {answer}        a short plain answer
// POST /more {have, n?}      -> {cards}         fresh glossies when the deck runs low
// The API key is a Worker secret (ANTHROPIC_API_KEY). It is never sent to the phone.
import Anthropic from "@anthropic-ai/sdk";

const MODEL = "claude-opus-5-5";
const CAPS = { ask: 150, more: 12 }; // per day, only when the COUNT store is set up

const RULES = `You write for a product designer with no coding background who is learning tech, AI, business and data words.
Example first, then the idea. Plain words, short sentences, one idea per sentence.
Never invent products, numbers, quotes or links. Say so when you are not sure.
Do not ask for or repeat passwords, keys or personal details.`;

const S = { type: "string" };
const TRACKS = ["world", "work", "people", "tricks", "base"];
const TAGS = ["Around the World", "Foundation", "Writing", "Your work", "Claude tricks"];
const CARD_SCHEMA = {
  type: "object", additionalProperties: false, required: ["cards"],
  properties: { cards: { type: "array", items: {
    type: "object", additionalProperties: false,
    required: ["id", "track", "level", "term", "from", "hook", "plain", "eli5", "like", "you", "deeper", "examples", "uses", "related", "tags", "picture"],
    properties: {
      id: S, track: { type: "string", enum: TRACKS }, level: { type: "string", enum: ["word", "idea", "big"] },
      term: S, from: S, hook: S, plain: S, eli5: S, like: S, you: S,
      deeper: { type: "array", items: S },
      examples: { type: "array", items: { type: "object", additionalProperties: false, required: ["name", "what", "url"], properties: { name: S, what: S, url: S } } },
      uses: { type: "array", items: S }, related: { type: "array", items: S },
      tags: { type: "array", items: { type: "string", enum: TAGS } },
      picture: S,
    } } } },
};

const json = (body, status, origin) => new Response(JSON.stringify(body), {
  status, headers: { "content-type": "application/json", ...cors(origin) },
});
const cors = origin => ({
  "access-control-allow-origin": origin, "access-control-allow-methods": "POST, OPTIONS",
  "access-control-allow-headers": "content-type", "access-control-max-age": "86400", vary: "origin",
});

async function underCap(env, kind) {
  if (!env.COUNT) return true;
  const key = `${kind}:${new Date().toISOString().slice(0, 10)}`;
  const n = parseInt((await env.COUNT.get(key)) || "0", 10);
  if (n >= CAPS[kind]) return false;
  await env.COUNT.put(key, String(n + 1), { expirationTtl: 60 * 60 * 48 });
  return true;
}

async function call(client, body) {
  const res = await client.beta.messages.create({
    model: MODEL, system: RULES, betas: ["server-side-fallback-2026-07-01"], fallbacks: "default", ...body,
  });
  if (res.stop_reason === "refusal") throw new Error("declined");
  return res.content.filter(b => b.type === "text").map(b => b.text).join("");
}

async function ask(client, { q, card }) {
  q = String(q || "").slice(0, 500).trim();
  if (!q) throw new Error("empty");
  const ctx = card && card.term ? `They are looking at the glossy "${String(card.term).slice(0, 120)}": ${String(card.plain || "").slice(0, 600)}\n\n` : "";
  const answer = await call(client, {
    max_tokens: 4000, output_config: { effort: "low" },
    messages: [{ role: "user", content: `${ctx}Question: ${q}\n\nAnswer in under 120 words. No headings, no lists unless they help.` }],
  });
  return { answer };
}

async function wikiPicture(title) {
  if (!title) return null;
  try {
    const r = await fetch("https://en.wikipedia.org/api/rest_v1/page/summary/" + encodeURIComponent(title.replace(/ /g, "_")),
      { headers: { "user-agent": "GlossiesHelper/1.0 (personal learning app)" } });
    if (!r.ok) return null;
    const d = await r.json(), o = d.originalimage || {}, t = d.thumbnail || {};
    if (!o.source || /\.svg/i.test(o.source) || (o.width || 0) < 320) return null;
    const img = t.source && o.width > 960 ? t.source.replace(/\/\d+px-/, "/960px-") : o.source;
    return { img, credit: "Wikipedia · " + (d.title || title), creditUrl: d.content_urls?.desktop?.page || "" };
  } catch { return null; }
}

async function more(client, { have, n }) {
  n = Math.max(1, Math.min(5, parseInt(n, 10) || 5));
  const list = (Array.isArray(have) ? have : []).slice(0, 600).map(t => String(t).slice(0, 80));
  const text = await call(client, {
    max_tokens: 24000, output_config: { effort: "low", format: { type: "json_schema", schema: CARD_SCHEMA } },
    messages: [{ role: "user", content:
`Write ${n} new glossies: tech, AI, business or data concepts useful to a designer working on AI products. Mix foundations and current ideas. Not plain English words, not niche jargon.
Do NOT repeat any of these or close variants: ${JSON.stringify(list)}
Fields: id kebab-case; term (acronyms with the expansion in brackets); from "Made for you"; hook = a concrete everyday scene, no definition; plain = 2-3 short sentences; eli5 = 3-4 short sentences for someone new to the field: the background first, then the idea with an everyday picture, then why it matters, no jargon; like = one comparison to design work; you = what it means for a designer; deeper = 2 short paragraphs; examples = 1-2 real products, url only if certain else ""; uses 3-4; related 3-5; tags 1-3 (add "Foundation" to foundational words); picture = an English Wikipedia article title whose lead photo shows an everyday object matching the hook, never a logo or person.` }],
  });
  const cards = JSON.parse(text).cards.slice(0, n);
  const today = new Date().toISOString().slice(0, 10);
  await Promise.all(cards.map(async c => {
    const p = await wikiPicture(c.picture) || await wikiPicture(c.term.replace(/\s*\(.*\)/, ""));
    delete c.picture;
    Object.assign(c, p || {}, { id: "live-" + String(c.id).toLowerCase().replace(/[^a-z0-9-]+/g, "-").slice(0, 50), added: today, live: true });
  }));
  return { cards };
}

export default {
  async fetch(req, env) {
    const origin = req.headers.get("origin") || "";
    const allowed = origin === (env.ORIGIN || "") || /^http:\/\/localhost(:\d+)?$/.test(origin);
    if (!allowed) return new Response("Not allowed", { status: 403 });
    if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(origin) });
    if (req.method !== "POST") return json({ error: "POST only" }, 405, origin);
    const path = new URL(req.url).pathname.replace(/\/+$/, "");
    const kind = path === "/ask" ? "ask" : path === "/more" ? "more" : "";
    if (!kind) return json({ error: "not found" }, 404, origin);
    if (!(await underCap(env, kind))) return json({ error: "That's enough for today. More tomorrow." }, 429, origin);
    let body;
    try { body = await req.json(); } catch { return json({ error: "bad request" }, 400, origin); }
    const client = new Anthropic({ apiKey: env.ANTHROPIC_API_KEY });
    try {
      return json(kind === "ask" ? await ask(client, body) : await more(client, body), 200, origin);
    } catch (e) {
      const msg = e?.message === "declined" ? "The AI declined that one." : e?.message === "empty" ? "Type a question first." : "Couldn't reach the AI. Try again in a moment.";
      return json({ error: msg }, e?.status === 429 ? 429 : 502, origin);
    }
  },
};
