'use strict';
// News: a read-only view of the day's Watch list and News (the stories the morning report chose) and the sources
// the collector watches. All text is the owner's data, drawn as DOM text, never as HTML.
// Reply on a story opens an unsent main Chats draft with that story attached (WizardApp.nav.openContextDraft);
// this app never sends anything.
const el = id => document.getElementById(id);
let days = [], current = '';

function say(text, kind = '') {
  const s = el('status');
  s.classList.toggle('wz-sr', !kind);
  s.textContent = text;
}

async function get(path) {
  const r = await fetch(path, { headers: { Accept: 'application/json' } });
  let body = {};
  try { body = await r.json(); } catch (e) {}
  if (!r.ok) throw new Error(body.error || 'News could not be read. Try again.');
  return body;
}

function safeUrl(u) {
  try { const x = new URL(u); return (x.protocol === 'https:' || x.protocol === 'http:') ? x.href : ''; } catch (e) { return ''; }
}

function link(url, label) {
  const href = safeUrl(url);
  if (!href) return document.createTextNode('');
  const a = document.createElement('a');
  a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.className = 'nw-link';
  a.textContent = label;
  try { a.title = new URL(href).hostname.replace(/^www\./, ''); } catch (e) {}
  return a;
}

function withBold(text, bold) {
  const frag = document.createDocumentFragment();
  const i = bold ? text.toLowerCase().indexOf(bold.toLowerCase()) : -1;
  if (i < 0) { frag.append(text); return frag; }
  const b = document.createElement('strong'); b.textContent = text.slice(i, i + bold.length);
  frag.append(text.slice(0, i), b, text.slice(i + bold.length));
  return frag;
}

const canReply = () => typeof window.WizardApp?.nav?.openContextDraft === 'function';

// The draft payload comes with the day (api/day), so the tap calls the shell synchronously (user activation).
function replyButton(ctx) {
  if (!ctx || !canReply()) return document.createTextNode('');
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'wz-button secondary nw-reply'; b.textContent = 'Reply';
  b.title = 'Start a chat with your agent about this story';
  b.onclick = () => {
    try {
      const receipt = WizardApp.nav.openContextDraft(ctx);
      if (receipt?.kind !== 'unsent-draft' || receipt.sent !== false) throw new Error('Could not confirm an unsent draft. Nothing was sent.');
      say('Draft opened in Chats with this item attached. Nothing sent.', 'info');
    } catch (e) {
      say(e.message === 'Context draft unavailable' ? 'Reload Wizard (refresh the whole page) to turn on Reply. Nothing sent.' : (e.message || 'Could not open Chats. Nothing sent.'), 'error');
    }
  };
  return b;
}

function hostOf(url) { try { return new URL(url).hostname.replace(/^www\./, ''); } catch (e) { return ''; } }

