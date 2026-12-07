// Mémoriser : un clic sur l'icône envoie la page ouverte à la box coeos-brain.
// Le popup lit la page (adresse, titre, HTML tel que le navigateur l'affiche, y
// compris derrière une connexion), puis la poste sur /clip de la box avec le
// jeton du bouton, lu dans l'administration (:8080/api/pin).
// Safari : l'envoi passe par la partie native de l'extension (BoxClient.swift).
// Chrome : le popup envoie lui-même ; ses permissions d'hôte lèvent le CORS.
// DEFAULT_HOST vient de config.js.
const api = globalThis.browser || globalThis.chrome;
const SAFARI = api.runtime.getURL('').startsWith('safari-web-extension:');
const ADMIN_PORT = 8080;
const HTML_MAX = 15 * 1024 * 1024;   // au-delà, l'adresse seule part (la box télécharge)

const box = document.getElementById('box');
const form = document.getElementById('settings');
const input = document.getElementById('host');
const where = document.getElementById('where');
let closeTimer = null;

function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
}
function show(cls, head, lines, busy) {
  box.innerHTML = `<h1 class="${cls}">${esc(head)}</h1>` +
    lines.filter(Boolean).map((l, i) =>
      `<p class="${i === 0 && cls !== 'ko' ? 'title' : ''}">${esc(l)}</p>`).join('') +
    (busy ? '<div class="track"><div></div></div>' : '');
}

// « nautilus.local », « http://nautilus.local/ » -> « http://nautilus.local »
function normalize(value) {
  let text = String(value || '').trim();
  if (!text) return '';
  if (!/^https?:\/\//i.test(text)) text = 'http://' + text;
  try {
    const u = new URL(text);
    return u.protocol + '//' + u.host;
  } catch (e) {
    return '';
  }
}
async function getHost() {
  const saved = await api.storage.local.get('host');
  return normalize(saved && saved.host) || DEFAULT_HOST;
}

async function readPage(tab) {
  try {
    const [res] = await api.scripting.executeScript({
      target: {tabId: tab.id},
      func: () => {
        const d = document;
        const html = (d.contentType || 'text/html').indexOf('html') < 0 ? '' : d.documentElement.outerHTML;
        return {title: d.title, html};
      },
    });
    const r = (res && res.result) || {};
    return {title: r.title || tab.title || '', html: typeof r.html === 'string' ? r.html : ''};
  } catch (e) {
    // Page que Safari ne laisse pas lire : l'adresse seule part.
    return {title: tab.title || '', html: ''};
  }
}

// Chrome : même travail que BoxClient.swift, depuis le popup.
async function postToBox(host, payload) {
  const base = new URL(host);
  const admin = new URL(base);
  admin.port = String(ADMIN_PORT);
  admin.pathname = '/api/pin';
  const label = base.hostname;
  let token;
  try {
    const r = await fetch(admin, {cache: 'no-store'});
    const obj = await r.json().catch(() => ({}));
    if (r.status !== 200 || !obj.token) {
      return {error: `L’administration de la box (${label}:${ADMIN_PORT}) n’a pas donné le jeton du bouton (réponse ${r.status}).`};
    }
    token = obj.token;
  } catch (e) {
    return {error: `La box ${label} ne répond pas : ${(e && e.message) || e}`};
  }
  try {
    const r = await fetch(new URL('/clip', base), {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Clip-Token': token},
      body: JSON.stringify(payload),
    });
    const body = await r.json().catch(() => ({error: `réponse illisible de la box (${r.status})`}));
    return {status: r.status, body};
  } catch (e) {
    return {error: `La box ${label} ne répond pas : ${(e && e.message) || e}`};
  }
}

// Chrome n'accorde d'office que les noms en .local ; une autre adresse demande
// la permission, au moment où elle est enregistrée (geste de l'utilisateur).
async function allowHost(host) {
  if (SAFARI || !api.permissions) return true;
  const u = new URL(host);
  if (u.protocol === 'http:' && u.hostname.endsWith('.local')) return true;
  // Appel direct, sans attente avant : Chrome exige le geste de l'utilisateur.
  return api.permissions.request({origins: [u.protocol + '//' + u.hostname + '/*']});
}

function report(reply, payload) {
  if (!reply || reply.error) {
    show('ko', 'La box ne répond pas', [
      (reply && reply.error) || 'Pas de réponse de l’extension.',
      'Vérifier que la box est allumée, sur le même réseau, et son adresse dans les réglages.']);
    return false;
  }
  const body = reply.body || {};
  if (reply.status !== 200) {
    show('ko', 'Page non mémorisée', [body.error || ('erreur ' + reply.status)]);
    return false;
  }
  if (body.duplicate) {
    show('ok', 'Déjà dans la mémoire', [body.title, 'Cette adresse a déjà été mémorisée : rien n’a été ajouté.']);
  } else if (body.mode === 'video') {
    show('ok', 'Vidéo mémorisée', [payload.title || body.title,
      'La box lit ses sous-titres : la transcription sera trouvable dans quelques minutes.']);
  } else if (body.mode === 'page') {
    show('ok', 'Page mémorisée', [body.title, 'Elle sera trouvable dans quelques minutes.']);
  } else {
    show('ok', 'Adresse mémorisée', [body.title,
      'Le contenu de la page n’a pas pu être lu ici : la box va la télécharger elle-même. Une page protégée par une connexion ne sera pas lisible.']);
  }
  return true;
}

async function run() {
  const host = await getHost();
  where.textContent = host.replace(/^https?:\/\//, '');
  const [tab] = await api.tabs.query({active: true, currentWindow: true});
  if (!tab || !/^https?:/i.test(tab.url || '')) {
    show('ko', 'Rien à mémoriser', ['Seule une page web (http ou https) peut être envoyée à la box.']);
    return;
  }
  show('', 'Lecture de la page', [tab.title || tab.url], true);
  const page = await readPage(tab);
  const payload = {url: tab.url, title: page.title, html: page.html.length > HTML_MAX ? '' : page.html};
  show('', 'Envoi à la box', [payload.title || payload.url], true);
  let reply;
  try {
    reply = SAFARI
      ? await api.runtime.sendNativeMessage('eu.odyssai.coeos-memoriser', {action: 'clip', host, ...payload})
      : await postToBox(host, payload);
  } catch (e) {
    reply = {error: String((e && e.message) || e)};
  }
  if (!SAFARI && !reply.version) reply.version = api.runtime.getManifest().version;
  if (reply && reply.version) where.textContent = host.replace(/^https?:\/\//, '') + ' · v' + reply.version;
  if (report(reply, payload)) closeTimer = setTimeout(() => window.close(), 3500);
}

document.getElementById('gear').addEventListener('click', async () => {
  clearTimeout(closeTimer);
  input.value = await getHost();
  form.hidden = false;
  input.focus();
});
document.getElementById('cancel').addEventListener('click', () => { form.hidden = true; });
form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const host = normalize(input.value);
  if (!host) { input.setCustomValidity('Adresse invalide'); input.reportValidity(); return; }
  input.setCustomValidity('');
  if (!(await allowHost(host))) {
    show('ko', 'Réglage non enregistré', ['Le navigateur n’a pas autorisé l’extension à joindre ' + host + '.']);
    return;
  }
  await api.storage.local.set({host});
  form.hidden = true;
  where.textContent = host.replace(/^https?:\/\//, '');
  show('ok', 'Réglage enregistré', ['Les prochaines pages iront vers ' + host + '.']);
});
input.addEventListener('input', () => input.setCustomValidity(''));

run().catch(e => show('ko', 'Erreur de l’extension', [String((e && e.message) || e)]));
