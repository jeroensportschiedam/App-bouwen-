// Nagebootste server voor de demo: zelfde API als app/server.py, maar met gegevens in de browser.
// Vereenvoudigd; de echte regels staan in app/services.py.
const KEY = 'ledenbeheer-demo-1', HOUR = 36e5, DAY = 24 * HOUR
let db
const nowIso = () => new Date().toISOString().slice(0, 19) + 'Z'
const plus = (iso, ms) => new Date(+new Date(iso) + ms).toISOString().slice(0, 19) + 'Z'
const toUtc = (d, t = '00:00') => { // Nederlandse tijd naar UTC
  const guess = new Date(`${d}T${t}:00Z`), p = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/Amsterdam', dateStyle: 'short', timeStyle: 'medium' }).formatToParts(guess).map(x => [x.type, x.value]))
  return plus(guess.toISOString(), guess - Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second))
}
const addMonths = (d, n) => { const [y, m, dd] = d.split('-').map(Number), last = new Date(Date.UTC(y, m - 1 + n + 1, 0)); return new Date(Date.UTC(last.getUTCFullYear(), last.getUTCMonth(), Math.min(dd, last.getUTCDate()))).toISOString().slice(0, 10) }
const nl = d => d.split('-').reverse().join('-')
const fail = (msg, status = 409) => { throw Object.assign(new Error(msg), { status }) }
const add = (t, row) => { row = { id: ++db.seq, ...row }; db[t].push(row); return row }
const get = (t, id) => db[t].find(x => x.id === +id) || fail('Dit onderdeel bestaat niet (meer).', 404)
const nameOf = (t, id) => db[t].find(x => x.id === id)?.name ?? null
const message = (customer_id, subject, body) => add('messages', { customer_id, kind: 'demo', subject, body, created_at: nowIso(), status: 'APP_ONLY' })
const OPEN = ['OPEN', 'PENDING', 'FAILED'], TAKEN = ['BOOKED', 'COMPLETED', 'NO_SHOW']

// --- abonnementen en facturen
const prod = ms => get('products', ms.product_id)
const period = (ms, n) => prod(ms).interval === 'FOUR_WEEKS' ? addDays(ms.anchor_date, 28 * n) : addMonths(ms.anchor_date, n)
const nextBilling = ms => { if (ms.status === 'ENDED' || (ms.status === 'PAUSED' && ms.pause_billing)) return null; const d = period(ms, ms.period_no); return ms.end_date && d >= ms.end_date ? null : d }
const earliestEnd = ms => [addMonths(ms.start_date, prod(ms).min_term_months), addMonths(today(), prod(ms).notice_months)].sort()[1]
const grant = (customer_id, session_type, n, expires_at, membership_id = null) => { for (let i = 0; i < n; i++) add('credits', { customer_id, session_type, status: 'VALID', source: 'GRANT', expires_at, membership_id }) }
const invoice = (customer_id, description, total_cents, vat_rate, extra = {}, day = today()) => {
  const y = day.slice(0, 4), n = Math.max(0, ...db.invoices.filter(i => i.number.startsWith(y)).map(i => +i.number.slice(5))) + 1
  return add('invoices', { number: `${y}-${String(n).padStart(5, '0')}`, customer_id, description, total_cents, vat_rate, invoice_date: day, due_date: addDays(day, db.settings.payment_days), status: 'OPEN', method: null, paid_at: null, error: null, membership_id: null, product_id: null, credit_for_id: null, deliver: false, ...extra })
}
function billPeriod(ms, withInvoice = true, day = today()) {
  if (ms.next_product_id) {
    const n = get('products', ms.next_product_id)
    if (n.interval !== prod(ms).interval) { ms.anchor_date = period(ms, ms.period_no); ms.period_no = 0 }
    ms.product_id = n.id; ms.price_cents = n.price_cents; ms.next_product_id = null
  }
  const p = prod(ms), a = period(ms, ms.period_no), b = period(ms, ms.period_no + 1), until = ms.end_date && ms.end_date < b ? ms.end_date : b
  if (withInvoice && ms.price_cents) invoice(ms.customer_id, `${p.name} (${nl(a)} t/m ${nl(addDays(b, -1))})`, ms.price_cents, p.vat_rate, { membership_id: ms.id, product_id: p.id }, day)
  if (ms.status === 'ACTIVE' && until > today()) { grant(ms.customer_id, 'CLUB', Math.max(p.club_credits, 0), toUtc(until), ms.id); grant(ms.customer_id, 'PT', Math.max(p.pt_credits, 0), toUtc(until), ms.id) }
  ms.period_no++
}
const billDue = (ms, seed) => { let d; while ((d = nextBilling(ms)) && d <= today()) billPeriod(ms, true, seed ? d : today()) }
const activate = id => { get('members', id).status = 'ACTIVE' }
function startMembership(customer_id, product_id, start, first, price, paid, seed) {
  const p = get('products', product_id); first ||= start
  if (first < start) fail('De eerste factuurdatum kan niet vóór de startdatum liggen.')
  if (!seed && first < addDays(today(), -31)) fail('De eerste factuurdatum mag niet meer dan een maand terug liggen; anders ontstaan er achterstallige facturen.')
  const ms = add('memberships', { customer_id, product_id: p.id, next_product_id: null, status: 'ACTIVE', price_cents: price ?? p.price_cents, start_date: start, end_date: null, anchor_date: first, period_no: 0, paused_until: null, pause_billing: true, cancelled_on: null, cancel_reason: null })
  activate(customer_id)
  if (paid) { paid.membership_id = ms.id; billPeriod(ms, false) }
  billDue(ms, seed); return ms
}
function pay(i, method) {
  if (i.status === 'PAID' || i.status === 'CREDITED') fail('Deze factuur is al afgehandeld.')
  Object.assign(i, { status: 'PAID', method, paid_at: nowIso(), error: null })
  if (i.deliver) {
    i.deliver = false; activate(i.customer_id); const p = get('products', i.product_id)
    p.kind === 'PACK' ? grantPack(i.customer_id, p) : startMembership(i.customer_id, p.id, today(), null, null, i)
  }
}
const grantPack = (cid, p) => { const e = toUtc(addDays(today(), p.validity_days + 1)); grant(cid, 'CLUB', p.club_credits, e); grant(cid, 'PT', p.pt_credits, e) }
const running = cid => db.memberships.filter(x => x.customer_id === cid && x.status !== 'ENDED' && (!x.end_date || x.end_date > today()))
function daily() {
  for (const ms of db.memberships) if (ms.status !== 'ENDED') {
    if (ms.status === 'PAUSED' && ms.paused_until && ms.paused_until <= today()) resume(ms, ms.paused_until)
    billDue(ms)
    if (ms.end_date && ms.end_date <= today()) { ms.status = 'ENDED'; if (!running(ms.customer_id).length) get('members', ms.customer_id).status = 'INACTIVE' }
  }
  for (const s of db.series) genSeries(s)
}
const resume = (ms, on) => { const due = period(ms, ms.period_no); ms.status = 'ACTIVE'; ms.paused_until = null; if (ms.pause_billing && due < on) { ms.anchor_date = on; ms.period_no = 0 } }

