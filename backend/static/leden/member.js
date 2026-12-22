import { $, TYPE, addDays, allowance, api, confirmBox, date, day, dialog, euro, formBox, h, isoDay, logView, logout, per, post, progressView, put, run, theme, time, today } from './common.js'
const info = await api('/public/info')
if (info.me?.role !== 'MEMBER') location.href = info.me ? '/beheer' : '/login'
theme(info.studio)
const TABS = { home: 'Start', rooster: 'Rooster', training: 'Training', facturen: 'Shop', profiel: 'Profiel' }
let picked = today(), data = {}
const INV = { OPEN: ['Open', 'warn'], PENDING: ['In behandeling', ''], PAID: ['Betaald', 'ok'], FAILED: ['Mislukt', 'bad'], CREDITED: ['Verrekend', ''] }
const tag = ([t, c]) => h`<span class="tag ${c}">${t}</span>`

const views = {
  async home() {
    const o = data.o = await api('/my/overview')
    return h`<header><h1>Hoi ${o.profile.name.split(' ')[0]}</h1></header>
    <div class="credit"><div>${o.memberships.filter(m => m.club_credits < 0 || m.pt_credits < 0).map(m => h`<b>${allowance(m)}</b>`)}${o.credits.map(c => h`<b>${c.count} ${TYPE[c.type]}</b><span class="small">Eerste vervalt ${day(c.soonest)} om ${time(c.soonest)}</span>`)}
      ${!o.credits.length && !o.memberships.some(m => m.club_credits < 0 || m.pt_credits < 0) ? h`<b>Geen credits</b><span class="small">Koop een rittenkaart of abonnement in de shop.</span>` : ''}</div><button class="btn" data-act="qr">Check-in</button></div>
    <section class="card"><h2>Geboekte trainingen</h2><div class="list">${o.bookings.map(b => h`<div class="item"><div class="grow"><b>${b.name}</b><div class="small muted">${day(b.start_time)}, ${time(b.start_time)}${b.trainer && ` · ${b.trainer}`}</div>${!b.can_cancel ? h`<div class="small muted">Afmelden kon tot ${b.deadline_hours} uur vooraf</div>` : ''}</div>
      ${b.can_cancel ? h`<button class="btn small" data-act="cancel" data-id="${b.id}">Afmelden</button>` : ''}</div>`)}</div>${!o.bookings.length && h`<p class="empty">Nog niets gepland.</p><a class="btn main" href="#rooster">Bekijk het rooster</a>`}</section>
    <section class="card"><h2>Berichten</h2><div class="list">${o.messages.slice(0, 6).map(m => h`<div class="item"><div><b>${m.subject}</b> <span class="small muted">${date(m.created_at)}</span><div class="small">${m.body}</div></div></div>`)}</div>${!o.messages.length && h`<p class="empty">Geen berichten.</p>`}</section>`
  },
  async rooster() {
    const rows = await api('/my/sessions?start=' + (data.start ||= today())), list = rows.filter(s => isoDay(s.start_time) === picked)
    return h`<header><h1>Rooster</h1><div class="row"><button class="btn small" data-act="week" data-n="-7" ${data.start <= today() ? h`disabled` : ''}>Vorige</button><button class="btn small" data-act="week" data-n="7">Volgende</button></div></header>
    <div class="days">${[...Array(7)].map((_, i) => { const d = addDays(data.start, i), [wd, n] = day(d).split(' '); return h`<button data-act="pick" data-d="${d}" aria-pressed="${d === picked}" aria-label="${day(d)}"><span class="small">${wd}</span><b>${n}</b></button>` })}</div>
    ${list.map(s => h`<section class="card"><div class="row"><div class="grow bar" style="--c:${s.color}"><h3>${s.name}</h3><div class="small muted">${time(s.start_time)}–${time(s.end_time)}${s.trainer && ` · ${s.trainer}`}${s.location && ` · ${s.location}`}</div><div class="small">${s.booked >= s.capacity ? 'Vol' : `${s.capacity - s.booked} van ${s.capacity} plekken vrij`}</div></div>
      ${s.mine ? h`<span class="tag ok">Ingeschreven</span>` : s.booked < s.capacity ? h`<button class="btn main" data-act="book" data-id="${s.id}">Boeken</button>` : s.waitlisted ? h`<button class="btn small" data-act="leave" data-id="${s.id}">Van wachtlijst af</button>` : s.waitlist ? h`<button class="btn" data-act="wait" data-id="${s.id}">Wachtlijst</button>` : ''}</div>${s.note && h`<p class="small">${s.note}</p>`}</section>`)}
    ${!list.length && h`<p class="empty">Geen trainingen op deze dag.</p>`}`
  },
  async training() {
    const t = data.t = await api('/my/training')
    return h`<header><h1>Training</h1><div class="row"><button class="btn small" data-act="measure">Meting</button><button class="btn small main" data-act="log">Vrije training</button></div></header>
    ${t.plans.map(p => h`<section class="card"><div class="row between"><h2>${p.name}</h2><button class="btn small main" data-act="log" data-id="${p.id}">Loggen</button></div>${p.notes && h`<p class="muted">${p.notes}</p>`}<div class="list">${p.items.map(i => { const e = t.exercises.find(x => x.id === i.exercise_id); return h`<div class="item"><div class="grow"><b>${e?.name}</b>${i.note && h`<div class="small muted">${i.note}</div>`}${e?.video_url && h`<a class="small" href="${e.video_url}" target="_blank" rel="noopener">Bekijk uitleg</a>`}</div><span>${i.sets} × ${i.reps}${i.kg ? ` · ${i.kg} kg` : ''}</span></div>` })}</div></section>`)}
    ${!t.plans.length && h`<p class="empty">Je trainer heeft nog geen schema klaargezet.</p>`}
    <section class="card"><h2>Voortgang</h2>${progressView(t)}</section><section class="card"><h2>Logboek</h2><div class="list">${t.logs.slice(0, 15).map(l => logView(l, t))}</div></section>`
  },
  async facturen() {
    const s = data.s = await api('/my/shop')
    return h`<header><h1>Shop en facturen</h1></header><section class="card"><h2>Kies je training</h2><div class="list">${s.products.map(p => h`<div class="item"><div class="grow"><b>${p.name}</b><div class="small muted">${p.description || allowance(p)}</div><div class="small">${euro(p.price_cents)} ${p.kind === 'PACK' ? `· ${per(p)}` : per(p)}${p.min_term_months ? ` · minimaal ${p.min_term_months} mnd` : ''}</div></div><button class="btn small" data-act="buy" data-id="${p.id}">Kopen</button></div>`)}</div></section>
    <section class="card"><h2>Facturen</h2><div class="list">${s.invoices.map(i => h`<div class="item"><div class="grow"><a href="/factuur/${i.id}" target="_blank"><b>${i.number}</b></a> ${tag(INV[i.status])}<div class="small muted">${i.description}</div><div class="small">${euro(i.total_cents)} · ${date(i.invoice_date)}</div></div>${info.mollie && ['OPEN', 'FAILED'].includes(i.status) ? h`<button class="btn small main" data-act="pay" data-id="${i.id}">Betalen</button>` : ''}</div>`)}</div>
    ${!s.invoices.length && h`<p class="empty">Geen facturen.</p>`}${!info.mollie && s.invoices.some(i => ['OPEN', 'FAILED'].includes(i.status)) ? h`<p class="small muted">Betaal aan de balie${info.studio.iban ? ` of maak over naar ${info.studio.iban} met het factuurnummer` : ''}.</p>` : ''}</section>`
  },
  async profiel() {
    const o = data.o = await api('/my/overview'), p = o.profile
    return h`<header><h1>Profiel</h1><button class="btn small" data-act="logout">Uitloggen</button></header><section class="card"><div class="row between"><h2>${p.name}</h2><button class="btn small" data-act="profile">Wijzigen</button></div>
    <p>${p.email}<br>${p.phone}<br>${p.address} ${p.postcode} ${p.city}</p></section>
    <section class="card"><h2>Abonnement</h2><div class="list">${o.memberships.map(m => h`<div class="item"><div class="grow"><b>${m.product}</b> ${m.status === 'PAUSED' ? h`<span class="tag warn">Pauze${m.paused_until && ` tot ${date(m.paused_until)}`}</span>` : ''}<div class="small muted">${allowance(m)} · ${euro(m.price_cents)} ${per(m)}</div>${m.end_date && h`<div class="small">Loopt af op ${date(m.end_date)}</div>`}</div>${!m.end_date ? h`<button class="btn small bad" data-act="quit" data-id="${m.id}">Opzeggen</button>` : ''}</div>`)}</div>${!o.memberships.length && h`<p class="empty">Je hebt geen lopend abonnement.</p>`}</section>`
  },
}
const acts = {
  logout,
  qr: () => dialog(h`<h2>Check-in</h2><img class="qr" src="/api/my/qr.svg" alt="Je persoonlijke check-in-code"><p class="muted">Houd deze code voor de scanner bij de ingang.</p><div class="actions"><button class="btn" data-close>Sluiten</button></div>`),
  pick: b => { picked = b.d; show() },
  week: b => { picked = data.start = addDays(data.start, +b.n) < today() ? today() : addDays(data.start, +b.n); show() },
  book: async b => { await run(() => post(`/my/sessions/${b.id}/book`), 'Je bent ingeschreven'); show() },
  wait: async b => { await run(() => post(`/my/sessions/${b.id}/waitlist`), 'Je staat op de wachtlijst'); show() },
  leave: async b => { await run(() => api(`/my/sessions/${b.id}/waitlist`, { method: 'DELETE' }), 'Je staat niet meer op de wachtlijst'); show() },
  cancel: async b => { if (await confirmBox('Afmelden', 'Je plek komt vrij. Een gebruikt credit krijg je terug: 7 dagen geldig voor clubtraining, 14 dagen voor PT.', 'Afmelden')) { await run(() => post(`/my/bookings/${b.id}/cancel`), 'Je bent afgemeld'); show() } },
  pay: async b => { const r = await run(() => post(`/my/invoices/${b.id}/pay`)); if (r?.url) location.href = r.url },
  buy: async b => {
    const p = data.s.products.find(x => x.id === +b.id)
    const terms = p.kind === 'PACK' ? `Geldig tot ${p.validity_days} dagen na betaling.` : `Je gaat een abonnement aan van ${euro(p.price_cents)} ${per(p)}${p.min_term_months ? `, minimaal ${p.min_term_months} maanden` : ''}. Opzegtermijn: ${p.notice_months} maand(en).`
    if (!await confirmBox(`${p.name} bestellen`, `${terms} Je tegoed wordt actief zodra je betaling binnen is.`, 'Bestellen met betaalplicht')) return
    const r = await run(() => post('/my/buy', { product_id: p.id }), 'Bestelling geplaatst')
    if (r && info.mollie) await acts.pay(r); else show()
  },
  quit: async b => { const m = data.o.memberships.find(x => x.id === +b.id); if (await confirmBox('Abonnement opzeggen', `Je abonnement ${m.product} stopt dan op ${date(m.earliest_end)}. Tot die dag kun je blijven trainen.`, 'Opzeggen')) { await run(() => post(`/my/memberships/${m.id}/cancel`), 'Je opzegging is verwerkt'); show() } },
  profile: () => { const p = data.o.profile; formBox({ title: 'Gegevens wijzigen', fields: [['phone', 'Telefoon'], ['address', 'Adres'], ['postcode', 'Postcode'], ['city', 'Plaats'], ['emergency_contact', 'Contact bij nood']].map(([name, label]) => ({ name, label, value: p[name] })).concat({ name: 'marketing_opt_in', label: 'Ik ontvang graag nieuws en acties', type: 'checkbox', value: p.marketing_opt_in }), save: async v => { await api('/my/profile', { method: 'PATCH', body: v }); show() } }) },
  measure: () => formBox({ title: 'Meting toevoegen', fields: [{ name: 'date', label: 'Datum', type: 'date', value: today(), required: true }, { name: 'weight_kg', label: 'Gewicht (kg)', type: 'number', step: .1 }, { name: 'fat_pct', label: 'Vetpercentage', type: 'number', step: .1 }, { name: 'waist_cm', label: 'Taille (cm)', type: 'number', step: .1 }], save: async v => { await post('/my/measurements', v); show() } }),
  log: b => {
    const t = data.t, plan = t.plans.find(p => p.id === +b.id)
    const block = i => h`<fieldset class="card" data-ex="${i?.exercise_id}">${i ? h`<h3>${t.exercises.find(e => e.id === i.exercise_id)?.name}</h3>` : h`<select aria-label="Oefening">${t.exercises.map(e => h`<option value="${e.id}">${e.name}</option>`)}</select>`}
      ${[...Array(i?.sets || 3)].map((_, n) => h`<div class="setrow"><span class="small muted">Set ${n + 1}</span><input type="number" min="0" inputmode="numeric" aria-label="Herhalingen set ${n + 1}" placeholder="herh." value="${parseInt(i?.reps) || ''}"><input type="number" min="0" step="0.25" inputmode="decimal" aria-label="Kilo's set ${n + 1}" placeholder="kg" value="${i?.kg}"></div>`)}</fieldset>`
    const d = formBox({ title: plan ? plan.name : 'Vrije training', button: 'Training opslaan', extra: h`<div id="blocks">${plan ? plan.items.map(block) : block()}</div><button type="button" class="btn small" id="more">Oefening toevoegen</button>`,
      fields: [{ name: 'date', label: 'Datum', type: 'date', value: today(), required: true }, { name: 'note', label: 'Notitie' }],
      save: async (v, form) => {
        const entries = [...form.querySelectorAll('fieldset')].map(f => ({ exercise_id: +(f.dataset.ex || $('select', f).value), sets: [...f.querySelectorAll('.setrow')].map(r => [...r.querySelectorAll('input')].map(i => i.value)).filter(([r]) => r !== '').map(([reps, kg]) => ({ reps: +reps, kg: kg === '' ? null : +kg })) })).filter(e => e.sets.length)
        if (!entries.length) throw new Error('Vul minstens één set in.')
        await post('/my/training-logs', { ...v, plan_id: plan?.id ?? null, entries }); show()
      } })
    $('#more', d).onclick = () => $('#blocks', d).insertAdjacentHTML('beforeend', block())
  },
}
async function show() {
  const tab = TABS[location.hash.slice(1)] ? location.hash.slice(1) : 'home'
  const body = await run(views[tab])
  if (body) put('#root', h`<main class="app">${body}</main><nav class="tabs" aria-label="Menu">${Object.entries(TABS).map(([k, t]) => h`<a href="#${k}" ${k === tab ? h`aria-current="page"` : ''}>${t}</a>`)}</nav>`)
}
document.addEventListener('click', e => { const b = e.target.closest('[data-act]'); if (b) acts[b.dataset.act]?.(b.dataset) })
addEventListener('hashchange', () => { scrollTo(0, 0); show() })
show()
