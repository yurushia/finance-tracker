const $ = (s, el = document) => el.querySelector(s);
const main = $('#main'), nav = $('#nav'), dialog = $('#dialog'), tip = $('#tip');

// Every value put into a page goes through h`...`, which escapes it unless it is itself h`...`.
class Html { constructor(s) { this.s = s; } toString() { return this.s; } }
const safe = v => v instanceof Html ? v.s : Array.isArray(v) ? v.map(safe).join('') : v == null || v === false ? ''
  : String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const h = (parts, ...values) => new Html(parts.reduce((out, p, i) => out + safe(values[i - 1]) + p));

const PATHS = {
  food: 'M7 3v7M4 3v4a3 3 0 0 0 6 0V3M7 10v11M17 3c-2 0-3 3-3 6s1 4 3 4V3Zm0 10v8', cart: 'M3 4h2l2.5 11h10L20 7H6M9 20h.01M16 20h.01',
  bus: 'M5 16V6a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v10ZM5 11h14M8 16v3M16 16v3', bag: 'M5 8h14l1 12H4ZM9 8V7a3 3 0 0 1 6 0v1',
  film: 'M4 5h16v14H4ZM8 5v14M16 5v14M4 12h16', game: 'M7 8h10a4 4 0 0 1 4 5l-1 4a2 2 0 0 1-3.500.5L15 15H9l-1.500 2.500A2 2 0 0 1 4 17l-1-4a4 4 0 0 1 4-5ZM8 10.500v3M6.500 12h3M16 12h.01',
  bill: 'M6 3h12v18l-3-2-3 2-3-2-3 2ZM9 8h6M9 12h6', heart: 'M12 20S4 15 4 9a4 4 0 0 1 8-1 4 4 0 0 1 8 1c0 6-8 11-8 11Z', home: 'M4 11l8-7 8 7v9h-5v-6H9v6H4Z',
  plane: 'M3 13l18-9-6 17-3-7Z', gift: 'M4 10h16v10H4ZM12 10v10M4 10V7h16v3M12 7S8 7 8 5s4-1 4 2c0-3 4-4 4-2s-4 2-4 2', book: 'M5 4h13v16H7a2 2 0 0 1-2-2ZM5 18a2 2 0 0 1 2-2h11', dots: 'M6 12h.01M12 12h.01M18 12h.01',
  dash: 'M5 20V11M12 20V4M19 20v-6', list: 'M4 6h16M4 12h16M4 18h10', tag: 'M4 4h8l8 8-8 8-8-8ZM8 8h.01', mail: 'M3 6h18v12H3ZM3 7l9 6 9-6',
  gear: 'M4 7h9M17 7h3M15 5v4M4 17h3M11 17h9M9 15v4', sync: 'M20 11a8 8 0 0 0-14-4L4 9M4 4v5h5M4 13a8 8 0 0 0 14 4l2-2M20 20v-5h-5', plus: 'M12 5v14M5 12h14',
  left: 'M15 5l-7 7 7 7', right: 'M9 5l7 7-7 7', swap: 'M4 8h15l-4-4M20 16H5l4 4', in: 'M12 4v14M6 12l6 6 6-6', out: 'M14 4h6v16h-6M4 12h11M11 8l4 4-4 4',
};
const icon = name => h`<svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="${PATHS[name] || PATHS.dots}"/></svg>`;

const cash = (cents, currency = 'SGD') => {
  const n = (Math.abs(cents) / 100).toLocaleString('en-SG', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return (cents < 0 ? '−' : '') + (currency === 'SGD' ? 'S$' + n : `${currency} ${n.replace(/\.00$/, '')}`);
};
const day = (iso, options) => new Date(iso.slice(0, 10) + 'T12:00').toLocaleDateString('en-SG', options);
const monthName = (m, options = { month: 'long', year: 'numeric' }) => day(m + '-01', options);
const shift = (m, n) => { const [y, x] = m.split('-').map(Number), t = y * 12 + x - 1 + n; return `${Math.floor(t / 12)}-${String(t % 12 + 1).padStart(2, '0')}`; };
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const cents = text => Math.round(parseFloat(text) * 100);
const localNow = () => new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 16);
const thisMonth = () => localNow().slice(0, 7);

async function api(path, method = 'GET', body) {
  const files = body instanceof FormData;
  let reply;
  try {
    reply = await fetch('/api/' + path, { method, headers: { 'x-app': '1', ...(body && !files && { 'Content-Type': 'application/json' }) }, body: files ? body : body && JSON.stringify(body) });
  } catch { throw Error("Can't reach the server."); }
  const data = await reply.json().catch(() => ({}));
  if (reply.status === 401) { start(); throw Error('Sign in first.'); }
  if (!reply.ok) throw Error(typeof data.detail === 'string' ? data.detail : reply.status === 422 ? 'Something in the form isn’t valid.' : 'The server hit a problem.');
  return data;
}

let toastTimer;
function toast(text) {
  $('#toast').textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('#toast').textContent = '', 5000);
}
// Runs an action with its button disabled, and shows any problem.
async function act(button, work) {
  if (button) button.disabled = true;
  try { await work(); } catch (e) { toast(e.message); } finally { if (button) button.disabled = false; }
}
const on = (selector, event, run, el = main) => el.querySelectorAll(selector).forEach(x => x.addEventListener(event, e => run(x, e)));

function form(content, save) {
  dialog.innerHTML = h`<form>${content}</form>`;
  $('form', dialog).onsubmit = e => {
    e.preventDefault();
    act(e.submitter, async () => { await save(Object.fromEntries(new FormData(e.target)), e.target); dialog.close(); render(); });
  };
  on('.cancel', 'click', () => dialog.close(), dialog);
  dialog.showModal();
}
const removable = (run, question) => on('.danger', 'click', b => confirm(question) && act(b, async () => { await run(); dialog.close(); render(); }), dialog);

// --- Shared pieces ---

let me = {}, cats = [], month = thisMonth(), view = 'days';
const KINDS = { spend: 'Spending', refund: 'Refund', income: 'Money in', transfer: 'Between my accounts' };
const TYPES = { card_spend: 'Card payment', transfer_out: 'Payment or transfer out', transfer_in: 'Money received', refund: 'Refund', card_payment: 'Paying my card bill', own_transfer: 'Transfer to my own account', ignore: 'Not a payment' };
const option = (value, label, chosen) => h`<option value="${value}" ${chosen && 'selected'}>${label}</option>`;
const catOptions = (id, none = 'No category') => [option('', none, !id), ...cats.map(c => option(c.id, c.name, c.id === id))];

const monthPicker = () => h`<div class="row"><button class="icon" data-step="-1" aria-label="Previous month">${icon('left')}</button>
  <b aria-live="polite">${monthName(month)}</b><button class="icon" data-step="1" aria-label="Next month" ${month >= thisMonth() && 'disabled'}>${icon('right')}</button></div>`;