// --- rooster
function makeSession(b, series_id = null) {
  const a = get('activities', b.activity_id)
  if (a.session_type === 'PT' && !b.trainer_id) fail('Kies een trainer voor een PT-tijdslot.')
  return add('sessions', { activity_id: a.id, session_type: a.session_type, start_time: b.start, end_time: plus(b.start, (b.duration_min || a.duration_min) * 6e4), capacity: b.capacity || a.capacity, trainer_id: b.trainer_id, location_id: b.location_id, note: b.note || null, series_id, min_participants: a.min_participants, cancelled: false })
}
function genSeries(s, from) {
  const end = [addDays(today(), 56), s.end_date || '9999'].sort()[0]
  for (let d = from || (s.until && s.until >= today() ? addDays(s.until, 1) : s.start_date > today() ? s.start_date : today()); d <= end; d = addDays(d, 1))
    if ((new Date(d + 'T12:00Z').getUTCDay() + 6) % 7 === s.weekday) makeSession({ ...s, start: toUtc(d, s.time), note: null }, s.id)
  s.until = end
}
const booked = id => db.bookings.filter(b => b.session_id === id && TAKEN.includes(b.status)).length
const waiting = id => db.waitlist.filter(w => w.session_id === id)
const sessionOut = s => { const a = get('activities', s.activity_id); return { ...s, name: a.name, color: a.color, description: a.description, trainer: nameOf('staff', s.trainer_id), location: nameOf('locations', s.location_id), booked: booked(s.id), waiting: waiting(s.id).length } }
const between = (a, b) => db.sessions.filter(s => { const d = isoDay(s.start_time); return d >= a && d <= b }).sort((x, y) => x.start_time < y.start_time ? -1 : 1)
const deadline = s => s.session_type === 'CLUB' ? 12 : 24
const validCredits = cid => db.credits.filter(c => c.customer_id === cid && c.status === 'VALID' && c.expires_at > nowIso()).sort((a, b) => a.expires_at < b.expires_at ? -1 : 1)
const sName = s => nameOf('activities', s.activity_id), when = s => `${day(s.start_time)} om ${time(s.start_time)}`
function book(cid, sid, byStaff, quiet) {
  const s = get('sessions', sid), ms = running(cid), d = isoDay(s.start_time)
  if (s.cancelled) fail('Deze les is geannuleerd.')
  if ((byStaff ? s.end_time : s.start_time) <= nowIso()) fail('Deze les is al begonnen.')
  if (db.bookings.some(b => b.session_id === s.id && b.customer_id === cid && ['BOOKED', 'COMPLETED'].includes(b.status))) fail('Er is al een boeking voor deze les.')
  if (booked(s.id) >= s.capacity) fail('Deze les zit vol.')
  const free = ms.some(m => m.status === 'ACTIVE' && prod(m)[s.session_type === 'CLUB' ? 'club_credits' : 'pt_credits'] === -1 && m.start_date <= d && (!m.end_date || d < m.end_date))
  let credit = null
  if (!free) {
    const paused = ms.filter(m => m.status === 'PAUSED').map(m => m.id)
    credit = validCredits(cid).find(c => c.session_type === s.session_type && !paused.includes(c.membership_id))
    if (!credit) fail(paused.length ? 'Het abonnement is gepauzeerd. Hervat het om weer te kunnen boeken.' : `Er is geen geldig credit voor ${s.session_type === 'CLUB' ? 'clubtraining' : 'personal training'}. Koop een rittenkaart of abonnement in de shop.`)
    credit.status = 'USED'
  }
  db.waitlist = db.waitlist.filter(w => !(w.session_id === s.id && w.customer_id === cid))
  add('bookings', { session_id: s.id, customer_id: cid, credit_id: credit?.id ?? null, status: 'BOOKED', booked_at: nowIso() })
  if (!quiet) message(cid, `Je bent ingeschreven: ${sName(s)}`, `Je plek voor ${sName(s)} op ${when(s)} is bevestigd.`)
}
function unbook(b, refund, byMember) {
  const s = get('sessions', b.session_id), c = b.credit_id && db.credits.find(x => x.id === b.credit_id)
  b.status = refund ? 'CANCELLED_ON_TIME' : 'CANCELLED_NO_REFUND'
  if (refund && c) { const min = plus(nowIso(), (byMember && s.session_type === 'CLUB' ? 7 : 14) * DAY); add('credits', { ...c, id: ++db.seq, status: 'VALID', source: 'REFUND', expires_at: byMember || c.expires_at < min ? min : c.expires_at }) }
}
function promote(s) {
  if (s.cancelled || s.start_time <= nowIso()) return
  const list = waiting(s.id), late = new Date(s.start_time) - Date.now() < deadline(s) * HOUR
  if (booked(s.id) >= s.capacity) return
  for (const w of list) {
    if (late) { message(w.customer_id, `Plek vrij: ${sName(s)}`, `Er is een plek vrij op ${when(s)}. Wie het eerst boekt, heeft de plek. Afmelden kan niet meer.`); continue }
    if (booked(s.id) >= s.capacity) break
    try { book(w.customer_id, s.id, false, true); message(w.customer_id, `Je hebt een plek: ${sName(s)}`, `Er kwam een plek vrij. Je bent nu ingeschreven voor ${when(s)}.`) } catch { /* geen credit: volgende */ }
  }
}
function cancelSession(s) {
  if (s.cancelled) fail('Deze les is al geannuleerd.')
  s.cancelled = true
  for (const b of db.bookings.filter(b => b.session_id === s.id && b.status === 'BOOKED')) { unbook(b, true); message(b.customer_id, `Les geannuleerd: ${sName(s)}`, `Helaas gaat ${sName(s)} op ${when(s)} niet door. Je credit is niet verbruikt.`) }
  db.waitlist = db.waitlist.filter(w => w.session_id !== s.id)
}

