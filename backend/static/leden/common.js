// Gedeeld door beheer, ledenapp, login en widget. h`` ontsnapt alle ingevoegde waarden.
export class Safe { constructor(s) { this.s = s } toString() { return this.s } }
const esc = v => v instanceof Safe ? v.s : Array.isArray(v) ? v.map(esc).join('') :
  v === null || v === undefined || v === false ? '' : String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`)
export const h = (parts, ...vals) => new Safe(parts.reduce((out, p, i) => out + p + (i < vals.length ? esc(vals[i]) : ''), ''))
export const $ = (s, el = document) => el.querySelector(s)
export const put = (el, html) => { (typeof el === 'string' ? $(el) : el).innerHTML = esc(html) }

export async function api(path, { method, body } = {}) {
  const r = await fetch('/api' + path, { method: method || (body ? 'POST' : 'GET'),
    headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body) })
  const data = await r.json().catch(() => ({}))
  if (r.status === 401 && !path.startsWith('/public')) location.href = '/login'
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail :
    Array.isArray(data.detail) ? data.detail.map(d => `${d.loc.at(-1)}: ${d.msg.replace('Value error, ', '')}`).join('. ') : 'Er ging iets mis. Probeer het opnieuw.')
  return data
}
export const post = (path, body = {}) => api(path, { method: 'POST', body })

const f = o => new Intl.DateTimeFormat('nl-NL', { timeZone: 'Europe/Amsterdam', ...o })
const F = { time: f({ hour: '2-digit', minute: '2-digit' }), date: f({ day: 'numeric', month: 'short', year: 'numeric' }),
  day: f({ weekday: 'short', day: 'numeric', month: 'short' }), iso: new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Amsterdam' }) }
const D = v => new Date(v.length === 10 ? v + 'T12:00:00Z' : v)
export const time = v => F.time.format(D(v)), date = v => v ? F.date.format(D(v)) : '–', day = v => F.day.format(D(v))
export const isoDay = v => F.iso.format(typeof v === 'string' ? D(v) : v)
export const today = () => isoDay(new Date())
export const addDays = (iso, n) => { const d = D(iso); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10) }
export const monday = iso => addDays(iso, -((D(iso).getUTCDay() + 6) % 7))
export const euro = c => new Intl.NumberFormat('nl-NL', { style: 'currency', currency: 'EUR' }).format(c / 100)
export const cents = v => Math.round(parseFloat(String(v).includes(',') ? String(v).replaceAll('.', '').replace(',', '.') : v) * 100)
export const TYPE = { CLUB: 'Clubtraining', PT: 'Personal training' }
export const allowance = p => [['club_credits', 'clubtraining'], ['pt_credits', 'PT']].filter(([k]) => p[k])
  .map(([k, n]) => p[k] < 0 ? `onbeperkt ${n}` : `${p[k]}× ${n}`).join(' + ')
export const per = p => p.kind === 'PACK' ? `${p.validity_days} dagen geldig` : p.interval === 'FOUR_WEEKS' ? 'per 4 weken' : 'per maand'

export function toast(text, bad) {
  $('.toast')?.remove()
  const t = Object.assign(document.createElement('div'), { className: 'toast' + (bad ? ' bad' : ''), textContent: text, popover: 'manual' })
  t.setAttribute('role', bad ? 'alert' : 'status')
  document.body.append(t); t.showPopover?.(); setTimeout(() => t.remove(), bad ? 7000 : 3500)
}
export async function run(fn, ok) { try { const r = await fn(); if (ok) toast(ok); return r } catch (e) { toast(e.message, true); return undefined } }

export function theme(s) {
  const [r, g, b] = [1, 3, 5].map(i => parseInt(s.color.slice(i, i + 2), 16) / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4)
  const css = document.documentElement.style
  css.setProperty('--accent', s.color); css.setProperty('--accent-ink', .2126 * r + .7152 * g + .0722 * b > .35 ? '#111' : '#fff')
  document.title = `${document.title.split(' – ')[0]} – ${s.studio_name}`
}

export function dialog(html, wide) {
  const d = document.createElement('dialog')
  if (wide) d.className = 'wide'
  put(d, html); document.body.append(d)
  d.addEventListener('close', () => d.remove())
  d.addEventListener('click', e => { if (e.target === d || e.target.closest('[data-close]')) d.close() })
  d.showModal(); return d
}
export const confirmBox = (title, text, button = 'Doorgaan') => new Promise(done => {
  const d = dialog(h`<h2>${title}</h2><p>${text}</p><div class="actions"><button class="btn" data-close>Terug</button><button class="btn main" data-yes>${button}</button></div>`)
  let yes = false
  $('[data-yes]', d).onclick = () => { yes = true; d.close() }
  d.addEventListener('close', () => done(yes))
})

// velden: {name, label, type, value, options:[[waarde,tekst]], help, required, full}
export const field = x => {
  const a = h`name="${x.name}" ${x.required ? h`required` : ''}`, v = x.value ?? ''
  if (x.type === 'checkbox') return h`<label class="full"><input type="checkbox" name="${x.name}" ${v ? h`checked` : ''}>${x.label}<span class="help">${x.help}</span></label>`
  const input = x.type === 'select' ? h`<select ${a}>${x.options.map(([o, t]) => h`<option value="${o ?? ''}" ${String(o ?? '') === String(v) ? h`selected` : ''}>${t}</option>`)}</select>`
    : x.type === 'textarea' ? h`<textarea ${a} rows="${x.rows || 3}">${v}</textarea>`
      : h`<input ${a} type="${x.type || 'text'}" value="${v}" ${x.type === 'number' ? h`step="${x.step || 1}" min="${x.min ?? 0}"` : ''}>`
  return h`<label class="${x.full || x.type === 'textarea' ? 'full' : ''}">${x.label}${input}<span class="help">${x.help}</span></label>`
}
export function values(form, fields) {
  const out = {}
  for (const x of fields) {
    const el = form.elements[x.name], v = el.value.trim()
    out[x.name] = x.type === 'checkbox' ? el.checked : v === '' ? null : x.type === 'number' || x.num ? Number(v) : x.money ? cents(v) : v
  }
  return out
}
export function formBox({ title, intro, fields, button = 'Opslaan', save, extra }) {
  const d = dialog(h`<form><h2>${title}</h2>${intro && h`<p class="muted">${intro}</p>`}<div class="cols">${fields.map(field)}</div>${extra}
    <p class="error" role="alert"></p><div class="actions"><button type="button" class="btn" data-close>Annuleren</button><button class="btn main">${button}</button></div></form>`)
  const form = $('form', d)
  form.onsubmit = async e => {
    e.preventDefault(); const b = $('.btn.main', form); b.disabled = true
    try { if (await save(values(form, fields), form) !== false) d.close() } catch (err) { $('.error', form).textContent = err.message } finally { b.disabled = false }
  }
  return d
}

export function lineChart(points, unit) {
  // points: [[isoDatum, waarde]], één reeks; met tabelwaarden via <title> en eindlabels
  if (points.length < 2) return h`<p class="empty">Na twee registraties verschijnt hier je voortgang.</p>`
  const W = 560, H = 180, xs = points.map(p => +D(p[0])), ys = points.map(p => p[1])
  const lo = Math.min(...ys), hi = Math.max(...ys), pad = (hi - lo || 2) * .2, x0 = xs[0], x1 = xs.at(-1)
  const X = v => 44 + (x1 === x0 ? .5 : (v - x0) / (x1 - x0)) * (W - 110), Y = v => 14 + (1 - (v - lo + pad) / (hi - lo + 2 * pad)) * (H - 44)
  const n = v => v.toLocaleString('nl-NL', { maximumFractionDigits: 1 })
  return h`<svg class="line" viewBox="0 0 ${W} ${H}" role="img" aria-label="Verloop van ${n(ys[0])} naar ${n(ys.at(-1))} ${unit}">
    ${[...new Set([lo, hi])].map(v => h`<line x1="44" x2="${W - 60}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="38" y="${Y(v) + 4}" text-anchor="end" font-size="12" fill="var(--muted)">${n(v)}</text>`)}
    <polyline fill="none" stroke="var(--accent)" stroke-width="2" stroke-linejoin="round" points="${points.map((p, i) => `${X(xs[i])},${Y(p[1])}`).join(' ')}"/>
    ${points.map((p, i) => h`<g><title>${date(p[0])}: ${n(p[1])} ${unit}</title><circle cx="${X(xs[i])}" cy="${Y(p[1])}" r="14" fill="transparent"/><circle cx="${X(xs[i])}" cy="${Y(p[1])}" r="4" fill="var(--accent)" stroke="var(--card)" stroke-width="2"/></g>`)}
    <text x="${X(x1) + 10}" y="${Y(ys.at(-1)) + 4}" font-size="13" font-weight="600" fill="var(--ink)">${n(ys.at(-1))} ${unit}</text>
    <text x="44" y="${H - 6}" font-size="12" fill="var(--muted)">${date(points[0][0])}</text><text x="${W - 60}" y="${H - 6}" text-anchor="end" font-size="12" fill="var(--muted)">${date(points.at(-1)[0])}</text></svg>`
}
export function progress(t) {
  const name = Object.fromEntries(t.exercises.map(e => [e.id, e.name])), best = {}
  for (const l of [...t.logs].reverse()) for (const e of l.entries) {
    const top = Math.max(...e.sets.map(s => s.kg || 0))
    if (top) (best[e.exercise_id] ||= {})[l.date] = Math.max(top, best[e.exercise_id][l.date] || 0)
  }
  return Object.entries(best).map(([id, p]) => ({ name: name[id], points: Object.entries(p) }))
}
export const progressView = t => { const p = progress(t); return h`${p.map(x => h`<h3>${x.name}</h3>${lineChart(x.points, 'kg')}`)}${
  t.measurements.some(x => x.weight_kg) ? h`<h3>Lichaamsgewicht</h3>${lineChart(t.measurements.filter(x => x.weight_kg).map(x => [x.date, x.weight_kg]), 'kg')}` : ''}${
  !p.length && !t.measurements.length ? h`<p class="empty">Nog geen trainingen of metingen.</p>` : ''}` }
export const logView = (l, t) => h`<div class="item"><div class="grow"><b>${l.customer || l.plan || 'Vrije training'}</b> <span class="muted small">${date(l.date)}${l.customer && l.plan ? ` · ${l.plan}` : ''}</span>
  <div class="small">${l.entries.map(e => `${t.exercises.find(x => x.id === e.exercise_id)?.name || 'Oefening'} ${e.sets.map(s => s.reps + (s.kg ? `×${s.kg}` : '')).join(', ')}`).join(' · ')}</div>${l.note && h`<div class="small muted">${l.note}</div>`}</div></div>`
export const logout = async () => { await post('/public/logout'); location.href = '/login' }
