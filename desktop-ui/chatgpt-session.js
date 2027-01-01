export function historyMessage({state, discovered, saved, failed}) {
  const count = saved + ' of ' + discovered + ' conversations saved.';
  switch (state) {
    case 'listing': return 'Checking ChatGPT history… ' + discovered + ' found.';
    case 'syncing': return 'Syncing ChatGPT… ' + count;
    case 'complete': return count;
    case 'needs_sign_in': return 'The server is signed out of ChatGPT. Saved conversations are still available.';
    case 'incomplete': return 'Couldn’t verify the entire library. ' + count + (failed ? ' ' + failed + ' failed.' : '') + ' ChatHub will retry.';
    case 'rate_limited': return 'ChatGPT asked us to pause. ' + count + ' ChatHub will retry later.';
    default: return 'Could not reach the ChatGPT library. ChatHub will retry.';
  }
}

if (typeof window !== 'undefined' && window.ChatHub?.transport === 'http') {
  const status = document.getElementById('chatgpt-history');
  const sync = document.getElementById('chatgpt-sync');
  const form = document.getElementById('chatgpt-connect');
  const connection = document.getElementById('chatgpt-status');
  const button = document.getElementById('chatgpt-check');
  const input = document.getElementById('chatgpt-input');
  const submit = form.querySelector('button');
  let generation = 0, timer, lastSaved, open = false, step = 'email';
  const messages = {
    needs_sign_in:'Sign in to your ChatGPT web account.',
    connected:'Connected to ChatGPT.',
    approval:'Approve this sign-in in the ChatGPT app, then check the connection.',
    code:'Enter the six-digit email code from OpenAI for this sign-in.',
    retry_code:'OpenAI did not accept the code. Check the email and try again.',
    federated:'This account needs a different sign-in method. ChatHub can’t complete Google or password sign-in on the server.',
    busy:'A connection check is already running.',
    cooldown:'Wait a minute before requesting another email.',
    invalid:'Check your entry and try again.',
    unavailable:'Couldn’t confirm the ChatGPT connection. Check again in a moment.',
  };
  async function connect(action) {
    if (button.disabled) return;
    const value = action === 'check' ? '' : input.value.trim();
    input.value = '';
    button.disabled = submit.disabled = input.disabled = true;
    connection.textContent = 'Checking ChatGPT…';
    let result;
    try { result = await window.ChatHub.session.chatgptSession(action, value); } catch {}
    button.disabled = submit.disabled = input.disabled = false;
    const state = result?.state;
    connection.textContent = messages[state] || messages.unavailable;
    if (state === 'connected') {
      window.dispatchEvent(new Event('chat-hub:chatgpt-connected'));
      form.hidden = true;
      if (open) check();
      return;
    }
    if (state === 'needs_sign_in') step = 'email';
    if (state === 'code' || state === 'retry_code') step = 'code';
    form.hidden = !['needs_sign_in','code','retry_code','invalid','cooldown'].includes(state);
    const code = step === 'code';
    input.type = code ? 'text' : 'email';
    input.inputMode = code ? 'numeric' : 'email';
    input.maxLength = code ? 6 : 254;
    document.getElementById('chatgpt-label').textContent = code ? 'OpenAI email code' : 'ChatGPT email';
    submit.textContent = code ? 'Verify email' : 'Continue with email';
    if (open && !form.hidden) input.focus();
  }
  button.addEventListener('click', () => connect('check'));
  form.addEventListener('submit', event => { event.preventDefault(); connect(step); });
  async function check(refresh = false) {
    clearTimeout(timer);
    const current = ++generation;
    sync.disabled = true;
    try {
      const result = await window.ChatHub.session.chatgptHistory(refresh);
      if (current !== generation) return;
      status.textContent = historyMessage(result);
      const running = ['listing','syncing'].includes(result.state);
      sync.disabled = running;
      sync.textContent = result.state === 'needs_sign_in' ? 'Check connection' : 'Sync history';
      if (result.saved && lastSaved !== result.saved) {
        window.dispatchEvent(new Event('chat-hub:history-updated'));
      }
      lastSaved = result.saved;
      if (running) timer = setTimeout(() => check(), 4000);
    } catch {
      if (current !== generation) return;
      sync.disabled = false;
      status.textContent = 'Could not check the ChatGPT library.';
    }
  }
  sync.addEventListener('click', () => check(true));
  window.addEventListener('chat-hub:workspace-settings', event => {
    generation++;
    clearTimeout(timer);
    input.value = '';
    open = event.detail.open && window.ChatHub.capabilities?.chatgpt;
    if (open) {
      check();
      if (form.hidden) connect('check');
    }
  });
}