const bindMonth = () => on('[data-step]', 'click', b => { month = shift(month, +b.dataset.step); render(); });

function txRow(t, date) {
  const other = { transfer: 'swap', income: 'in' }[t.kind];
  const label = other ? KINDS[t.kind] : (t.category || 'No category') + (t.kind === 'refund' ? ' · Refund' : '')
    + (t.kind === 'spend' && t.months > 1 ? t.part ? ` · Split ${t.part} of ${t.months}` : ` · Split over ${t.months} months` : '');
  return h`<button class="tx" data-tx="${t.id}"><span class="badge ${!t.category && 'none'}">${icon(other || t.icon || 'dots')}</span>
    <span class="who"><b>${t.merchant}</b><span class="quiet small">${label}${t.currency !== 'SGD' && t.sgd && ` · ${cash(t.cents, t.currency)}`}${t.note && ' · ' + t.note}</span></span>
    <span class="right"><b class="num ${t.kind === 'transfer' && 'quiet'}">${t.kind === 'income' || t.kind === 'refund' ? '+' : ''}${t.estimated > 0 && '≈'}${t.sgd == null ? cash(t.cents, t.currency) : cash(t.sgd)}</b>
    <span class="small ${t.sgd == null ? 'bad' : 'quiet'}"><br>${t.sgd == null ? 'Needs S$ amount' : (date ? day(t.at, { day: 'numeric', month: 'short' }) + ', ' : '') + t.at.slice(11)}</span></span></button>`;
}
const bindTx = list => on('[data-tx]', 'click', b => editTx(list.find(t => t.id == b.dataset.tx)));

function editTx(t) {
  if (t) t = { ...t, at: t.whole_at, sgd: t.whole_sgd };  // a month's share of a split payment opens the whole payment
  const old = t || { merchant: '', at: localNow(), kind: 'spend', currency: 'SGD', note: '' };
  form(h`<h2>${t ? 'Edit transaction' : 'Add transaction'}</h2>
    <div class="fields">
      <label class="wide">Payee<input name="merchant" required maxlength="200" value="${old.merchant}"></label>
      <label>Amount<input name="cents" type="number" step="0.01" min="0.01" inputmode="decimal" required value="${t && (t.cents / 100).toFixed(2)}"></label>
      <label>Currency<input name="currency" required pattern="[A-Za-z]{3}" maxlength="3" value="${old.currency}"></label>
      <label class="wide" id="sgd">Amount in S$<input name="sgd" type="number" step="0.01" min="0.01" inputmode="decimal" value="${t?.sgd && t.currency !== 'SGD' && (t.sgd / 100).toFixed(2)}"><small>${t?.estimated ? "Estimated from that day’s rate. Enter the real figure from your statement if you like." : "Leave empty to estimate it from that day’s rate."}</small></label>
      <label>Date and time<input name="at" type="datetime-local" required value="${old.at.slice(0, 16)}"></label>
      <label>Counts as<select name="kind">${Object.entries(KINDS).map(([k, v]) => option(k, v, k === old.kind))}</select></label>
      <label class="wide cat">Category<select name="category_id">${catOptions(old.category_id, 'Choose automatically')}</select></label>
      <label class="wide check cat"><input type="checkbox" name="always">Always use this category for this payee</label>
      <label class="wide check split"><input type="checkbox" name="split" ${old.months > 1 && 'checked'}>Split payment</label>
      <label class="wide" id="months">Number of months<input name="months" type="number" step="1" min="2" max="60" inputmode="numeric" required value="${old.months > 1 && old.months}"><small></small></label>
      <label class="wide">Note<input name="note" maxlength="500" value="${old.note}"></label>
    </div>
    ${t?.email_id && h`<details><summary>Original email</summary><pre>Loading…</pre></details>`}
    <footer>${t && h`<button type="button" class="danger plain">Delete</button>`}<button type="button" class="cancel">Cancel</button><button class="main">Save</button></footer>`,
  f => api('transactions' + (t ? '/' + t.id : ''), t ? 'PUT' : 'POST', {
    ...f, currency: f.currency.toUpperCase(), cents: cents(f.cents), sgd: f.sgd ? cents(f.sgd) : null,
    category_id: ['spend', 'refund'].includes(f.kind) && f.category_id ? +f.category_id : null, always: !!f.always,
    split: undefined, months: +f.months || 1 }));
  const f = $('form', dialog);
  (f.oninput = () => {
    $('#sgd').hidden = f.currency.value.toUpperCase() === 'SGD';
    f.querySelectorAll('.cat').forEach(x => x.hidden = !['spend', 'refund'].includes(f.kind.value));
    const spend = f.kind.value === 'spend', split = spend && f.split.checked, n = +f.months.value;
    $('.split', f).hidden = !spend;
    $('#months').hidden = f.months.disabled = !split;  // the browser doesn't check a disabled box
    const whole = cents((f.currency.value.toUpperCase() === 'SGD' ? f.cents : f.sgd).value), start = f.at.value.slice(0, 7);
    $('#months small').textContent = f.months.validity.valid && start ? `Counts as ${whole > 0 ? cash(Math.round(whole / n)) : 'an equal share'} a month, ${monthName(start)} to ${monthName(shift(start, n - 1))}.`
      : 'The full amount is shared equally between the months, starting with the one you paid in.';
  })();
  if (t) removable(() => api('transactions/' + t.id, 'DELETE'), 'Delete this transaction? This can’t be undone.');
  on('details', 'toggle', async d => { if (d.open) $('pre', d).textContent = await api('emails/' + t.email_id).then(e => e.text, e => e.message); }, dialog);
}

const syncButton = () => h`<button data-sync>${icon('sync')}Sync now</button>`;
async function watchSync() {
  const button = $('[data-sync]');
  for (let seen = false; button.isConnected; await new Promise(r => setTimeout(r, 1000))) {
    const r = await api('sync').catch(() => null);
    if (!r || !button.isConnected) continue;
    button.disabled = r.running;
    if (!r.running) {
      if (!seen) return;
      toast(r.error || `Synced. ${plural(r.added, 'new email')}${r.review ? `, ${r.review} with a new layout. Teach the app on the Emails page` : ''}.`);
      return render();
    }
    seen = true;
    button.innerHTML = h`${icon('sync')}${r.total ? r.done < r.total ? `Syncing ${r.done} of ${r.total}` : 'Reading emails' : 'Syncing'}`;
  }
}
const bindSync = () => {
  watchSync();  // a sync may already be running
  on('[data-sync]', 'click', b => act(b, async () => { await api('sync', 'POST'); watchSync(); }));
  on('[data-scan]', 'click', scanPast);
};