// --- weergave
const msOut = ms => { const p = prod(ms); return { ...ms, product: p.name, interval: p.interval, club_credits: p.club_credits, pt_credits: p.pt_credits, next_product: ms.next_product_id && nameOf('products', ms.next_product_id), next_billing: nextBilling(ms), earliest_end: earliestEnd(ms) } }
const invOut = i => ({ ...i, customer_name: nameOf('members', i.customer_id), overdue: i.status === 'OPEN' && i.due_date < today() })
const bookOut = b => { const s = get('sessions', b.session_id); return { ...b, customer: nameOf('members', b.customer_id), name: sName(s), start_time: s.start_time, trainer: nameOf('staff', s.trainer_id) } }
const mine = (t, cid) => db[t].filter(x => x.customer_id === cid)
const training = cid => ({ plans: mine('plans', cid).reverse(), logs: mine('logs', cid).map(l => ({ ...l, plan: nameOf('plans', l.plan_id) })).sort((a, b) => b.date < a.date ? -1 : 1), measurements: mine('measurements', cid).sort((a, b) => a.date < b.date ? -1 : 1), exercises: byName('exercises') })
const byName = t => [...db[t]].sort((a, b) => a.name.localeCompare(b.name, 'nl'))
const lastVisit = cid => [...mine('checkins', cid).filter(c => c.allowed).map(c => c.at), ...mine('bookings', cid).filter(b => b.status === 'COMPLETED').map(b => get('sessions', b.session_id).start_time)].sort().at(-1) || null
const atRisk = () => [...new Set(db.memberships.filter(x => x.status === 'ACTIVE' && (lastVisit(x.customer_id) || toUtc(x.start_date)) < plus(nowIso(), -db.settings.inactive_days * DAY)).map(x => x.customer_id))].map(id => ({ id, name: nameOf('members', id), last_visit: lastVisit(id) })).sort((a, b) => (a.last_visit || '') < (b.last_visit || '') ? -1 : 1)
const mrr = () => Math.round(db.memberships.filter(x => x.status !== 'ENDED' && x.start_date <= today() && !(x.status === 'PAUSED' && x.pause_billing)).reduce((a, x) => a + x.price_cents * (prod(x).interval === 'FOUR_WEEKS' ? 13 / 12 : 1), 0))
const unpaid = () => db.invoices.filter(i => OPEN.includes(i.status))
const sum = l => l.reduce((a, i) => a + i.total_cents, 0)
function reportsOut() {
  const month = today().slice(0, 7), months = [...Array(12)].map((_, i) => addMonths(month + '-01', i - 11)), since = plus(nowIso(), -30 * DAY)
  const past = db.sessions.filter(s => s.start_time >= since && s.start_time <= nowIso() && !s.cancelled), ids = new Set(past.map(s => s.id)), run = db.memberships.filter(x => x.status !== 'ENDED' && x.start_date <= today())
  const att = st => db.bookings.filter(b => ids.has(b.session_id) && b.status === st).length, trials = db.members.filter(c => c.source === 'Proefles website')
  return { active_members: new Set(run.map(x => x.customer_id)).size, paused: run.filter(x => x.status === 'PAUSED').length, new_memberships: db.memberships.filter(x => x.start_date.startsWith(month) && x.start_date <= today()).length, cancellations: db.memberships.filter(x => x.cancelled_on?.startsWith(month)).length,
    mrr_cents: mrr(), unpaid_cents: sum(unpaid()), failed_count: unpaid().filter(i => i.status === 'FAILED').length, revenue: months.map(m => ({ month: m, cents: sum(db.invoices.filter(i => i.status === 'PAID' && isoDay(i.paid_at).startsWith(m.slice(0, 7)))) })),
    activities: byName('activities').map(a => { const l = past.filter(s => s.activity_id === a.id); return { name: a.name, sessions: l.length, booked: l.reduce((n, s) => n + booked(s.id), 0), capacity: l.reduce((n, s) => n + s.capacity, 0) } }).filter(a => a.sessions),
    present: att('COMPLETED'), no_show: att('NO_SHOW'), checkins_30d: db.checkins.filter(c => c.at >= since && c.allowed).length, trials: trials.length, trials_converted: trials.filter(c => mine('memberships', c.id).length).length, at_risk: atRisk() }
}
const ME = 1, emailFree = (e, id) => { if (e && db.members.some(c => c.id !== +id && c.email?.toLowerCase() === e.toLowerCase())) fail('Er bestaat al een lid met dit e-mailadres.') }
const inviteOut = () => ({ link: 'https://jouw-adres.example/login#token=dit-is-een-voorbeeld', sent: false })
const targets = b => db.members.filter(c => (b.segment === 'risk' ? atRisk().some(r => r.id === c.id) : c.status === { active: 'ACTIVE', leads: 'LEAD', inactive: 'INACTIVE' }[b.segment]) && (!b.marketing || c.marketing_opt_in) && (!b.tag || (c.tags || '').toLowerCase().split(',').map(t => t.trim()).includes(b.tag.toLowerCase())))

