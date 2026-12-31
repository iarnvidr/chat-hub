import {httpBridge} from './data.js';

const bridge = httpBridge();
const gate = document.getElementById('server-login');
const form = document.getElementById('server-login-form');
const tokenField = document.getElementById('server-token');
const message = document.getElementById('server-login-message');
const authMode = document.querySelector('meta[name="chat-hub-auth-mode"]')?.content || 'server';
const reconnect = document.getElementById('server-reconnect');
document.getElementById('server-reconnect-button')?.addEventListener('click', () => {
  // A full navigation, unlike a fetch, lets Authelia redirect to its portal.
  window.location.reload();
});

function applyCapabilities(value = {}) {
  const caps = value.capabilities && typeof value.capabilities === 'object' ? value.capabilities : value;
  window.ChatHub.capabilities = caps;
  const aliases = {provider_view:'desktop',import_export:'desktop',native_file_dialog:'desktop',updater:'desktop',desktop_diagnostics:'desktop'};
  for (const element of document.querySelectorAll('[data-capability]')) {
    const name = aliases[element.dataset.capability] || element.dataset.capability;
    element.hidden = caps[name] !== true;
  }
  document.querySelectorAll('[data-server-only]').forEach(element => { element.hidden = false; });
  return caps;
}

async function configureWorker(caps) {
  const workers = navigator.serviceWorker;
  if (!workers) return;
  if (caps.dev_mode === true || caps.service_worker !== true) {
    const url = new URL('./service-worker.js', window.location.href).href;
    for (const registration of await workers.getRegistrations()) {
      const worker = registration.active || registration.waiting || registration.installing;
      if (worker?.scriptURL === url) await registration.unregister();
    }
  } else {
    await workers.register('./service-worker.js', {updateViaCache: 'none'});
  }
}

async function resume() {
  try {
    const session = await bridge.capabilities();
    if (session?.authenticated !== true) return {authenticated:false, tokenRequired:false};
    const caps = applyCapabilities(session);
    const loginRequired = session.login_required !== false;
    document.getElementById('server-logout').hidden = !loginRequired;
    const syncState = document.getElementById('workspace-sync-state');
    if (syncState) syncState.textContent = loginRequired ? 'Server session active' : 'Server connected';
    // Browser storage restrictions must never turn a valid session into a login error.
    configureWorker(caps).catch(() => {});
    gate.hidden = true;
    document.querySelector('.skip-link').hidden = false;
    window.dispatchEvent(new Event('chat-hub:authenticated'));
    return {authenticated:true, tokenRequired:false};
  } catch (error) {
    // Only the standalone token-authenticated development server returns 401
    // for a missing app session. Authelia redirects/forbids at the proxy, and
    // must never prompt the user for a second unrelated Chat Hub credential.
    // A 401 from Authelia is *not* a request for an app token. The server
    // stamps the login mode into index.html before serving it; never infer
    // the presence of another password prompt from an HTTP status alone.
    return {authenticated:false, tokenRequired:authMode === 'token' && error?.status === 401};
  }
}

if (window.ChatHub?.transport === 'http') {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const token = tokenField.value;
    if (!token) { message.textContent = 'Enter the server access token.'; return; }
    form.querySelector('button[type="submit"]').disabled = true;
    message.textContent = 'Signing in…';
    try {
      await bridge.login(token);
      tokenField.value = '';
      if (!(await resume()).authenticated) throw new Error('session_unavailable');
    } catch {
      tokenField.value = '';
      message.textContent = 'Sign-in failed. Check the token and try again.';
      tokenField.focus();
    } finally {
      form.querySelector('button[type="submit"]').disabled = false;
    }
  });

  document.getElementById('server-logout')?.addEventListener('click', async () => {
    try { await bridge.logout(); } catch { /* Hide private data locally even if the request fails. */ }
    window.location.reload();
  });

  document.querySelector('.skip-link').hidden = true;
  resume().then(({authenticated, tokenRequired}) => {
    if (authenticated) return;
    gate.hidden = false;
    form.hidden = !tokenRequired;
    reconnect.hidden = tokenRequired;
    if (tokenRequired) tokenField.focus();
  });
}