function scanPast() {
  const ago = months => { const d = new Date(); d.setMonth(d.getMonth() - months); return d.toLocaleDateString('en-CA'); }, today = ago(0);
  form(h`<h2>Scan past emails</h2><p class="quiet small">Finds bank emails from these dates that aren’t here yet. Ones you already have are skipped.</p>
    <label>How far back<select name="back">${[[1, 'Last month'], [3, 'Last 3 months'], [6, 'Last 6 months'], [12, 'Last year'], ['', 'Choose dates']].map(([v, label]) => option(v, label))}</select></label>
    <div class="fields"><label>From<input name="first" type="date" required max="${today}" value="${ago(1)}"></label><label>To<input name="last" type="date" required max="${today}" value="${today}"></label></div>
    <p class="quiet small">Emails are fetched in small batches so Gmail doesn’t block the app. You can leave this page while it runs.</p>
    <footer><button type="button" class="cancel">Cancel</button><button class="main">Scan</button></footer>`,
  async f => { await api('sync', 'POST', { first: f.first, last: f.last }); toast('Scanning past emails.'); });
  const f = $('form', dialog);
  f.back.onchange = () => { if (f.back.value) { f.first.value = ago(+f.back.value); f.last.value = today; } };
  f.first.oninput = f.last.oninput = () => f.back.value = '';
}

// --- Dashboard ---

function chart(d) {
  const daily = view === 'days';
  const data = daily ? d.days.map(x => ({ key: x.date, name: day(x.date, { weekday: 'short', day: 'numeric', month: 'short' }), cents: x.cents, label: +x.date.slice(8) === 1 || x.date.slice(8) % 5 === 0 ? +x.date.slice(8) : '' }))
    : d.months.map(x => ({ key: x.month, name: monthName(x.month), cents: x.cents, label: monthName(x.month, { month: 'short' }) }));
  const typical = daily ? d.per_day : d.per_month;
  const top = Math.max(...data.map(x => x.cents), typical || 0, 1000);
  const unit = 10 ** Math.floor(Math.log10(top / 4)), step = [1, 2, 2.5, 5, 10].find(n => n * unit * 4 >= top) * unit, max = step * 4;
  const short = c => 'S$' + (c >= 1e6 ? +(c / 1e5).toFixed(1) + 'k' : (+(c / 100).toFixed(1)).toLocaleString('en-SG'));
  return h`<div class="chart">${[0, 1, 2, 3, 4].map(n => h`<div class="grid" style="bottom:${n * 25}%"><span>${short(n * step)}</span></div>`)}
    <div class="bars">${data.map(x => h`<button data-key="${x.key}" data-tip="${x.name}" data-cash="${cash(x.cents)}" aria-label="${x.name}: ${cash(x.cents)}"><i style="height:${Math.max(0, x.cents) / max * 100}%"></i><em>${x.label}</em></button>`)}</div>
    ${typical > 0 && h`<div class="avg" style="bottom:${typical / max * 100}%"><span>${daily ? 'Median' : 'Average'} ${cash(typical)}</span></div>`}</div>
    <details><summary>Show as a table</summary><table><tr><th>${daily ? 'Day' : 'Month'}</th><th>Spent</th></tr>${data.map(x => h`<tr><td>${x.name}</td><td class="num">${cash(x.cents)}</td></tr>`)}</table></details>`;
}

async function dashboard() {
  const d = await api('dashboard?month=' + month);
  const now = month === d.today.slice(0, 7), diff = d.spent - d.before, before = monthName(shift(month, -1), { month: 'long' });
  const most = Math.max(...d.categories.map(c => c.cents), 1);
  return [h`<header class="top"><h1>Dashboard</h1>${monthPicker()}${syncButton()}</header>
    ${d.review > 0 && h`<a class="notice" href="#emails">${icon('mail')}<span>${plural(d.review, 'email')} with a layout the app doesn’t know yet</span><b>Teach it</b></a>`}
    ${d.no_rate > 0 && h`<a class="notice" href="#transactions?all">${icon('swap')}<span>${plural(d.no_rate, 'foreign payment')} left out of your totals, because no exchange rate was found</span><b>Fix</b></a>`}
    <section class="summary">
      <div class="card hero"><span class="quiet">Spent in ${monthName(month)}</span><strong>${cash(d.spent)}</strong>
        <span class="quiet">${d.before ? `${cash(Math.abs(diff))} ${diff > 0 ? 'more' : 'less'} than ${now ? 'the same point in ' : ''}${before}` : `Nothing recorded in ${before} to compare with`}</span></div>
      <div class="card tile"><span class="quiet small">Median per day</span><strong>${cash(d.per_day)}</strong><span class="quiet small">${now ? 'This month so far' : 'Over the month'}</span></div>
      <div class="card tile"><span class="quiet small">Average per month</span><strong>${d.per_month == null ? '–' : cash(d.per_month)}</strong><span class="quiet small">${d.full_months ? `Last ${plural(d.full_months, 'full month')}` : 'After your first full month'}</span></div>
      <div class="card tile"><span class="quiet small">${now ? 'Spent today' : 'Money in'}</span><strong>${cash(now ? d.spent_today : d.income)}</strong><span class="quiet small">${now ? day(d.today, { weekday: 'long', day: 'numeric', month: 'short' }) : 'From other people'}</span></div>
      <div class="card tile"><span class="quiet small">Between my accounts</span><strong>${cash(d.moved)}</strong><span class="quiet small">Not counted as spending</span></div>
    </section>
    <section class="card"><header><h2>Spending over time</h2><div class="seg">${[['days', 'Daily'], ['months', 'Monthly']].map(([k, v]) => h`<button data-view="${k}" aria-pressed="${k === view}">${v}</button>`)}</div></header>${chart(d)}</section>
    <div class="two">
      <section class="card"><header><h2>By category</h2></header>${d.categories.length ? h`<div class="cats">${d.categories.map(c => h`<a href="#transactions?category=${c.id ?? 'none'}"><span class="badge ${!c.id && 'none'}">${icon(c.icon || 'dots')}</span>
        <span>${c.name || 'No category'} <span class="quiet small">${plural(c.payments, 'payment')}</span></span><b class="num">${cash(c.cents)}</b><span class="bar"><i style="width:${Math.max(0, c.cents) / most * 100}%"></i></span></a>`)}</div>` : h`<p class="empty">No spending this month.</p>`}</section>
      <div class="stack" style="gap:20px">
        <section class="card"><header><h2>Recent</h2><a href="#transactions">See all</a></header>${d.recent.length ? d.recent.map(t => txRow(t, true)) : h`<p class="empty">Nothing yet.</p>`}</section>
        ${d.merchants.length > 0 && h`<section class="card"><header><h2>Top payees</h2></header><table><tr><th>Payee</th><th>Payments</th><th>Spent</th></tr>${d.merchants.map(m => h`<tr><td>${m.merchant}</td><td>${m.payments}</td><td class="num">${cash(m.cents)}</td></tr>`)}</table></section>`}
      </div></div>`, () => {
    bindMonth(); bindSync(); bindTx(d.recent);
    on('[data-view]', 'click', b => { view = b.dataset.view; render(); });
    on('.bars button', 'click', b => { if (view === 'months') { month = b.dataset.key; view = 'days'; render(); } else location.hash = 'transactions?day=' + b.dataset.key; });
    const show = b => { const r = $('i', b).getBoundingClientRect(); tip.innerHTML = h`<b>${b.dataset.cash}</b>${b.dataset.tip}`; tip.hidden = false;
      tip.style.left = Math.min(innerWidth - tip.offsetWidth / 2 - 8, Math.max(tip.offsetWidth / 2 + 8, r.x + r.width / 2)) + 'px'; tip.style.top = r.y + 'px'; };
    for (const e of ['pointerenter', 'focus']) on('.bars button', e, show);
    for (const e of ['pointerleave', 'blur']) on('.bars button', e, () => tip.hidden = true);
  }];
}