const R = []
const on = (route, fn) => { const [m, p] = route.split(' '); R.push([m, new RegExp('^' + p.replace(/:id/g, '(\\d+)') + '$'), fn]) }
on('GET /public/info', () => ({ studio: db.settings, me: { role: current === 'member' ? 'MEMBER' : 'OWNER', email: 'demo@example.test', name: current === 'member' ? nameOf('members', ME) : 'Eva Eigenaar' }, mollie: true, smtp: false, url: 'https://jouw-adres.example' }))
on('POST /public/logout', () => ({}))
on('GET /public/sessions', (_, b, q) => { const a = q.get('start') || today(); return between(a, addDays(a, 6)).filter(s => !s.cancelled && s.start_time > nowIso()).map(s => ({ ...sessionOut(s), free: Math.max(s.capacity - booked(s.id), 0), trial: get('activities', s.activity_id).trial_allowed })) })
on('POST /public/trial', (_, b) => {
  if (db.members.some(c => c.email?.toLowerCase() === b.email.toLowerCase())) fail('Met dit e-mailadres kunnen we geen proefles boeken. Log in of neem contact op.')
  const s = get('sessions', b.session_id); if (booked(s.id) >= s.capacity) fail('Deze les zit vol. Kies een ander moment.')
  const c = add('members', { ...blank, name: b.name, email: b.email, phone: b.phone, marketing_opt_in: b.marketing_opt_in, status: 'LEAD', source: 'Proefles website', customer_since: today() }); grant(c.id, s.session_type, 1, s.end_time); book(c.id, s.id); return {} })
const blank = { name: '', email: null, phone: null, birth_date: null, address: null, postcode: null, city: null, emergency_contact: null, notes: null, tags: null, source: null, marketing_opt_in: false, mandate: false }

on('GET /admin/dashboard', () => ({ today: between(today(), today()).filter(s => !s.cancelled).map(sessionOut), leads: db.members.filter(c => c.status === 'LEAD').reverse().slice(0, 8), at_risk: atRisk().slice(0, 8), active_members: db.members.filter(c => c.status === 'ACTIVE').length, checkins_today: db.checkins.filter(c => c.allowed && isoDay(c.at) === today()).length, mrr_cents: mrr(), unpaid_cents: sum(unpaid()), failed_count: unpaid().filter(i => i.status === 'FAILED').length }))
on('GET /admin/members', (_, b, q) => { const s = (q.get('q') || '').toLowerCase(), st = q.get('status'); return byName('members').filter(c => (st ? c.status === st : c.status !== 'ARCHIVED') && (!s || [c.name, c.email, c.phone, c.tags].some(v => v?.toLowerCase().includes(s)))).map(c => ({ ...c, memberships: mine('memberships', c.id).filter(x => x.status !== 'ENDED').map(x => prod(x).name + (x.status === 'PAUSED' ? ' (pauze)' : '')).join(', '), last_visit: lastVisit(c.id) })) })
on('POST /admin/members', (_, b) => { emailFree(b.email); return { id: add('members', { ...blank, ...b, customer_since: b.customer_since || today() }).id } })
on('GET /admin/members/:id', id => { const c = get('members', id); return { member: c, login: c.login || null, memberships: mine('memberships', c.id).reverse().map(msOut), credits: validCredits(c.id), bookings: mine('bookings', c.id).map(bookOut).sort((a, b) => a.start_time < b.start_time ? 1 : -1).slice(0, 50), checkins: mine('checkins', c.id).reverse(), messages: mine('messages', c.id).reverse().slice(0, 20), training: training(c.id), invoices: mine('invoices', c.id).reverse().map(invOut) } })
on('PATCH /admin/members/:id', (id, b) => { const c = get('members', id); if (b.status === 'ARCHIVED' && running(c.id).length) fail('Beëindig eerst het lopende abonnement.'); emailFree(b.email, id); Object.assign(c, b); return {} })
on('POST /admin/members/:id/invite', id => { const c = get('members', id); if (!c.email) fail('Vul eerst een e-mailadres in.'); c.login ||= 'uitgenodigd'; return inviteOut() })
on('POST /admin/members/:id/credits', (id, b) => { if (b.expires < today()) fail('Kies een vervaldatum in de toekomst.'); grant(+id, b.session_type, b.amount, toUtc(addDays(b.expires, 1))); return {} })
on('DELETE /admin/credits/:id', id => { get('credits', id).status = 'EXPIRED'; return {} })
on('POST /admin/members/:id/memberships', (id, b) => msOut(startMembership(+id, b.product_id, b.start, b.first_billing, b.price_cents)))
on('POST /admin/members/:id/sell', (id, b) => { const p = get('products', b.product_id); grantPack(+id, p); activate(+id); return invOut(invoice(+id, p.name, p.price_cents, p.vat_rate, { product_id: p.id })) })
on('POST /admin/members/:id/anonymize', id => { const c = get('members', id); if (running(c.id).length) fail('Beëindig eerst het lopende abonnement.'); if (mine('bookings', c.id).some(b => b.status === 'BOOKED' && get('sessions', b.session_id).start_time > nowIso())) fail('Annuleer eerst de komende boekingen.'); for (const t of ['logs', 'measurements', 'messages', 'checkins', 'plans', 'waitlist']) db[t] = db[t].filter(x => x.customer_id !== c.id); Object.assign(c, blank, { name: `Verwijderd lid ${c.id}`, status: 'ARCHIVED', login: null }); return {} })
on('POST /admin/members/:id/measurements', (id, b) => measure(+id, b))
const measure = (customer_id, b) => { if (b.weight_kg === null && b.fat_pct === null && b.waist_cm === null) fail('Vul minstens één meting in.'); add('measurements', { customer_id, ...b }); return {} }

