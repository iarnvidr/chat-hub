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

export function installChatGPTSettings(win, doc) {
  const get = name => doc.getElementById('chatgpt-' + name);
  const section = get('settings'), status = get('history'), sync = get('sync');
  const form = get('connect'), connection = get('status'), button = get('check');
  const input = get('input'), submit = form.querySelector('button'), restart = get('restart');
  const api = win.ChatHub.session;
  const signin = get('signin');
  let windowOpen = false;
  let generation = 0, timer, approvalTimer, lastSaved, open = false, step = 'email';
  let connected = false, active, pollUntil = 0;
  const messages = {
    needs_sign_in:'Enter your ChatGPT account email to sign in.',
    connected:'Connected to ChatGPT.',
    approval:'Approve this sign-in in the ChatGPT app. ChatHub will check for approval.',
    code:'Enter the six-digit email code from OpenAI for this sign-in.',
    retry_code:'OpenAI did not accept the code. Check the email and try again.',
    federated:'OpenAI directed this account to an external sign-in provider. ChatHub can’t complete Google sign-in on the server.',
    password:'OpenAI requires a password and didn’t offer an email code. ChatHub can’t complete that step.',
    challenge:'OpenAI’s security check is still open on the server. Check again in a minute without resending your email. If it requires interaction, ChatHub can’t complete it.',
    email_failed:'The server couldn’t submit the email to ChatGPT. Try again.',
    unconfirmed:'OpenAI didn’t confirm a verification method. Try again in a minute.',
    expired:'The verification session expired. Start again with your email.',
    busy:'Another sign-in check is running. Please wait a moment.',
    cooldown:'Wait a minute before requesting another email.',
    invalid:'Check your entry and try again.',
    reconnect:'Your ChatHub session may have expired. Reload ChatHub and sign in again.',
    unavailable:'Couldn’t confirm the ChatGPT connection. Try again.',
  };

  function showForm(next) {
    if (step !== next) input.value = '';
    step = next;
    const code = step === 'code';
    input.type = code ? 'text' : 'email';
    input.inputMode = code ? 'numeric' : 'email';
    input.autocomplete = code ? 'one-time-code' : 'email';
    input.maxLength = code ? 6 : 254;
    get('label').textContent = code ? 'OpenAI email code' : 'ChatGPT email';
    submit.textContent = code ? 'Verify email' : 'Continue with email';
    form.hidden = false;
    restart.hidden = !code;
  }

  async function connect(action, polling = false, restoring = 0) {
    if (!open || active || windowOpen) return;
    clearTimeout(approvalTimer);
    const value = action === 'check' ? '' : input.value.trim();
    if (action === 'code') input.value = '';
    if (!polling) {
      connection.textContent = action === 'email' ? 'Requesting sign-in from OpenAI…'
        : action === 'code' ? 'Verifying your code…' : 'Checking ChatGPT…';
    }
    const controller = new AbortController();
    active = controller;
    const timeout = setTimeout(() => controller.abort(), 60000);
    const slow = setTimeout(() => {
      connection.textContent = 'Still waiting for ChatGPT. This can take up to a minute.';
    }, 8000);
    section.setAttribute('aria-busy', 'true');
    signin.disabled = button.disabled = submit.disabled = input.disabled = restart.disabled = true;
    if (action !== 'check') submit.textContent = action === 'email' ? 'Requesting sign-in…' : 'Verifying…';
    let state;
    try {
      state = (await api.chatgptSession(action, value, controller.signal))?.state;
    } catch (error) {
      state = [401,403].includes(error?.status) ? 'reconnect' : 'unavailable';
    } finally {
      clearTimeout(timeout);
      clearTimeout(slow);
      active = null;
      section.setAttribute('aria-busy', 'false');
      signin.disabled = button.disabled = submit.disabled = input.disabled = restart.disabled = false;
    }
    if (!open) return;
    if (restoring > 0 && state === 'busy') {
      connection.textContent = 'Closing the sign-in window and reconnecting ChatGPT…';
      approvalTimer = setTimeout(() => connect('check', true, restoring - 1), 1000);
      return;
    }
    connection.textContent = messages[state] || messages.unavailable;
    connected = state === 'connected';
    button.textContent = state === 'approval' ? 'Check approval' : 'Check connection';
    form.hidden = true;
    restart.hidden = true;
    sync.hidden = !connected;
    status.hidden = !connected;
    const interactive = win.ChatHub.capabilities?.interactive_signin === true;
    signin.hidden = !interactive || connected || state === 'reconnect';
    if (connected) {
      input.value = '';
      win.dispatchEvent(new Event('chat-hub:chatgpt-connected'));
      check();
    } else if (interactive && state !== 'reconnect') {
      input.value = '';
      if (state === 'needs_sign_in' || state === 'challenge') {
        connection.textContent = 'Open a private server window to sign in with Google or OpenAI. Choose Done when you see your chats.';
      }
    } else if (state === 'challenge') {
      input.value = '';
      restart.hidden = false;
      button.textContent = 'Check sign-in status';
    } else if (state === 'approval') {
      input.value = '';
      restart.hidden = false;
      if (!polling) pollUntil = Date.now() + 120000;
      if (Date.now() < pollUntil) approvalTimer = setTimeout(() => connect('check', true), 4000);
      else connection.textContent = 'Still waiting for approval. Approve in the ChatGPT app, then check approval.';
    } else if (state !== 'reconnect') {
      const code = ['code','retry_code'].includes(state) || (step === 'code' && ['invalid','busy'].includes(state));
      showForm(code ? 'code' : 'email');
      if (code && action !== 'check') input.focus();
    }
  }

  async function check(refresh = false) {
    clearTimeout(timer);
    const current = ++generation;
    sync.disabled = true;
    status.textContent = 'Checking your ChatGPT library…';
    try {
      const result = await api.chatgptHistory(refresh);
      if (current !== generation || !connected) return;
      status.textContent = historyMessage(result);
      const running = ['listing','syncing'].includes(result.state);
      sync.disabled = running;
      if (result.saved && lastSaved !== result.saved) {
        win.dispatchEvent(new Event('chat-hub:history-updated'));
      }
      lastSaved = result.saved;
      if (running) timer = setTimeout(() => check(), 4000);
    } catch {
      if (current !== generation) return;
      sync.disabled = false;
      status.textContent = 'Could not check the ChatGPT library.';
    }
  }

  signin.addEventListener('click', async () => {
    if (!open || active || windowOpen || !win.ChatHub.capabilities?.interactive_signin) return;
    clearTimeout(approvalTimer);
    clearTimeout(timer);
    windowOpen = true;
    signin.disabled = button.disabled = true;
    input.value = '';
    let result;
    try {
      const {openSignin} = await import('./signin-window.js');
      if (open) result = await openSignin();
    } catch { result = 'failed'; }
    windowOpen = false;
    signin.disabled = button.disabled = false;
    if (!open) return;
    if (result === 'failed') {
      connection.textContent = 'Couldn’t open the server window. Close any other sign-in window and try again.';
    } else {
      connection.textContent = 'Reopening ChatGPT and checking your sign-in…';
      await connect('check', true, 30);
    }
  });
  button.addEventListener('click', () => connect('check'));
  form.addEventListener('submit', event => { event.preventDefault(); connect(step); });
  restart.addEventListener('click', () => {
    clearTimeout(approvalTimer);
    input.value = '';
    showForm('email');
    connection.textContent = messages.needs_sign_in;
    button.textContent = 'Check connection';
    input.focus();
  });
  sync.addEventListener('click', () => check(true));
  win.addEventListener('chat-hub:workspace-settings', event => {
    generation++;
    clearTimeout(timer);
    clearTimeout(approvalTimer);
    input.value = '';
    open = event.detail.open && win.ChatHub.capabilities?.chatgpt;
    if (!open && windowOpen) doc.getElementById('signin-window')?.close();
    if (open) {
      signin.hidden = !win.ChatHub.capabilities?.interactive_signin;
      status.hidden = sync.hidden = true;
      if (!active) form.hidden = restart.hidden = true;
      connect('check');
    }
  });
}

if (typeof window !== 'undefined' && window.ChatHub?.transport === 'http') {
  installChatGPTSettings(window, document);
}