// --- Transactions ---

const filters = { q: '', category: '', kind: '', all: false };
async function transactions(params) {
  if ([...params].length) {
    Object.assign(filters, { q: '', category: params.get('category') || '', kind: '', all: params.has('all') });
    if (params.has('day')) month = params.get('day').slice(0, 7);
  }
  const load = () => api('transactions?' + new URLSearchParams({ ...(!filters.all && { month }), q: filters.q, category: filters.category, kind: filters.kind }));
  const list = rows => {
    const days = Object.groupBy(rows, t => t.at.slice(0, 10));
    return rows.length ? Object.entries(days).map(([d, ts]) => h`<div class="dayhead" id="d${d}"><span>${day(d, { weekday: 'long', day: 'numeric', month: 'long', ...(filters.all && { year: 'numeric' }) })}</span>
      <span class="num">${cash(ts.reduce((n, t) => n + (t.kind === 'spend' ? t.sgd : t.kind === 'refund' ? -t.sgd : 0), 0))}</span></div>${ts.map(t => txRow(t))}`) : h`<p class="empty">No transactions match.</p>`;
  };
  const rows = await load();
  return [h`<header class="top"><h1>Transactions</h1>${!filters.all && monthPicker()}<button data-all>${filters.all ? 'One month' : 'All time'}</button><a class="button" href="/api/export.csv">Export CSV</a><button class="main" data-add>${icon('plus')}Add</button></header>
    <div class="filters"><input type="search" name="q" placeholder="Search payee or note" aria-label="Search payee or note" value="${filters.q}">
      <select name="category" aria-label="Category">${option('', 'All categories')}${option('none', 'No category', filters.category === 'none')}${cats.map(c => option(c.id, c.name, filters.category == c.id))}</select>
      <select name="kind" aria-label="Kind">${option('', 'All kinds')}${Object.entries(KINDS).map(([k, v]) => option(k, v, filters.kind === k))}</select></div>
    <section class="card" id="list">${list(rows)}</section>`, () => {
    bindMonth(); bindTx(rows);
    on('[data-add]', 'click', () => editTx());
    on('[data-all]', 'click', () => { filters.all = !filters.all; render(); });
    let asked = 0;
    on('.filters > *', 'input', async x => {
      filters[x.name] = x.value;
      const mine = ++asked, found = await load().catch(e => (toast(e.message), null));
      if (found && mine === asked) { $('#list').innerHTML = h`${list(found)}`; bindTx(found); }
    });
    if (params.has('day')) document.getElementById('d' + params.get('day'))?.scrollIntoView();
  }];
}

// --- Categories ---

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const dayText = d => ({ '01234': 'Weekdays', '56': 'Weekends', '0123456': 'Every day' })[d] || [...d].map(n => DAYS[n]).join(', ');
const CAT_ICONS = ['food', 'cart', 'bus', 'bag', 'film', 'game', 'bill', 'heart', 'home', 'plane', 'gift', 'book', 'out', 'dots'];

async function watchSort() {
  const button = $('[data-sort]'), status = $('#sorting');
  for (let seen = false; button?.isConnected; await new Promise(r => setTimeout(r, 1000))) {
    const r = await api('payees/sort').catch(() => null);
    if (!r || !button.isConnected) continue;
    button.disabled = r.running;
    if (!r.running) {
      if (!seen) return;
      toast(r.error ? 'AI sorting had a problem. The reason is above the list.' : 'AI sorting finished.');
      return render();
    }
    seen = true;
    status.hidden = false;
    status.innerHTML = h`<progress max="${r.total || 1}" value="${r.done}" aria-label="AI sorting"></progress>${r.total ? `Checked ${r.done} of ${plural(r.total, 'payee')}.` : 'Starting.'} You can leave this page while it runs.`;
  }
}

// "mostly around 12:10" if more than half the payments are within an hour of it
function usualTime(payments) {
  if (payments.length === 1) return `${day(payments[0].at, { weekday: 'short' })} ${payments[0].at.slice(11, 16)}`;
  const mins = payments.map(p => +p.at.slice(11, 13) * 60 + +p.at.slice(14, 16)).sort((a, b) => a - b), middle = mins[mins.length >> 1];
  return mins.filter(m => Math.abs(m - middle) <= 60).length * 2 > mins.length ? `mostly around ${String(Math.floor(middle / 60)).padStart(2, '0')}:${String(middle % 60).padStart(2, '0')}` : 'different times';
}

