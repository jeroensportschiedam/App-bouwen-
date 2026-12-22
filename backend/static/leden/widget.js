import { $, addDays, api, day, formBox, h, isoDay, post, put, theme, time, today } from './common.js'
const { studio } = await api('/public/info')
theme(studio)
let start = today()
async function show() {
  const rows = await api('/public/sessions?start=' + start), days = [...new Set(rows.map(s => isoDay(s.start_time)))]
  put('#root', h`<main class="app"><header><h1>Rooster</h1><div class="row"><button class="btn small" data-go="-7" ${start <= today() ? h`disabled` : ''}>Vorige</button><button class="btn small" data-go="7">Volgende</button></div></header>
  ${days.map(d => h`<section class="card"><h2>${day(d)}</h2><div class="list">${rows.filter(s => isoDay(s.start_time) === d).map(s => h`<div class="item"><div class="grow bar" style="--c:${s.color}"><b>${s.name}</b><div class="small muted">${time(s.start_time)}–${time(s.end_time)}${s.trainer && ` · ${s.trainer}`} · ${s.free ? `${s.free} vrij` : 'vol'}</div></div>
  ${s.trial && s.free ? h`<button class="btn small main" data-trial="${s.id}">Proefles</button>` : ''}</div>`)}</div></section>`)}
  ${!rows.length && h`<p class="empty">Er staan deze week geen lessen gepland.</p>`}<p class="small muted">Al lid? <a href="/login" target="_blank">Log in om te boeken</a>.</p></main>`)
  document.querySelectorAll('[data-go]').forEach(b => b.onclick = () => { start = addDays(start, +b.dataset.go); show() })
  document.querySelectorAll('[data-trial]').forEach(b => b.onclick = () => { const s = rows.find(x => x.id === +b.dataset.trial)
    formBox({ title: `Proefles ${s.name}`, intro: `${day(s.start_time)} om ${time(s.start_time)}. We gebruiken je gegevens alleen om deze proefles te regelen.`, button: 'Proefles boeken',
      fields: [{ name: 'name', label: 'Naam', required: true }, { name: 'email', label: 'E-mailadres', type: 'email', required: true }, { name: 'phone', label: 'Telefoon', type: 'tel' },
        { name: 'marketing_opt_in', label: 'Houd me per e-mail op de hoogte van nieuws en acties', type: 'checkbox' }],
      save: async (v, form) => { await post('/public/trial', { ...v, session_id: s.id }); put(form, h`<h2>Tot dan!</h2><p>Je proefles ${s.name} op ${day(s.start_time)} om ${time(s.start_time)} staat vast.</p><div class="actions"><button type="button" class="btn main" data-close>Sluiten</button></div>`); show(); return false } }) })
}
show()