const change = (route, fn) => on(`POST /admin/memberships/:id/${route}`, (id, b) => { const x = get('memberships', id); if (x.status === 'ENDED') fail('Dit abonnement is al beëindigd.'); fn(x, b); return msOut(x) })
change('pause', (x, b) => { if (b.until && b.until <= today()) fail('Kies een hervattingsdatum in de toekomst.'); Object.assign(x, { status: 'PAUSED', paused_until: b.until, pause_billing: b.pause_billing }) })
change('resume', x => { resume(x, today()); billDue(x) })
const quit = (x, end, reason) => { if (end && end < today()) fail('De einddatum ligt in het verleden.'); Object.assign(x, { end_date: end || earliestEnd(x), cancelled_on: today(), cancel_reason: reason || null }); for (const c of db.credits) if (c.membership_id === x.id && c.status === 'VALID' && c.expires_at > toUtc(x.end_date)) c.expires_at = toUtc(x.end_date); message(x.customer_id, 'Je opzegging is verwerkt', `Je abonnement ${prod(x).name} loopt af op ${nl(x.end_date)}.`) }
change('cancel', (x, b) => quit(x, b.end, b.reason))
change('undo-cancel', x => { Object.assign(x, { end_date: null, cancelled_on: null, cancel_reason: null }); for (const c of db.credits) if (c.membership_id === x.id && c.status === 'VALID' && c.source === 'GRANT') c.expires_at = toUtc(period(x, x.period_no)) })
change('change', (x, b) => { x.next_product_id = b.product_id === x.product_id ? null : b.product_id })

for (const t of ['products', 'activities', 'locations', 'exercises', 'staff']) {
  const check = b => { if (t === 'products') { if (!Number.isFinite(b.price_cents)) fail('Vul een geldige prijs in.'); if (!b.club_credits && !b.pt_credits) fail('Geef minstens één soort credits op.'); if (b.kind === 'PACK' && (b.club_credits < 0 || b.pt_credits < 0)) fail('Een rittenkaart heeft een vast aantal credits.') } }
  on(`GET /admin/${t}`, () => byName(t))
  on(`POST /admin/${t}`, (_, b) => { check(b); return add(t, b) })
  on(`PUT /admin/${t}/:id`, (id, b) => { check(b); const x = get(t, id); if (t === 'products' && x.kind !== b.kind) fail('De soort ligt vast. Maak een nieuw product aan.'); if (t === 'products' && x.interval !== b.interval && db.memberships.some(m => m.product_id === x.id)) fail('Het interval ligt vast zodra er leden zijn. Maak een nieuw product aan.'); if (t === 'activities' && x.session_type !== b.session_type) fail('Het type ligt vast. Maak een nieuwe activiteit aan.'); return Object.assign(x, b) })
}
on('POST /admin/staff/:id/invite', inviteOut)

on('GET /admin/sessions', (_, b, q) => between(q.get('start'), q.get('end')).map(sessionOut))
on('POST /admin/sessions', (_, b) => ({ id: makeSession({ ...b, start: toUtc(...b.start.split('T')) }).id }))
on('GET /admin/sessions/:id', id => { const s = get('sessions', id); return { ...sessionOut(s), bookings: db.bookings.filter(b => b.session_id === s.id && TAKEN.includes(b.status)).map(bookOut), waitlist: waiting(s.id).map(w => ({ customer_id: w.customer_id, customer: nameOf('members', w.customer_id) })) } })
on('PATCH /admin/sessions/:id', (id, b) => { const s = get('sessions', id); if (b.capacity < booked(s.id)) fail('Er zijn meer deelnemers dan dit aantal plekken.'); Object.assign(s, b); promote(s); return {} })
on('POST /admin/sessions/:id/cancel', id => { cancelSession(get('sessions', id)); return {} })
on('POST /admin/sessions/:id/book', (id, b) => { book(b.customer_id, id, true); return {} })
on('POST /admin/bookings/:id/cancel', (id, b) => { const x = get('bookings', id), s = get('sessions', x.session_id); unbook(x, b.refund); message(x.customer_id, `Je bent uitgeschreven: ${sName(s)}`, `Je boeking op ${when(s)} is geannuleerd${b.refund ? ' en je credit is teruggegeven' : ''}.`); promote(s); return {} })
on('POST /admin/bookings/:id/attendance', (id, b) => { get('bookings', id).status = b.status; return {} })
on('GET /admin/series', () => db.series.filter(s => !s.end_date || s.end_date >= today()).sort((a, b) => a.weekday - b.weekday || a.time.localeCompare(b.time)).map(s => ({ ...s, activity: nameOf('activities', s.activity_id), trainer: nameOf('staff', s.trainer_id), location: nameOf('locations', s.location_id) })))
on('POST /admin/series', (_, b) => { if (get('activities', b.activity_id).session_type === 'PT' && !b.trainer_id) fail('Kies een trainer voor PT-tijdsloten.'); genSeries(add('series', { end_date: null, ...b })); return {} })
on('POST /admin/series/:id/end', (id, b) => { const s = get('series', id); s.end_date = b.last_day; for (const x of db.sessions) if (x.series_id === s.id && !x.cancelled && x.start_time > nowIso() && isoDay(x.start_time) > b.last_day) cancelSession(x); return {} })