// Rows all have the same height, so after each pick the next payee's buttons land under the mouse.
function bindChecks(waiting) {
  const box = $('#checks'), name = id => cats.find(c => c.id === id).name, SHOWN = 10;
  if (!box) return;
  box.innerHTML = h`<div class="said"><span class="small" role="status">${plural(waiting.length, 'payee')} to check</span><button data-undo hidden>Undo</button></div><div class="rows"></div><p class="quiet small after"></p><div class="info" id="info" hidden></div>`;
  const rows = $('.rows', box), info = $('.info', box), undo = $('[data-undo]', box);
  let busy = false, last, open, touch = false;
  const make = p => {
    const t = document.createElement('template');
    t.innerHTML = h`<div class="pick"><button class="who" aria-expanded="false" aria-controls="info"><b>${p.name}</b><span class="quiet small">${plural(p.count, 'payment')} · ${cash(p.sgd)} · ${usualTime(p.payments)}</span></button>
      <div class="guesses">${p.guesses.map((id, i) => h`<button data-id="${id}" title="${name(id)}"><small>${i + 1}</small><span>${name(id)}</span></button>`)}<button data-more>More…</button></div></div>`;
    const row = t.content.firstChild;
    row.payee = p;
    return row;
  };
  const fill = () => {
    while (rows.children.length < Math.min(SHOWN, waiting.length)) rows.append(make(waiting[rows.children.length]));
    $('.after', box).textContent = waiting.length > SHOWN ? `${waiting.length - SHOWN} more after these.` : waiting.length ? '' : 'Every payee has a category.';
  };
  const hide = () => { open?.firstElementChild.setAttribute('aria-expanded', 'false'); open = null; info.hidden = true; };
  const show = row => {
    hide();
    if (!row) return;
    const p = open = row;
    row.firstElementChild.setAttribute('aria-expanded', 'true');
    info.innerHTML = h`<b>${p.payee.name}</b><span class="quiet small">${p.payee.how}</span><table>${p.payee.payments.map(t => h`<tr><td>${day(t.at, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })}, ${t.at.slice(11, 16)}${t.merchant !== p.payee.name && h`<br><span class="quiet">${t.merchant}</span>`}${t.note && h`<br><span class="quiet">${t.note}</span>`}</td><td class="num">${t.kind === 'refund' && 'Refund '}${cash(t.cents, t.currency)}${t.currency !== 'SGD' && t.sgd && ` (${cash(t.sgd)})`}</td></tr>`)}</table>${p.payee.count > p.payee.payments.length && h`<span class="quiet small">and ${p.payee.count - p.payee.payments.length} earlier</span>`}`;
    info.style.top = row.offsetTop + row.offsetHeight - 4 + 'px';
    info.hidden = false;
  };
  const choose = async (row, id) => {
    if (busy) return;
    busy = true;  // until the next row has settled, so a double click can't sort that one too
    const p = row.payee;
    try {
      await api('payees', 'PUT', { store: p.store, category_id: id });
      const place = open === row && !touch ? [...rows.children].indexOf(row) : -1;
      hide();
      waiting.splice(waiting.indexOf(p), 1);
      last = p;
      undo.hidden = false;
      $('.said span', box).textContent = `${p.name} is now ${name(id)}. ${waiting.length || 'None'} left.`;
      row.classList.add('gone');
      await new Promise(done => setTimeout(done, 260));
      row.remove();
      fill();
      if (place >= 0) show(rows.children[place]);
    } catch (e) { toast(e.message); } finally { busy = false; }
  };
  undo.onclick = () => busy || act(undo, async () => {
    await api('payees', 'PUT', { store: last.store, category_id: last.guess, undo: true });
    waiting.unshift(last);
    hide();
    rows.prepend(make(last));
    if (rows.children.length > SHOWN) rows.lastElementChild.remove();
    fill();
    undo.hidden = true;
    $('.said span', box).textContent = `${last.name} is back. ${waiting.length} left.`;
  });
  rows.addEventListener('pointerdown', e => touch = e.pointerType !== 'mouse');
  rows.addEventListener('pointerover', e => { const row = e.target.closest('.pick'); if (e.pointerType === 'mouse' && row !== open && !busy) { touch = false; show(row); } });
  rows.addEventListener('pointerleave', e => e.pointerType === 'mouse' && hide());
  rows.addEventListener('click', e => {
    const button = e.target.closest('button'), row = button?.closest('.pick');
    if (!row) return;
    if (button.dataset.id) choose(row, +button.dataset.id);
    else if (button.classList.contains('who')) { if (touch || !e.detail) open === row ? hide() : show(row); }
    else if (!busy) {
      hide();
      dialog.innerHTML = h`<form><h2>${row.payee.name}</h2><div class="all">${cats.map(c => h`<button type="button" data-id="${c.id}">${c.name}</button>`)}</div><footer><button type="button" class="cancel">Cancel</button></footer></form>`;
      on('.cancel', 'click', () => dialog.close(), dialog);
      on('[data-id]', 'click', b => { dialog.close(); choose(row, +b.dataset.id); }, dialog);
      dialog.showModal();
    }
  });
  fill();
}