// X posts as cards (switch x-cards, news#5): the post as it looks on X. Images come only from this box
// (/news/api/media/<sha>), never from x.com or twimg.com.
const localImg = u => (typeof u === 'string' && /^\/news\/api\/media\/[0-9a-f]{64}$/.test(u)) ? u : '';
function postDate(iso) {
  const d = new Date(iso || '');
  if (isNaN(d)) return '';
  const s = d.getDate() + ' ' + d.toLocaleDateString('en-GB', { month: 'short' });
  return d.getFullYear() === new Date().getFullYear() ? s : s + ' ' + d.getFullYear();
}
function linked(text) {
  const frag = document.createDocumentFragment();
  for (const part of String(text || '').split(/(https?:\/\/[^\s]+)/)) {
    const m = /^(https?:\/\/\S+?)([).,;:!?'"”’]*)$/.exec(part);
    const href = m && safeUrl(m[1]);
    if (!href) { frag.append(part); continue; }
    const a = document.createElement('a');
    a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.className = 'nw-x-link';
    a.textContent = m[1].replace(/^https?:\/\/(www\.)?/, '');
    frag.append(a, m[2]);
  }
  return frag;
}
function avatar(p, size) {
  const src = localImg(p.avatar);
  const letter = document.createElement('span');
  letter.className = 'nw-x-av nw-x-av-' + size; letter.setAttribute('aria-hidden', 'true');
  letter.textContent = (p.name || p.handle || '?').trim().charAt(0).toUpperCase();
  if (!src) return letter;
  const img = document.createElement('img');
  img.className = 'nw-x-av nw-x-av-' + size; img.alt = ''; img.src = src; img.loading = 'lazy'; img.decoding = 'async';
  img.width = img.height = size;
  img.onerror = () => img.replaceWith(letter);
  return img;
}
function postHead(p, size) {
  const head = document.createElement('div'); head.className = 'nw-x-head';
  const who = document.createElement('div'); who.className = 'nw-x-who';
  const name = document.createElement('strong'); name.className = 'nw-x-name'; name.textContent = p.name || p.handle;
  const meta = document.createElement('span'); meta.className = 'nw-x-handle';
  meta.textContent = [p.handle ? '@' + p.handle : '', postDate(p.date)].filter(Boolean).join(' · ');
  who.append(name, meta); head.append(avatar(p, size), who);
  return head;
}
function postMedia(p, url) {
  const photo = (p.photos || []).find(x => localImg(x.url));
  const video = !photo && (p.videos || []).find(x => localImg(x.thumb));
  const src = photo ? photo.url : video ? video.thumb : '';
  if (!src) return document.createTextNode('');
  const href = safeUrl(p.url || url);
  const box = document.createElement(href ? 'a' : 'div'); box.className = 'nw-x-media' + (video ? ' nw-x-video' : '');
  if (href) { box.href = href; box.target = '_blank'; box.rel = 'noopener noreferrer'; box.setAttribute('aria-label', 'Open the post'); }
  const img = document.createElement('img'); img.src = src; img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
  const m = photo || video;
  if (m.w > 0 && m.h > 0) { img.width = m.w; img.height = m.h; }
  img.onerror = () => box.remove();
  box.append(img);
  return box;
}
function xCard(w) {
  const p = w.post, card = document.createElement('article'); card.className = 'nw-x';
  const text = document.createElement('p'); text.className = 'nw-x-text'; text.append(linked(p.text));
  card.append(postHead(p, 28));
  if (p.text) card.append(text);
  card.append(postMedia(p, w.url));
  if (p.quote) {
    const q = p.quote, box = document.createElement('div'); box.className = 'nw-x nw-x-quote';
    const qt = document.createElement('p'); qt.className = 'nw-x-text'; qt.append(linked(q.text));
    box.append(postHead(q, 20));
    if (q.text) box.append(qt);
    box.append(postMedia(q, q.url));
    card.append(box);
  }
  return card;
}

function drawWatch(items) {
  const list = el('watch'); list.replaceChildren();
  for (const w of items) {
    const li = document.createElement('li'); li.className = 'nw-item';
    const head = document.createElement('div'); head.className = 'nw-src-name'; head.textContent = w.source;
    if (w.post && (w.post.name || w.post.handle)) {
      li.append(head, xCard(w));
    } else {
      const p = document.createElement('p'); p.className = w.verbatim ? 'nw-text nw-quote' : 'nw-text';
      p.textContent = w.verbatim ? '“' + w.text + '”' : w.text;
      li.append(head, p);
    }
    if (w.why) { const why = document.createElement('p'); why.className = 'nw-why'; why.textContent = 'Why it matters: ' + w.why.replace(/\.$/, '') + '.'; li.append(why); }
    const meta = document.createElement('div'); meta.className = 'nw-meta';
    meta.append(link(w.url, 'Open ' + (hostOf(w.url) || 'source') + ' ↗'), replyButton(w.reply));
    li.append(meta); list.append(li);
  }
  if (!items.length) { const li = document.createElement('li'); li.className = 'nw-none'; li.textContent = 'Nothing new from your sources.'; list.append(li); }
}

function drawNews(items, gap) {
  const list = el('news'); list.replaceChildren();
  for (const n of items) {
    const li = document.createElement('li'); li.className = 'nw-item';
    const p = document.createElement('p'); p.className = 'nw-text'; p.append(withBold(n.summary, n.bold));
    const meta = document.createElement('div'); meta.className = 'nw-meta';
    const s = document.createElement('span'); s.textContent = n.source;
    meta.append(s, link(n.url, 'Open ↗'), replyButton(n.reply));
    li.append(p, meta); list.append(li);
  }
  if (!items.length) { const li = document.createElement('li'); li.className = 'nw-none'; li.textContent = 'Nothing notable today.'; list.append(li); }
  el('gap').hidden = !gap; el('gap').textContent = gap || '';
}

function drawSources(src) {
  for (const [key, id] of [['watch', 'src-watch'], ['news', 'src-news']]) {
    const ul = el(id); ul.replaceChildren();
    for (const s of src[key] || []) {
      const li = document.createElement('li');
      const href = safeUrl(s.url || '');
      const chip = document.createElement(href ? 'a' : 'span');
      chip.className = 'wz-chip nw-chip';
      if (href) { chip.href = href; chip.target = '_blank'; chip.rel = 'noopener noreferrer'; }
      chip.textContent = s.name;
      const kind = document.createElement('small'); kind.textContent = s.kind;
      chip.append(kind);
      if (s.note) chip.title = s.note;
      li.append(chip); ul.append(li);
    }
    if (!(src[key] || []).length) { const li = document.createElement('li'); li.className = 'nw-none'; li.textContent = 'Not sent yet.'; ul.append(li); }
  }
}

const fmtDay = (d, opts) => new Date(d + 'T12:00:00').toLocaleDateString(undefined, opts);
const isoLocal = (t) => t.getFullYear() + '-' + String(t.getMonth() + 1).padStart(2, '0') + '-' + String(t.getDate()).padStart(2, '0');
function dayLabel(d) {
  const now = new Date(), y = new Date(now); y.setDate(now.getDate() - 1);
  const short = fmtDay(d, { day: 'numeric', month: 'short' });
  if (d === isoLocal(now)) return 'Today · ' + short;
  if (d === isoLocal(y)) return 'Yesterday · ' + short;
  return fmtDay(d, { weekday: 'short', day: 'numeric', month: 'short', ...(d.slice(0, 4) !== String(now.getFullYear()) ? { year: 'numeric' } : {}) });
}
function fillPicker() {
  const pick = el('pick');
  pick.replaceChildren(...(days.includes(current) || !current ? days : [current, ...days]).map((d) => {
    const o = document.createElement('option'); o.value = d; o.textContent = dayLabel(d); return o;
  }));
  pick.value = current;
}

function draw(day) {
  days = day.days || []; current = day.date || '';
  el('empty').hidden = !!day.found;
  document.querySelector('.nw-bar').hidden = !days.length;
  fillPicker();
  document.querySelector('.nw-cols').hidden = !day.found;
  el('when').textContent = current ? fmtDay(current, { weekday: 'long', day: 'numeric', month: 'long' }) : '';
  el('day').textContent = current ? fmtDay(current, { weekday: 'short', day: 'numeric', month: 'short' }) : '';
  const i = days.indexOf(current);
  el('older').disabled = i < 0 || i >= days.length - 1;
  el('newer').disabled = i <= 0;
  drawWatch(day.watch || []); drawNews(day.news || [], day.gap);
  el('foot').textContent = day.updated ? 'Updated ' + new Date(day.updated * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : '';
}

async function load(date, top = false) {
  try {
    const [day, src] = await Promise.all([get('api/day' + (date ? '?date=' + encodeURIComponent(date) : '')), get('api/sources')]);
    draw(day); drawSources(src); say('');
    if (top) document.querySelector('.wz-scroll').scrollTop = 0;
  } catch (error) { say(error.message, 'error'); }
}

el('older').onclick = () => { const i = days.indexOf(current); if (i >= 0 && i < days.length - 1) load(days[i + 1], true); };
el('newer').onclick = () => { const i = days.indexOf(current); if (i > 0) load(days[i - 1], true); };
el('pick').onchange = (e) => load(e.target.value, true);

if (window.WizardApp && WizardApp.version === 1) {
  WizardApp.ready({ name: 'news', version: '0.1.5' });
  // Back steps from an older day to the latest day, then leaves (the shell owns the root).
  WizardApp.back.register({ canGoBack: () => days.length > 0 && current !== days[0], back: () => { load(days[0], true); return true; } });
} else {
  say('Wizard system functions are unavailable. Open this through Wizard.', 'error');
}

load('');
document.addEventListener('visibilitychange', () => { if (!document.hidden && (!days.length || current === days[0])) load(''); });
