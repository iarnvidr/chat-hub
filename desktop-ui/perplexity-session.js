if (window.ChatHub?.transport === 'http') {
  const form = document.getElementById('perplexity-connect');
  const status = document.getElementById('perplexity-status');
  const label = document.getElementById('perplexity-label');
  const check = document.getElementById('perplexity-check');
  const input = document.getElementById('perplexity-input');
  const submit = form.querySelector('button');
  let action = 'email';
  const messages = {
    connected:'Connected to Perplexity. Open New chat to start.',
    needs_sign_in:'Sign in to your Perplexity web account.',
    code:'Enter the verification code Perplexity emailed you.',
    retry_code:'Perplexity did not accept the code. Check it and try again.',
    cooldown:'Wait a minute before requesting another email.',
    invalid:'Check your entry and try again.',
    busy:'The browser is working on a conversation. Try again shortly.',
    unavailable:'Could not verify the Perplexity page. Check the connection again.',
    offline:'The server browser is offline or your Chat Hub session expired.',
  };
  async function connect(step) {
    if (check.disabled) return;
    check.disabled = submit.disabled = true;
    const value = step === 'check' ? '' : input.value.trim();
    input.value = '';
    input.disabled = true;
    status.textContent = step === 'check' ? 'Checking Perplexity…' : 'Waiting for Perplexity…';
    let state;
    try {
      ({state} = await window.ChatHub.session.perplexitySession(step, value));
    } catch { state = 'offline'; }
    check.disabled = submit.disabled = input.disabled = false;
    status.textContent = messages[state] || messages.unavailable;
    if (state === 'connected') window.dispatchEvent(new Event('chat-hub:perplexity-connected'));
    if (state === 'needs_sign_in') action = 'email';
    if (state === 'code' || state === 'retry_code') action = 'code';
    form.hidden = !['needs_sign_in','code','retry_code','invalid','cooldown'].includes(state);
    const code = action === 'code';
    input.type = code ? 'text' : 'email';
    input.inputMode = code ? 'numeric' : 'email';
    input.autocomplete = code ? 'one-time-code' : 'off';
    input.maxLength = code ? 10 : 254;
    label.textContent = code ? 'Perplexity verification code' : 'Perplexity email';
    submit.textContent = code ? 'Verify code' : 'Send email code';
    if (!form.hidden) input.focus();
  }
  check.addEventListener('click', () => connect('check'));
  form.addEventListener('submit', event => { event.preventDefault(); connect(action); });
  window.addEventListener('chat-hub:workspace-settings', event => {
    input.value = '';
    if (event.detail.open && window.ChatHub.capabilities?.perplexity) connect('check');
  });
}