on('GET /admin/invoices', (_, b, q) => { const st = q.get('status'), s = (q.get('q') || '').toLowerCase(); return [...db.invoices].reverse().map(invOut).filter(i => (!st || (st === 'UNPAID' ? OPEN.includes(i.status) : i.status === st)) && (i.customer_name + i.number).toLowerCase().includes(s)) })
on('POST /admin/invoices', (_, b) => { if (!(b.total_cents > 0)) fail('Vul een geldig bedrag in.'); return invOut(invoice(b.customer_id, b.description, b.total_cents, b.vat_rate)) })
on('POST /admin/invoices/:id/paid', (id, b) => { pay(get('invoices', id), b.method); return {} })
on('POST /admin/invoices/:id/failed', id => { const i = get('invoices', id); Object.assign(i, { status: 'FAILED', error: 'Handmatig gemarkeerd als mislukt', paid_at: null }); message(i.customer_id, 'Je betaling is niet gelukt', `De betaling van factuur ${i.number} (${euro(i.total_cents)}) is niet gelukt.`); return {} })
on('POST /admin/invoices/:id/credit', id => { const i = get('invoices', id); if (i.status === 'CREDITED') fail('Deze factuur is al gecrediteerd.'); i.status = 'CREDITED'; i.deliver = false; invoice(i.customer_id, `Creditfactuur bij ${i.number}`, -i.total_cents, i.vat_rate, { status: 'CREDITED', credit_for_id: i.id }); return {} })
on('POST /admin/invoices/:id/remind', id => { const i = get('invoices', id); message(i.customer_id, `Herinnering: factuur ${i.number}`, `Factuur ${i.number} van ${euro(i.total_cents)} staat nog open. Je kunt betalen via de app.`); return {} })
on('POST /admin/invoices/:id/collect', id => { const i = get('invoices', id); if (!get('members', i.customer_id).mandate) fail('Dit lid heeft nog geen incassomachtiging.'); pay(i, 'directdebit'); return {} })
on('POST /admin/import/members', (_, b) => {
  const [head, ...rows] = b.text.replace(/^\uFEFF/, '').trim().split(/\r?\n/), sep = head.split(';').length > head.split(',').length ? ';' : ',', cols = head.split(sep).map(x => x.trim()), skipped = []; let added = 0
  if (!cols.includes('naam')) fail("De eerste regel moet kolomnamen bevatten, met in elk geval 'naam'.")
  rows.forEach((r, n) => { const c = Object.fromEntries(r.split(sep).map((v, i) => [cols[i], v.trim()])); if (!c.naam) return skipped.push(`Regel ${n + 2}: naam ontbreekt`); if (c.email && db.members.some(x => x.email === c.email.toLowerCase())) return skipped.push(`Regel ${n + 2}: e-mailadres bestaat al`); const m = add('members', { ...blank, name: c.naam, email: c.email?.toLowerCase() || null, phone: c.telefoon || null, city: c.plaats || null, tags: c.tags || null, status: 'ACTIVE', source: 'Import', customer_since: today() }); grant(m.id, /pt|personal/i.test(c.product) ? 'PT' : 'CLUB', Math.min(+c.resterende_credits || 0, 500), toUtc(addDays(today(), 31))); added++ }); return { added, skipped } })

on('POST /admin/checkin', (_, b) => {
  const c = b.customer_id ? get('members', b.customer_id) : db.members.find(m => b.code && b.code.trim() === 'demo-' + m.id) || fail('Onbekende code.', 404), n = nowIso(), ms = running(c.id).filter(x => x.start_date <= today())
  const bk = mine('bookings', c.id).find(x => { const s = get('sessions', x.session_id); return ['BOOKED', 'COMPLETED'].includes(x.status) && s.start_time <= plus(n, HOUR) && s.end_time >= n })
  if (bk) bk.status = 'COMPLETED'
  const ok = c.status !== 'ARCHIVED' && !!(bk || ms.some(x => x.status === 'ACTIVE')), reason = bk ? `Aanwezig bij ${sName(get('sessions', bk.session_id))}` : ok ? 'Actief abonnement' : ms.length ? 'Abonnement is gepauzeerd' : 'Geen actief abonnement of boeking'
  return { ...add('checkins', { customer_id: c.id, at: n, allowed: ok, reason }), name: c.name, payment_issue: mine('invoices', c.id).some(i => i.status === 'FAILED') } })
on('GET /admin/checkins', () => [...db.checkins].reverse().slice(0, 50).map(c => ({ ...c, name: nameOf('members', c.customer_id) })))
on('GET /admin/plans', () => byName('plans').filter(p => !p.customer_id && p.active))
const savePlan = b => { if (!b.items.length) fail('Voeg minstens één oefening toe.') }
on('POST /admin/plans', (_, b) => { savePlan(b); if (b.customer_id) message(b.customer_id, 'Nieuw trainingsschema', `Je trainer heeft het schema '${b.name}' voor je klaargezet.`); return add('plans', b) })
on('PUT /admin/plans/:id', (id, b) => { savePlan(b); return Object.assign(get('plans', id), b) })
on('GET /admin/training-logs', () => [...db.logs].reverse().slice(0, 50).map(l => ({ ...l, customer: nameOf('members', l.customer_id), plan: nameOf('plans', l.plan_id) })))
on('GET /admin/messages', () => [...db.messages].reverse().slice(0, 100).map(m => ({ ...m, customer: nameOf('members', m.customer_id) })))
on('POST /admin/campaigns', (_, b) => { const t = targets(b); if (!b.preview) t.forEach(c => message(c.id, b.subject, b.body)); return { count: t.length } })
on('GET /admin/reports', reportsOut)
on('GET /admin/settings', () => db.settings)
on('PUT /admin/settings', (_, b) => { db.settings = b; return {} })

on('GET /my/overview', () => {
  const c = get('members', ME), g = {}
  for (const x of validCredits(ME)) (g[x.session_type] ||= { type: x.session_type, count: 0, soonest: x.expires_at }).count++
  return { profile: c, credits: Object.values(g), memberships: running(ME).map(msOut), messages: mine('messages', ME).reverse().slice(0, 20), bookings: mine('bookings', ME).filter(b => b.status === 'BOOKED').map(bookOut).filter(b => get('sessions', b.session_id).end_time >= nowIso()).sort((a, b) => a.start_time < b.start_time ? -1 : 1).map(b => { const h = deadline(get('sessions', b.session_id)); return { ...b, deadline_hours: h, can_cancel: new Date(b.start_time) - Date.now() >= h * HOUR } }) } })
