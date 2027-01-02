// Loaded only on explicit owner action. No screen data or input is persisted.
export function openSignin() {
  const get = name => document.getElementById('signin-' + name);
  const dialog = get('window'), screen = get('screen'), message = get('message');
  const done = get('done'), keyboard = get('keys'), mobile = get('mobile');
  const events = new AbortController();
  const on = (target, type, fn) => target.addEventListener(type, fn, {signal:events.signal});
  let client, connected = false;
  done.disabled = keyboard.disabled = true;
  message.textContent = 'Opening the private server browser…';
  dialog.showModal();
  return new Promise(resolve => {
    const loading = setTimeout(() => finish('failed'), 40000);
    function finish(reason) {
      if (events.signal.aborted) return;
      clearTimeout(loading);
      events.abort();
      mobile.value = '';
      mobile.blur();
      try { client?.disconnect(); } finally {
        screen.replaceChildren();
        dialog.style.removeProperty('height');
        dialog.close();
        resolve(reason);
      }
    }
    on(window, 'pagehide', () => finish('closed'));
    on(dialog, 'close', () => finish('closed'));
    on(dialog, 'cancel', event => { event.preventDefault(); finish('closed'); });
    on(dialog, 'keydown', event => event.stopPropagation());
    on(get('cancel'), 'click', () => finish('closed'));
    on(done, 'click', () => finish('done'));
    // Keep the screen visible above the phone keyboard. Forward individual
    // key events through noVNC, without clipboard sharing or a login form.
    if (window.visualViewport) {
      const resize = () => {
        dialog.style.height = Math.min(950, window.visualViewport.height) + 'px';
        dialog.style.top = window.visualViewport.offsetTop + 'px';
        dialog.style.bottom = 'auto';
      };
      on(window.visualViewport, 'resize', resize);
      resize();
    }
    on(keyboard, 'click', () => {
      mobile.value = ' ';
      mobile.focus({preventScroll:true});
      mobile.setSelectionRange(1,1);
    });
    on(mobile, 'paste', e => e.preventDefault());
    on(mobile, 'blur', () => { mobile.value = ''; });
    on(mobile, 'keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); client.sendKey(0xff0d, 'Enter'); }
    });
    on(mobile, 'input', e => {
      if (e.isComposing) return;
      if (e.inputType === 'deleteContentBackward') client.sendKey(0xff08, 'Backspace');
      else for (const char of (e.data || '')) {
        const point = char.codePointAt(0);
        client.sendKey(point <= 255 ? point : 0x01000000 | point, 'Unidentified');
      }
      mobile.value = ' ';
      mobile.setSelectionRange(1, 1);
    });
    import('/signin-assets/core/rfb.js').then(({default:RFB}) => {
      if (events.signal.aborted) return;
      client = new RFB(screen, 'wss://' + location.host + '/api/live/chatgpt/window');
      client.scaleViewport = true;
      client.resizeSession = false;
      on(client, 'connect', () => {
        connected = true;
        clearTimeout(loading);
        done.disabled = keyboard.disabled = false;
        message.textContent = 'Sign in here. Choose Done once your chats appear. This window closes after 10 minutes.';
        client.focus();
      });
      on(client, 'disconnect', () => finish(connected ? 'closed' : 'failed'));
    }).catch(() => finish('failed'));
  });
}
