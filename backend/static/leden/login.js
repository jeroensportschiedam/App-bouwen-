import { $, api, h, post, put, theme } from './common.js'
const token = new URLSearchParams(location.hash.slice(1)).get('token')
const go = r => { location.href = r.role === 'MEMBER' ? '/app' : '/beheer' }
const info = await api('/public/info')
theme(info.studio)
if (info.me && !token) go(info.me)
else show(token ? 'set' : 'login')

function show(mode) {
  put('#root', h`<main class="auth"><h1>${info.studio.studio_name}</h1><p class="muted">${
    { set: 'Kies een wachtwoord van minstens 10 tekens.', login: 'Log in op je account.', forgot: 'We mailen je een link om een nieuw wachtwoord te kiezen.' }[mode]}</p>
  <form class="card">${mode !== 'set' && h`<label>E-mailadres<input type="email" name="email" autocomplete="username" required></label>`}
  ${mode !== 'forgot' && h`<label>Wachtwoord<input type="password" name="password" autocomplete="${mode === 'set' ? 'new-password' : 'current-password'}" ${mode === 'set' ? h`minlength="10"` : ''} required></label>`}
  <p class="error" role="alert"></p><button class="btn main">${{ set: 'Wachtwoord opslaan', login: 'Inloggen', forgot: 'Link versturen' }[mode]}</button></form>
  ${mode !== 'set' && h`<button class="btn small" id="switch">${mode === 'login' ? 'Wachtwoord vergeten' : 'Terug naar inloggen'}</button>`}</main>`)
  if ($('#switch')) $('#switch').onclick = () => show(mode === 'login' ? 'forgot' : 'login')
  $('form').onsubmit = async e => {
    e.preventDefault(); const f = e.target.elements
    try {
      if (mode === 'forgot') {
        await post('/public/forgot', { email: f.email.value })
        put('form', info.smtp ? h`<p>Als dit adres bekend is, ontvang je zo een e-mail.</p>` : h`<p>E-mail is nog niet ingesteld. Vraag de studio om een nieuwe inloglink.</p>`)
      } else go(await post(mode === 'set' ? '/public/set-password' : '/public/login', mode === 'set' ? { token, password: f.password.value } : { email: f.email.value, password: f.password.value }))
    } catch (err) { $('.error').textContent = err.message }
  }
}