async function categories() {
  const [{ rules }, check] = await Promise.all([api('categories'), api('payees')]), cat = id => cats.find(c => c.id === id);
  const ruleRow = r => h`<div class="item"><span class="badge">${icon(cat(r.category_id).icon)}</span><span class="who"><b class="wrap">${r.words || `${dayText(r.days)}, ${r.start} to ${r.stop}${r.low || r.high ? `, ${r.high ? `${cash(r.low)} to ${cash(r.high)}` : `from ${cash(r.low)}`}` : ''}`}</b><span class="quiet small">goes to ${cat(r.category_id).name}</span></span><button data-rule="${r.id}">Edit</button></div>`;
  const words = rules.filter(r => r.words), times = rules.filter(r => !r.words);
  return [h`<header class="top"><h1>Categories</h1><button data-cat="0">${icon('plus')}Category</button><button class="main" data-rule="0">${icon('plus')}Rule</button></header>
    ${(check.payees.length > 0 || check.has_ai) && h`<section class="card"><header><h2>Payees to check</h2>${check.has_ai && h`<button data-sort>Sort with AI</button>`}</header>
      <p class="quiet small">${check.payees.length ? h`The likeliest categories, best guess first. Pick one and all of that payee’s payments follow, future ones too. Hover over or tap a name to see its payments. If one is your own account, add it in <a href="#settings">Settings</a> instead.${check.has_ai && check.payees.some(p => !p.asked) && ' Some haven’t had guesses from AI yet, so they show your most used categories. Press Sort with AI to get them.'}` : 'Every payee has a category.'}${!check.has_ai && ' With an AI key in Settings, AI can sort the ones it recognises.'}</p>${check.has_ai && check.error && h`<p class="small bad">The last AI sort didn’t finish: ${check.error} Press Sort with AI to carry on.</p>`}<p id="sorting" class="small" role="status" hidden></p>
      ${check.payees.length > 0 && h`<div id="checks"></div>`}</section>`}
    <div class="two"><section class="card"><header><h2>Your categories</h2></header>${cats.map(c => h`<div class="item"><span class="badge">${icon(c.icon)}</span><span class="who"><b>${c.name}</b></span><button data-cat="${c.id}">Edit</button></div>`)}</section>
    <div class="stack" style="gap:20px"><section class="card stack"><h2>By time</h2><p class="quiet small">Used when no payee rule or habit matches, so a Grab ride at dinner time still counts as transport.</p><div>${times.length ? times.map(ruleRow) : h`<p class="quiet">No time rules.</p>`}</div></section>
    <section class="card stack"><h2>By payee</h2><p class="quiet small">Matches whole words in the payee’s name. If no name matches, a store follows the category most of its payments have. A category you set on a transaction yourself always wins.</p><div>${words.map(ruleRow)}</div></section></div></div>`, () => {
    bindChecks(check.payees);
    on('[data-sort]', 'click', b => confirm('Send your unsorted payees to AI? It gets their names and a few amounts and times, but no account numbers or notes.') && act(b, async () => { await api('payees/sort', 'POST'); watchSort(); }));
    watchSort();  // a sort may already be running
    on('[data-cat]', 'click', b => {
      const c = cat(+b.dataset.cat) || { id: 0, name: '', icon: 'dots' };
      form(h`<h2>${c.id ? 'Edit' : 'Add'} category</h2><label>Name<input name="name" required maxlength="40" value="${c.name}"></label>
        <label>Icon<select name="icon">${CAT_ICONS.map(i => option(i, { cart: 'Trolley', film: 'Film', dots: 'Dots', game: 'Controller', bag: 'Shopping bag', out: 'Arrow' }[i] || i[0].toUpperCase() + i.slice(1), i === c.icon))}</select></label>
        <footer>${c.id > 0 && h`<button type="button" class="danger plain">Delete</button>`}<button type="button" class="cancel">Cancel</button><button class="main">Save</button></footer>`, f => api('categories/' + c.id, 'PUT', f));
      if (c.id) removable(() => api('categories/' + c.id, 'DELETE'), `Delete ${c.name} and its rules? Its transactions stay, but lose this category.`);
    });
    on('[data-rule]', 'click', b => {
      const r = rules.find(r => r.id == b.dataset.rule) || { id: 0, words: '', days: '01234', start: '', stop: '' }, timed = r.id && !r.words;
      form(h`<h2>${r.id ? 'Edit' : 'Add'} rule</h2><label>Go by<select name="by">${option('words', 'Payee')}${option('time', 'Day and time', timed)}</select></label>
        <label data-by="words">Payee words<textarea name="words" rows="3" maxlength="1000">${r.words}</textarea><small>Separate them with commas.</small></label>
        <div data-by="time" class="stack"><div class="days">${DAYS.map((d, i) => h`<label><input type="checkbox" name="day${i}" ${r.days.includes(i) && 'checked'}><span>${d}</span></label>`)}</div>
          <div class="fields"><label>From<input type="time" name="start" value="${r.start}"></label><label>To<input type="time" name="stop" value="${r.stop}"></label>
          <label>Lowest S$<input name="low" type="number" step="0.01" min="0" inputmode="decimal" value="${r.low ? r.low / 100 : ''}"></label><label>Highest S$<input name="high" type="number" step="0.01" min="0" inputmode="decimal" value="${r.high ? r.high / 100 : ''}"></label></div><small class="quiet">Leave the amounts empty for no limit.</small></div>
        <label>Category<select name="category_id" required>${cats.map(c => option(c.id, c.name, c.id === r.category_id))}</select></label>
        <footer>${r.id > 0 && h`<button type="button" class="danger plain">Delete</button>`}<button type="button" class="cancel">Cancel</button><button class="main">Save</button></footer>`,
      f => api('rules/' + r.id, 'PUT', { category_id: +f.category_id, words: f.by === 'words' ? f.words : '', start: f.start, stop: f.stop, low: cents(f.low) || 0, high: cents(f.high) || 0, days: f.by === 'time' ? DAYS.map((_, i) => f['day' + i] ? i : '').join('') : '' }));
      const f = $('form', dialog);
      (f.oninput = () => f.querySelectorAll('[data-by]').forEach(x => x.hidden = x.dataset.by !== f.by.value))();
      if (r.id) removable(() => api('rules/' + r.id, 'DELETE'), 'Delete this rule?');
    });
  }];
}

// --- Emails ---

async function emails() {
  const d = await api('emails'), read = Object.values(d.how).reduce((a, b) => a + b, 0);
  const layouts = [...Map.groupBy(d.review, e => e.layout).values()];
  const skipped = d.templates.filter(t => t.type === 'ignore');
  const known = t => h`<div class="item"><span class="who"><b>${t.subject}</b><span class="quiet small">${t.sender} · ${t.type === 'ignore' ? (t.active ? 'skipped ' + plural(t.seen, 'email') : 'skipped by AI') : `${TYPES[t.type]} · ${t.active ? 'read ' + plural(t.seen, 'email') : 'still learning'}`}</span></span><button data-forget="${t.id}">Remove</button></div>`;
  return [h`<header class="top"><h1>Emails</h1><button data-scan>Scan past emails</button>${syncButton()}</header>
    <section class="card"><header><h2>New layouts</h2>${d.has_ai && layouts.length > 1 && h`<button data-retry>Teach all with AI</button>`}</header>${layouts.length > 0 && h`<p class="quiet small">The app doesn’t know how to read these yet. Teach it one, and it reads the others like it by itself. Dismiss anything that isn’t a payment.</p>`}
      ${layouts.length ? layouts.map(([e, ...more]) => h`<div class="item"><span class="badge">${icon('mail')}</span><span class="who"><b>${e.subject}</b><span class="quiet small">${day(e.received, { day: 'numeric', month: 'short' })} · ${e.sender}${more.length > 0 && ` · ${more.length} more like it`}${e.reason !== 'New layout' && ` · ${e.reason}`}</span></span><button data-dismiss="${[e, ...more].map(x => x.id).join()}">Dismiss</button><button class="main" data-email="${e.id}">Teach</button></div>`)
      : h`<p class="empty">Nothing to teach. Every email has been read.</p>`}</section>
    <div class="two"><section class="card stack"><h2>Import emails</h2><label class="drop">${icon('mail')}Drop .eml files here, or choose them<small>Importing the same email twice is safe.</small><input type="file" accept=".eml,message/rfc822" multiple></label></section>
    <section class="card stack"><h2>How emails were read</h2><table><tr><th>Method</th><th>Emails</th></tr>${[['template', 'Template, no AI used'], ['ai', 'AI'], ['you', 'Taught by you']].map(([k, v]) => h`<tr><td>${v}</td><td class="num">${d.how[k] || 0}</td></tr>`)}<tr><td>Total</td><td class="num">${read}</td></tr></table></section></div>
    <section class="card stack"><h2>Known layouts</h2><p class="quiet small">Emails with these layouts are read without AI. A layout learned from AI is only used once a second email agrees with it.</p>
      <div>${d.templates.filter(t => t.type !== 'ignore').map(known)}</div>
      ${skipped.length > 0 && h`<details><summary>Not payments, skipped (${skipped.length})</summary><div>${skipped.map(known)}</div></details>`}</section>`, () => {
    bindSync();
    on('[data-email]', 'click', b => review(d.review.find(e => e.id == b.dataset.email), d.has_ai));
    on('[data-dismiss]', 'click', b => { const ids = b.dataset.dismiss.split(',').map(Number); confirm(`Dismiss ${plural(ids.length, 'email')}? Do this only if no payment is in ${ids.length > 1 ? 'them' : 'it'}.`) && act(b, async () => { await api('emails/dismiss', 'POST', { ids }); toast('Dismissed.'); render(); }); });
    on('[data-retry]', 'click', b => confirm(`Send ${plural(d.review.length, 'email')} to AI and save the results without checking each one?`) && act(b, async () => { const r = await api('emails/retry', 'POST'); toast(r.review ? `${plural(r.review, 'email')} still to teach.` : 'All read.'); render(); }));
    on('[data-forget]', 'click', b => confirm('Remove this layout? Emails like it will wait for you to teach the app again.') && act(b, async () => { await api('templates/' + b.dataset.forget, 'DELETE'); render(); }));
    const send = files => files.length && act(null, async () => {
      const body = new FormData();
      for (const f of files) body.append('files', f);
      toast('Importing…');
      const r = await api('import', 'POST', body);
      toast(`${plural(r.added, 'new email')}${r.known ? `, ${r.known} already here` : ''}${r.review ? `. ${r.review} with a new layout` : ''}.`);
      await render();
      const now = await api('emails'), fresh = now.review.find(e => !d.review.some(old => old.id === e.id));
      if (fresh) review(fresh, now.has_ai);
    });
    on('.drop input', 'change', x => send(x.files));
    on('.drop', 'dragover', (x, e) => { e.preventDefault(); x.classList.add('over'); });
    on('.drop', 'dragleave', x => x.classList.remove('over'));
    on('.drop', 'drop', (x, e) => { e.preventDefault(); x.classList.remove('over'); send(e.dataTransfer.files); });
  }];
}