on('PATCH /my/profile', (_, b) => { Object.assign(get('members', ME), b); return {} })
on('GET /my/sessions', (_, b, q) => between(q.get('start'), addDays(q.get('start'), 6)).filter(s => !s.cancelled && s.start_time > nowIso()).map(s => ({ ...sessionOut(s), mine: db.bookings.some(b => b.session_id === s.id && b.customer_id === ME && b.status === 'BOOKED'), waitlisted: waiting(s.id).some(w => w.customer_id === ME), waitlist: true })))
on('POST /my/sessions/:id/book', id => { book(ME, id); return {} })
on('POST /my/sessions/:id/waitlist', id => { const s = get('sessions', id); if (booked(s.id) < s.capacity) fail('Er is nog plek: je kunt direct boeken.'); if (!waiting(s.id).some(w => w.customer_id === ME)) add('waitlist', { session_id: s.id, customer_id: ME }); return {} })
on('DELETE /my/sessions/:id/waitlist', id => { db.waitlist = db.waitlist.filter(w => !(w.session_id === +id && w.customer_id === ME)); return {} })
on('POST /my/bookings/:id/cancel', id => { const b = get('bookings', id), s = get('sessions', b.session_id); if (new Date(s.start_time) - Date.now() < deadline(s) * HOUR) fail(`Te laat om af te melden: dat kan tot ${deadline(s)} uur van tevoren.`); unbook(b, true, true); promote(s); return {} })
on('GET /my/shop', () => ({ products: db.products.filter(p => p.active && p.in_shop).sort((a, b) => a.kind.localeCompare(b.kind) || a.price_cents - b.price_cents), invoices: mine('invoices', ME).reverse() }))
on('POST /my/buy', (_, b) => { if (mine('invoices', ME).some(i => i.deliver && i.product_id === b.product_id && OPEN.includes(i.status))) fail('Je hebt voor dit product al een openstaande bestelling. Betaal die eerst.'); const p = get('products', b.product_id); return { id: invoice(ME, p.name, p.price_cents, p.vat_rate, { product_id: p.id, deliver: true }).id } })
on('POST /my/invoices/:id/pay', id => { const i = get('invoices', id), p = i.product_id && get('products', i.product_id); pay(i, 'ideal'); if (p?.kind === 'MEMBERSHIP') get('members', ME).mandate = true; return { url: '#betaald' } })
on('POST /my/memberships/:id/cancel', id => { quit(get('memberships', id), null, 'Opgezegd via de app'); return {} })
on('GET /my/training', () => { const t = training(ME); return { ...t, plans: t.plans.filter(p => p.active) } })
on('POST /my/training-logs', (_, b) => add('logs', { customer_id: ME, ...b }))
on('POST /my/measurements', (_, b) => measure(ME, b))

function persist() { try { localStorage.setItem(KEY, JSON.stringify(db)) } catch { /* demo werkt ook zonder opslag */ } }
async function mockFetch(url, o = {}) {
  const [path, q] = url.replace(/^\/api/, '').split('?'), method = o.method || 'GET', body = o.body ? JSON.parse(o.body) : {}
  const reply = (status, data) => ({ ok: status < 400, status, json: async () => structuredClone(data) })
  for (const [m, re, fn] of R) {
    const hit = m === method && path.match(re); if (!hit) continue
    const backup = method === 'GET' ? null : JSON.stringify(db)
    try { const out = fn(hit[1], body, new URLSearchParams(q)); if (backup) persist(); return reply(200, out ?? {}) } catch (e) { if (backup) db = JSON.parse(backup); if (!e.status) console.error(e); return reply(e.status || 500, { detail: e.status ? e.message : 'Er ging iets mis in de demo.' }) }
  }
  console.error('Niet in demo:', method, path); return reply(404, { detail: 'Dit onderdeel zit niet in de demo.' })
}

