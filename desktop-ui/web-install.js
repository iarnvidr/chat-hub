// Browser installation is optional. Safari uses Share instead of a prompt.
if (window.ChatHub?.transport === 'http') {
  const button = document.getElementById('web-install');
  const help = document.getElementById('web-install-help');
  const mode = document.getElementById('web-app-mode');
  let prompt;
  let installed = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone;
  function refresh() {
    const caps = window.ChatHub.capabilities;
    if (!caps) return;
    const providers = caps.perplexity_only ? 'Perplexity' : caps.perplexity ? 'ChatGPT and Perplexity' : 'ChatGPT';
    mode.textContent = (caps.live ? providers + ' chats are enabled. ' : 'This server is in library-only mode. ') +
      'Reading saved chats requires a server connection.';
    const offer = !installed && caps.service_worker === true && !caps.dev_mode;
    button.hidden = !offer || !prompt;
    help.hidden = !offer || Boolean(prompt);
  }
  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault();
    prompt = event;
    refresh();
  });
  window.addEventListener('appinstalled', () => { installed = true; refresh(); });
  window.addEventListener('chat-hub:authenticated', refresh);
  button.addEventListener('click', async () => {
    const pending = prompt;
    prompt = null;
    refresh();
    try { await pending?.prompt(); } catch { /* The browser menu remains available. */ }
  });
  refresh();
}