function review(e, hasAi) {
  let extra = {};  // what AI noticed that the form doesn't show
  const guess = e.text.match(/(?:S\$|SGD|\$)\s*(\d[\d,]*\.\d\d)/)?.[1].replaceAll(',', '');
  form(h`<h2>${e.subject}</h2><p class="quiet small">${e.sender}</p><pre>${e.text}</pre>
    <div class="teach"><button type="button" class="ai" ${!hasAi && 'disabled'}>Fill in with AI</button><small>${hasAi ? 'Sends this one email to Anthropic. Check the answer, then save.' : 'Add an AI key in Settings to use this, or fill it in yourself.'}</small></div>
    <label>What is it?<select name="type">${Object.entries(TYPES).map(([k, v]) => option(k, v))}</select></label>
    <div class="fields pay"><label class="wide">Payee<input name="merchant" maxlength="200"><small>Copy it exactly as the email shows it, so the app can learn this layout.</small></label>
      <label>Amount<input name="cents" type="number" step="0.01" min="0.01" inputmode="decimal" value="${guess}"></label><label>Currency<input name="currency" pattern="[A-Za-z]{3}" maxlength="3" value="SGD"></label>
      <label class="wide" id="sgd">Amount in S$<input name="sgd" type="number" step="0.01" min="0.01" inputmode="decimal"><small>Only if the email says it. Otherwise it’s estimated from that day’s rate.</small></label>
      <label class="wide">Date and time<input name="at" type="datetime-local" value="${e.received.slice(0, 16)}"><small>Filled in from when the email arrived. Match it to the time in the email if they differ.</small></label></div>
    <label class="check skip"><input type="checkbox" name="every">Skip every email like this one</label>
    <footer><button type="button" class="cancel">Cancel</button><button class="main">Save and learn</button></footer>`,
  async f => {
    const skip = f.type === 'ignore';
    const r = await api(`emails/${e.id}/answer`, 'POST', skip ? { type: 'ignore', every: !!f.every } : { ...extra, type: f.type, merchant: f.merchant, cents: cents(f.cents) || 0, currency: f.currency.toUpperCase(), sgd: f.sgd && f.currency.toUpperCase() !== 'SGD' ? cents(f.sgd) : null, at: f.at || null });
    toast(r.learned ? `Saved, and learned this layout.${r.others ? ` It read ${plural(r.others, 'more email')} too.` : ''}` : skip ? 'Skipped.' : 'Saved. This layout couldn’t be learned, so the next one may need you too.');
  });
  const f = $('form', dialog);
  (f.oninput = () => { const skip = f.type.value === 'ignore'; $('.pay', f).hidden = skip; $('.skip', f).hidden = !skip; $('#sgd').hidden = f.currency.value.toUpperCase() === 'SGD'; })();
  on('.ai', 'click', b => act(b, async () => {
    b.textContent = 'Reading…';
    try {
      const r = await api(`emails/${e.id}/suggest`, 'POST');
      f.type.value = r.type;
      if (r.type !== 'ignore') {
        f.merchant.value = r.merchant; f.cents.value = r.cents / 100; f.currency.value = r.currency; f.sgd.value = r.sgd ? r.sgd / 100 : ''; f.at.value = r.at.slice(0, 16);
        extra = { account: r.account, category: r.category };
      }
      f.oninput();
      $('small', b.parentElement).textContent = r.type === 'ignore' ? 'AI says this isn’t a payment. Save to skip this email.' : 'Filled in. Check it against the email, then save.';
    } finally { b.textContent = 'Fill in with AI'; }
  }), dialog);
}

// --- Settings ---