function seed() {
  let r = 7; const rnd = n => { r = (r * 16807) % 2147483647; return r % n }
  db = { seq: 100, settings: { studio_name: 'Demo Studio', address: 'Voorbeeldstraat 1, Schiedam', email: 'info@example.test', phone: '010 000 0000', kvk: '', vat_number: '', iban: '', color: '#1f6f5c', payment_days: 14, auto_reminder: true, auto_trial_followup: true, auto_inactive: false, inactive_days: 14, auto_birthday: false } }
  for (const t of ['members', 'memberships', 'credits', 'bookings', 'sessions', 'waitlist', 'series', 'invoices', 'checkins', 'messages', 'plans', 'logs', 'measurements', 'products', 'activities', 'locations', 'staff', 'exercises']) db[t] = []
  const start = addDays(today(), -28), staff = ['Eva Eigenaar', 'Tom Trainer'].map((name, i) => add('staff', { name, email: ['eigenaar', 'trainer'][i] + '@example.test', role: ['OWNER', 'TRAINER'][i], active: true, login: true })), zaal = add('locations', { name: 'Grote zaal', active: true })
  const act = [['Clubtraining Basis', 'CLUB', '#1f6f5c', 8, 3, 'Kracht en conditie voor elk niveau.'], ['Clubtraining Groei', 'CLUB', '#b4552d', 6, 3, 'Voor wie een stap verder wil.'], ['Personal training', 'PT', '#4a5aa8', 1, 0, 'Een-op-een met je trainer.']].map(([name, session_type, color, capacity, min_participants, description]) => add('activities', { name, session_type, color, capacity, min_participants, description, duration_min: 60, trial_allowed: session_type === 'CLUB', active: true }))
  const P = (name, kind, price_cents, club_credits, pt_credits, x) => add('products', { name, kind, price_cents, club_credits, pt_credits, description: null, vat_rate: 9, interval: 'MONTH', validity_days: 90, min_term_months: 0, notice_months: 1, in_shop: true, active: true, ...x })
  const pr = [P('Club Basis', 'MEMBERSHIP', 4950, 4, 0, { min_term_months: 3, description: '4 clubtrainingen per maand.' }), P('Club Onbeperkt', 'MEMBERSHIP', 7900, -1, 0, { description: 'Zo vaak als je wilt.' }), P('Club + PT', 'MEMBERSHIP', 19900, 4, 4, { interval: 'FOUR_WEEKS', description: '4 clubtrainingen en 4 PT-sessies per 4 weken.' }), P('10-rittenkaart Club', 'PACK', 13500, 10, 0, { validity_days: 180 }), P('5-rittenkaart PT', 'PACK', 29500, 0, 5, { validity_days: 120 })]
  for (const [weekday, t, a, s] of [[0, '09:00', 0, 0], [0, '19:00', 1, 1], [1, '18:30', 0, 1], [2, '09:00', 0, 0], [2, '19:30', 1, 1], [3, '18:30', 0, 0], [4, '07:00', 1, 1], [5, '10:00', 0, 0], [1, '11:00', 2, 0], [3, '14:00', 2, 1]]) genSeries(add('series', { activity_id: act[a].id, trainer_id: staff[s].id, location_id: zaal.id, weekday, time: t, duration_min: 60, capacity: act[a].capacity, start_date: start, end_date: null }), start)
  ;['Sanne de Vries', 'Daan Bakker', 'Fatima El Amrani', 'Lars Visser', 'Noor Jansen', 'Emre Yilmaz', 'Julia Smit', 'Bram Mulder', 'Lotte de Boer', 'Sem Peters', 'Mila Hendriks', 'Tim van Dijk', 'Yara Bos', 'Ruben Vos'].forEach((name, i) => { db.members.push({ ...blank, id: i + 1, name, email: `lid${i + 1}@example.test`, phone: '06 0000 0000', city: 'Schiedam', customer_since: start, status: 'ACTIVE', marketing_opt_in: i % 2 === 0, tags: i % 4 ? null : 'ochtend', login: i ? null : 'actief', mandate: i < 6 }) })
  db.members.slice(0, 12).forEach((c, i) => { startMembership(c.id, pr[[1, 0, 2][i % 3]].id, addDays(start, i % 5), null, null, null, true); grant(c.id, 'CLUB', 3, plus(nowIso(), 25 * DAY)) })
  grantPack(13, pr[3]); invoice(13, pr[3].name, pr[3].price_cents, 9, { product_id: pr[3].id })
  db.invoices.forEach((i, n) => { if (n === 3) Object.assign(i, { status: 'FAILED', error: 'Onvoldoende saldo' }); else if (n % 5 !== 4 && i.customer_id !== 13) Object.assign(i, { status: 'PAID', method: 'ideal', paid_at: plus(toUtc(i.invoice_date, '10:00'), 0) }) })
  const full = db.sessions.find(s => s.activity_id === act[1].id && s.start_time > plus(nowIso(), 2 * DAY))
  for (const s of db.sessions.filter(s => s.session_type === 'CLUB' && s.start_time < plus(nowIso(), 7 * DAY))) {
    const past = s.end_time < nowIso(), n = s === full ? 6 : 2 + rnd(4), ids = new Set(); while (ids.size < n) ids.add(s === full ? 2 + ids.size : 1 + rnd(10))
    for (const id of ids) if (past || s === full) add('bookings', { session_id: s.id, customer_id: id, credit_id: null, status: past ? (rnd(6) ? 'COMPLETED' : 'NO_SHOW') : 'BOOKED', booked_at: plus(s.start_time, -2 * DAY) }); else if (s.start_time > nowIso()) try { book(id, s.id, false, true) } catch { /* geen credit */ }
  }
  db.checkins = []; const kim = add('members', { ...blank, name: 'Proeflid Kim', email: 'kim@example.test', status: 'LEAD', source: 'Proefles website', customer_since: addDays(today(), -1), marketing_opt_in: true }), ts = db.sessions.filter(s => s.activity_id === act[0].id && s.start_time > nowIso() && booked(s.id) < 8).sort((a, b) => a.start_time < b.start_time ? -1 : 1)[0]
  grant(kim.id, 'CLUB', 1, ts.end_time); book(kim.id, ts.id)
  const ex = [['Back squat', 'Benen'], ['Bankdrukken', 'Borst'], ['Deadlift', 'Rug/benen'], ['Overhead press', 'Schouders'], ['Barbell row', 'Rug'], ['Pull-up', 'Rug'], ['Lunge', 'Benen'], ['Hip thrust', 'Billen'], ['Plank (sec)', 'Core'], ['Roeien (m)', 'Conditie']].map(([name, muscle_group]) => add('exercises', { name, muscle_group, video_url: null }))
  const items = [{ exercise_id: ex[0].id, sets: 3, reps: '8', kg: 50, note: 'Rustig zakken' }, { exercise_id: ex[1].id, sets: 3, reps: '8', kg: 35, note: null }], plan = add('plans', { name: 'Full body A', customer_id: ME, notes: 'Twee keer per week.', items, active: true }); add('plans', { name: 'Startersschema', customer_id: null, notes: null, items, active: true })
  ;[[42.5, 30], [45, 30], [47.5, 32.5], [47.5, 35], [52.5, 35]].forEach(([a, b], i) => { const d = addDays(today(), 6 * i - 26); add('logs', { customer_id: ME, plan_id: plan.id, date: d, note: null, entries: [a, b].map((kg, n) => ({ exercise_id: ex[n].id, sets: Array(3).fill({ reps: 8, kg }) })) }); add('measurements', { customer_id: ME, date: d, weight_kg: +(71 - .3 * i).toFixed(1), fat_pct: null, waist_cm: null }) })
  message(ME, 'Welkom bij Demo Studio', 'Boek je volgende training via het rooster.')
}