async function settings() {
  const s = await api('settings');
  return [h`<header class="top"><h1>Settings</h1>${me.login && h`<button data-logout>${icon('out')}Sign out</button>`}</header>
    <form class="stack" style="gap:20px"><div class="two">
      <section class="card stack"><h2>Gmail</h2><p class="small ${s.sync_error ? 'bad' : 'quiet'}">${s.sync_error || (s.last_sync ? `Last checked ${day(s.last_sync, { day: 'numeric', month: 'short' })} at ${s.last_sync.slice(11, 16)}.` : s.has_gmail ? 'Connected. The first check is on its way.' : 'Not connected yet.')}${s.has_gmail && ` Next check ${day(s.next_sync, { day: 'numeric', month: 'short' })} at ${s.next_sync.slice(11, 16)}.`}${s.scan && ` The scan from ${s.scan.replace(' ', ' to ')} carries on at the next sync.`}</p>
        <label>Gmail address<input name="gmail_user" type="email" autocomplete="off" value="${s.gmail_user}"></label>
        <label>App password<input name="gmail_password" type="password" autocomplete="new-password" placeholder="${s.has_gmail ? 'Saved. Leave empty to keep it.' : ''}"><small>Not your normal password. <a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noopener">Create one at Google</a>, which needs 2-Step Verification. Mail is only read, never changed.</small></label>
        <label>Read emails from<input name="senders" value="${s.senders}"><small>Bank addresses or domains, separated by commas.</small></label>
        <label>First sync goes back to<input name="since" type="date" required value="${s.since}"><small>For older emails later, use Scan past emails on the Emails page.</small></label>
        <div class="fields"><label class="wide">Check for new emails<select name="sync_every">${[[15, 'Every 15 minutes'], [30, 'Every 30 minutes'], [60, 'Every hour'], [120, 'Every 2 hours'], [180, 'Every 3 hours'], [360, 'Every 6 hours'], [1440, 'Once a day']].map(([v, label]) => option(v, label, v === s.sync_every))}</select></label>
          <label>From<input name="sync_from" type="time" required value="${s.sync_from}"></label><label>Until<input name="sync_to" type="time" required value="${s.sync_to}"></label></div>
        ${s.has_gmail && h`<div><button type="button" class="danger" data-forget="gmail_password">Disconnect Gmail</button></div>`}</section>
      <div class="stack" style="gap:20px"><section class="card stack"><h2>AI for unusual emails</h2><p class="quiet small">Reads emails with a layout the app doesn’t know, using ${s.ai_model} from Anthropic. This month: ${plural(s.ai_calls, 'email')}, about US$${s.ai_cost.toFixed(4)}.</p>
        <label>Anthropic API key<input name="ai_key" type="password" autocomplete="new-password" placeholder="${s.has_ai ? 'Saved. Leave empty to keep it.' : ''}"><small>Optional. Without it, you fill in new layouts yourself.</small></label>
        <label class="check"><input type="checkbox" name="ai_auto" ${s.ai_auto && 'checked'}>Learn new layouts with AI without asking me</label>
        <label class="check"><input type="checkbox" name="ai_sort" ${s.ai_sort && 'checked'}>Sort new payees into categories with AI after each sync</label>
        ${s.has_ai && h`<div><button type="button" class="danger" data-forget="ai_key">Remove key</button></div>`}</section>
      <section class="card stack"><h2>My own accounts</h2><p class="quiet small">Accounts your banks email you about are recognised automatically. Transfers to them don’t count as spending.</p>
        <label>Others that are mine<span class="add"><input id="own" maxlength="100" enterkeyhint="done" autocomplete="off"><button type="button" data-own>Add</button></span><small>Type the last digits, or how the payee’s name starts, and press Enter. It’s saved right away.</small></label><div class="chips" id="chips"></div></section></div></div>
      <div><button class="main">Save settings</button></div></form>`, () => {
    let own = s.own.split(',').map(x => x.trim()).filter(Boolean);
    const box = $('#own');
    const showOwn = () => {
      $('#chips').innerHTML = h`${own.map(x => h`<span class="chip">${x}<button type="button" data-remove="${x}" aria-label="Remove ${x}">×</button></span>`)}`;
      on('[data-remove]', 'click', b => act(b, async () => { await saveOwn(own.filter(x => x !== b.dataset.remove)); box.focus(); }));
    };
    const saveOwn = async list => { await api('settings/own', 'PUT', { own: list }); own = list; showOwn(); toast('Saved. Your payments are updated.'); };
    const addOwn = async () => {
      const list = [...own];
      for (const x of box.value.split(',').map(x => x.trim())) if (x && !list.some(y => y.toLowerCase() === x.toLowerCase())) list.push(x);
      if (list.length > own.length) await saveOwn(list);
      box.value = '';
    };
    showOwn();
    box.onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); act($('[data-own]'), addOwn); } };
    on('[data-own]', 'click', b => act(b, addOwn));
    const often = $('[name=sync_every]'), until = $('[name=sync_to]').parentElement;
    (often.onchange = () => until.hidden = often.value === '1440')();
    $('form', main).onsubmit = e => { e.preventDefault(); act(e.submitter, async () => { await addOwn(); await api('settings', 'PUT', Object.fromEntries(new FormData(e.target))); toast('Saved.'); render(); }); };
    on('[data-forget]', 'click', b => confirm('Remove it from this app?') && act(b, async () => { await api('settings/' + b.dataset.forget, 'DELETE'); render(); }));
    on('[data-logout]', 'click', b => act(b, async () => { await api('logout', 'POST'); start(); }));
  }];
}

// --- Navigation ---

const PAGES = { dashboard: [dashboard, 'dash', 'Dashboard'], transactions: [transactions, 'list', 'Transactions'], categories: [categories, 'tag', 'Categories'], emails: [emails, 'mail', 'Emails'], settings: [settings, 'gear', 'Settings'] };
let turn = 0;

async function render() {
  const mine = ++turn, [name, query] = location.hash.slice(1).split('?'), page = PAGES[name] ? name : 'dashboard';
  tip.hidden = true;
  try {
    cats = (await api('categories')).categories;
    const [content, bind] = await PAGES[page][0](new URLSearchParams(query));
    const waiting = (await api('sync')).review;
    if (mine !== turn) return;
    nav.hidden = false;
    nav.innerHTML = h`<div class="brand"><img src="icon.svg" alt="">Finance Tracker</div>${Object.entries(PAGES).map(([k, [, i, label]]) => h`<a href="#${k}" ${k === page && new Html('aria-current="page"')}>${icon(i)}${label}${k === 'emails' && waiting > 0 && h`<span class="count" aria-label="${waiting} to review">${waiting}</span>`}</a>`)}`;
    main.innerHTML = h`${me.demo && h`<p class="demo">Sample data. None of these payments are real.</p>`}${content}`;
    document.title = PAGES[page][2] + ' · Finance Tracker';
    bind();
    if (query) history.replaceState(null, '', '#' + page);  // the filters are applied now, so changing them shouldn't snap back
  } catch (e) {
    if (mine !== turn || nav.hidden && $('.login')) return;
    main.innerHTML = h`<div class="empty"><p>${e.message}</p><button>Try again</button></div>`;
    $('button', main).onclick = render;
  }
}

async function start() {
  turn++;
  me = await api('me').catch(e => ({ error: e.message }));
  if (me.signed_in) return render();
  nav.hidden = true;
  main.innerHTML = me.error ? h`<div class="empty"><p>${me.error}</p><button>Try again</button></div>` : h`<section class="card login"><form><h1>${me.new ? 'Choose a password' : 'Sign in'}</h1>
    ${me.new && h`<p class="quiet">It protects your payment history on this server. There’s no reset by email, so keep it safe.</p>`}
    <label>Password<input name="password" type="password" required minlength="${me.new ? 8 : 1}" autocomplete="${me.new ? 'new' : 'current'}-password" autofocus></label><button class="main">${me.new ? 'Continue' : 'Sign in'}</button></form></section>`;
  if (me.error) return $('button', main).onclick = () => location.reload();
  $('form', main).onsubmit = e => { e.preventDefault(); act(e.submitter, async () => { await api('login', 'POST', { password: e.target.password.value }); start(); }); };
}

addEventListener('hashchange', () => { if (!nav.hidden) { scrollTo(0, 0); render(); main.focus({ preventScroll: true }); } });
start();
