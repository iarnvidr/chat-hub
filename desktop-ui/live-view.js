// Server-mode composer and live conversation view. Prompts go to the web
// server (which drives the headless browser); the reply is drawn from the
// observed stream deltas, then replaced by the saved conversation.
import {renderMarkdown} from './render.js';
import {createOptions} from './compose-options.js';
import {chatgptConversationId, perplexityThread} from './continuation.js';
import {
  connectLiveStream, initialLive, liveAvailable, needsLibraryReload, perplexityStatus, promptProblem, reduceLive, rejectionCode, statusLine,
} from './live-stream.js';

const $ = id => document.getElementById(id);
const UUID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
let state = initialLive();
let mode = null; // null | 'new' | 'continue'
let target = null; // ChatGPT conversation id, or null for a new chat
let current = null; // last saved conversation shown in the reader
let continueLocalId = null;
let drawTimer = null;
let reloadTimers = [];
let started = false;
let generation = 0;
let elapsedTimer, receiptTimer;
let follow = true;
let savedId = null;
let lastDrawn = '';
let provider = 'chatgpt', options;
const isPerplexity = () => provider === 'perplexity' || provider === 'save';
const handoff = () => provider === 'chatgpt' && onlyPerplexity();
const canUsePerplexity = () => window.ChatHub?.capabilities?.perplexity === true;
const onlyPerplexity = () => window.ChatHub?.capabilities?.perplexity_only === true;
function threadId() {
  if (canUsePerplexity() && current?.provider === 'perplexity') {
    return perplexityThread('https://www.perplexity.ai/search/' + current.source_id) === current.source_id
      ? current.source_id : null;
  }
  return onlyPerplexity() ? null : chatgptConversationId(current);
}

const available = () => liveAvailable({
  native: typeof window.__TAURI_INTERNALS__?.invoke === 'function',
  transport: window.ChatHub?.transport,
  capabilities: window.ChatHub?.capabilities,
});
const busy = () => ['sending', 'waiting', 'streaming'].includes(state.phase);

function drawOutput() {
  drawTimer = null;
  if (state.text === lastDrawn) return;
  lastDrawn = state.text;
  const body = $('live-output-body');
  body.replaceChildren();
  if (state.text) renderMarkdown(state.text, body);
  $('live-output').hidden = !state.text;
  followReply();
}

function followReply() {
  if (!follow || !$('live-panel').classList.contains('in-flight')) return;
  const reader = $('library-reader');
  reader.scrollTop = reader.scrollHeight;
}

function beginFeedback(text, save) {
  const startedAt = Date.now();
  follow = true;
  $('live-text').blur();
  $('live-question-body').textContent = save ? '' : text;
  $('live-question').hidden = save;
  $('live-panel').classList.add('in-flight');
  $('live-elapsed').hidden = false;
  const tick = () => {
    const seconds = Math.floor((Date.now() - startedAt) / 1000);
    $('live-elapsed').textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
  };
  tick();
  elapsedTimer = setInterval(tick, 1000);
  followReply();
}

function endFeedback() {
  clearInterval(elapsedTimer);
  $('live-panel').classList.remove('in-flight');
  $('live-elapsed').hidden = $('live-jump').hidden = $('live-question').hidden = true;
  $('live-question-body').textContent = '';
}

function render() {
  if (!isPerplexity() && !handoff()) $('live-status').textContent = statusLine(state);
  const save = provider === 'save';
  $('live-provider').hidden = !canUsePerplexity() || Boolean(target);
  for (const button of $('live-provider').children) {
    button.disabled = busy();
    button.setAttribute('aria-pressed', String(button.value === provider));
  }
  $('chatgpt-handoff').hidden = !handoff();
  $('chatgpt-open-settings').hidden = !window.ChatHub?.capabilities?.chatgpt || isPerplexity() || state.service !== 'needs_sign_in';
  options.show(mode === 'new' && !target && provider === 'perplexity');
  $('live-text').placeholder = save ? 'https://www.perplexity.ai/search/…' :
    isPerplexity() ? 'Message Perplexity…' : 'Message ChatGPT…';
  $('live-send').textContent = handoff() ? 'Copy & open ChatGPT' : save ? 'Save thread' : 'Send';
  $('live-send').disabled = busy() || (!isPerplexity() && !handoff() && state.service === 'needs_sign_in');
  $('live-text').readOnly = busy();
  $('live-target').textContent = save ? 'Perplexity thread link' : target ? 'Continuing this chat' : 'New chat';
  if (!drawTimer) drawTimer = setTimeout(drawOutput, 120); // throttle markdown re-rendering
}

function reloadLibrary() {
  reloadTimers.forEach(clearTimeout);
  // The capture writer saves the reply shortly after the stream ends.
  reloadTimers = [
    setTimeout(() => {
      if (mode === 'continue') window.dispatchEvent(new Event('chat-hub-capture-updated'));
      else $('search').dispatchEvent(new Event('input', {bubbles: true}));
    }, 1500),
    setTimeout(() => dispatch({type: 'settled', keepText: mode !== 'continue'}), 6000),
  ];
}

function dispatch(action) {
  if (isPerplexity()) return;
  if (action.type === 'live' && (!mode || !busy())) return;
  if (action.type === 'live' && target && action.event.conversationId && action.event.conversationId !== target) return;
  state = reduceLive(state, action);
  if (!busy() && $('live-panel').classList.contains('in-flight')) endFeedback();
  if (state.phase === 'done') $('live-text').value = '';
  // A new chat becomes a continuing one as soon as ChatGPT names it.
  if (mode === 'new' && !target && UUID.test(state.conversationId || '')) target = state.conversationId;
  render();
  if (action.type !== 'settled' && needsLibraryReload(state)) reloadLibrary();
}

function openPanel(nextMode, nextTarget) {
  if (mode && busy() && !$('live-panel').hidden) {
    follow = true;
    followReply();
    return;
  }
  generation++;
  reloadTimers.forEach(clearTimeout);
  window.dispatchEvent(new Event('chat-hub:show-local'));
  document.body.classList.add('mobile-reader');
  options.reset();
  provider = onlyPerplexity() || (nextTarget ? current?.provider === 'perplexity' : canUsePerplexity()) ? 'perplexity' : 'chatgpt';
  $('live-status').textContent = '';
  $('live-text').value = '';
  mode = nextMode;
  target = nextTarget;
  continueLocalId = nextMode === 'continue' ? current?.id ?? null : null;
  state = {...initialLive(), service: state.service};
  if (nextMode === 'new') {
    $('reader-empty').hidden = true;
    $('reader').hidden = true;
  }
  $('live-panel').hidden = false;
  render();
  refreshStatus();
  $('live-text').focus();
  $('live-panel').scrollIntoView({block:'nearest'});
}

function closePanel(returnToList = false) {
  options.reset();
  generation++;
  endFeedback();
  clearTimeout(drawTimer);
  drawTimer = null;
  lastDrawn = '';
  $('live-output-body').replaceChildren();
  $('live-output').hidden = true;
  $('connect-perplexity').hidden = true;
  if (returnToList && mode === 'new') document.body.classList.remove('mobile-reader');
  mode = null;
  target = null;
  $('live-panel').hidden = true;
  if ($('reader').hidden) $('reader-empty').hidden = false;
}

async function refreshStatus() {
  if (isPerplexity() || handoff()) return;
  try {
    const result = await window.ChatHub.session.liveStatus();
    dispatch({type: 'status', state: typeof result?.state === 'string' ? result.state : 'error'});
  } catch {
    dispatch({type: 'status', state: 'offline'});
  }
}

async function sendPerplexity(text, draft) {
  const save = provider === 'save';
  const slug = save ? perplexityThread(text.trim()) : target;
  const status = $('live-status');
  if (save && !slug) {
    status.textContent = 'Paste a Perplexity search or session link.';
    return;
  }
  const active = generation;
  state = {...initialLive(), phase:'sending'};
  status.textContent = save ? 'Opening thread…' : 'Contacting ChatHub…';
  $('connect-perplexity').hidden = true;
  beginFeedback(text, save);
  render();
  try {
    let settings;
    try { settings = await draft?.encode(); }
    catch {
      if (active === generation) status.textContent = 'Could not read the files. Reattach them and try again.';
      return;
    }
    if (active !== generation) return;
    const {job_id} = await window.ChatHub.session.startPerplexity(slug, save ? null : text, settings);
    if (active !== generation) return;
    state.phase = 'waiting';
    status.textContent = 'ChatHub received your request';
    const deadline = Date.now() + (settings && settings.mode !== 'search' ? 950_000 : 290_000);
    let failures = 0;
    while (Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, failures ? 1500 : 400));
      if (active !== generation) return;
      let result;
      try {
        result = await window.ChatHub.session.perplexityProgress(job_id);
        failures = 0;
      } catch (error) {
        if (active !== generation) return;
        // Only retry progress reads. Never repeat the original prompt.
        if (++failures > 3 || (error?.status >= 400 && error.status < 500)) throw error;
        status.textContent = 'Reconnecting to the reply…';
        continue;
      }
      if (active !== generation) return;
      if (result.state === 'done') {
        $('search').dispatchEvent(new Event('input', {bubbles:true}));
        $('live-text').value = '';
        savedId = result.conversation_id;
        const scroll = follow ? null : $('library-reader').scrollTop;
        closePanel();
        window.dispatchEvent(new CustomEvent('chat-hub:open-conversation', {detail:{id:savedId, replyScroll:scroll}}));
        return;
      }
      if (['waiting', 'streaming', 'saving'].includes(result.state)) {
        const label = perplexityStatus(result, save);
        if (status.textContent !== label) status.textContent = label;
        if (result.answer && result.answer !== state.text) {
          state = {...state, phase:'streaming', text:result.answer};
          render();
        }
        continue;
      }
      if (result.state === 'options_unavailable') {
        status.textContent = 'Nothing sent. Check the refreshed options and choose again.';
        options.reload();
        return;
      }
      if (result.state === 'upload_failed') {
        status.textContent = 'File upload unconfirmed. Your message was not sent. Check your files and retry.';
        return;
      }
      if (result.state === 'needs_sign_in') {
        status.textContent = 'Connect Perplexity in Settings, then send again.';
        $('connect-perplexity').hidden = false;
        return;
      }
      break;
    }
    if (active === generation) status.textContent = 'Could not confirm capture. Check the thread before sending again.';
  } catch (error) {
    if (active === generation) status.textContent = error?.status === 413
      ? 'Upload too large. Remove files or use smaller ones.'
      : error?.status === 409
      ? 'Perplexity is busy. Try again in a moment.'
      : 'Connection lost. Check your library before sending again.';
  } finally {
    if (active === generation) {
      endFeedback();
      state = {...state, phase:'idle'};
      render();
      if (follow) status.scrollIntoView({block:'nearest'});
    }
  }
}

async function send(event) {
  event.preventDefault();
  if (busy()) return;
  const text = $('live-text').value;
  const problem = promptProblem(text);
  if (problem) { $('live-status').textContent = problem; return; }
  if (handoff()) {
    const active = generation;
    try {
      await navigator.clipboard.writeText(text);
      if (!handoff() || active !== generation) return;
      $('live-status').textContent = 'Copied. If the tab didn’t open, use the ChatGPT link below.';
      window.open('https://chatgpt.com/', '_blank', 'noopener,noreferrer');
    } catch {
      if (!handoff() || active !== generation) return;
      $('live-text').select();
      $('live-status').textContent = 'Copy the selected prompt, then use the ChatGPT link below.';
    }
    return;
  }
  if (isPerplexity()) {
    const draft = provider === 'perplexity' && !target ? options.prepare(text) : null;
    const error = draft?.error || promptProblem(draft?.text ?? text);
    if (error) { $('live-status').textContent = error; return; }
    return sendPerplexity(draft?.text ?? text, draft);
  }
  const active = generation;
  beginFeedback(text, false);
  dispatch({type: 'sending', conversationId: target});
  try {
    await window.ChatHub.session.sendPrompt(target, text);
    if (active !== generation) return;
    if (state.phase === 'sending') dispatch({type:'sent'});
    // Only poll status. A lost stream must never cause a duplicate send.
    let failures = 0;
    while (active === generation && busy()) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      if (active !== generation || !busy()) return;
      let result;
      try { result = await window.ChatHub.session.liveStatus(); failures = 0; }
      catch { if (++failures < 3) continue; }
      if (active !== generation || !busy()) return;
      if (result?.state === 'busy') continue;
      if (result?.state === 'needs_sign_in') dispatch({type:'status',state:'needs_sign_in'});
      dispatch({type:'resync'});
      return;
    }
  } catch (error) {
    if (active === generation) dispatch({type: 'rejected', code: rejectionCode(error)});
  }
}

function showControls() {
  document.querySelectorAll('[data-live-new-chat]').forEach(button => { button.hidden = false; });
  const id = threadId();
  $('live-continue-chat').hidden = !(available() && id);
}

function start() {
  if (started || !available()) return;
  started = true;
  showControls();
  if (onlyPerplexity()) {
    $('live-provider').querySelector('[value="chatgpt"]').textContent = 'ChatGPT ↗';
    return;
  }
  connectLiveStream({EventSource: window.EventSource, dispatch});
  refreshStatus();
  setInterval(() => { if (!$('live-panel').hidden && !document.hidden) refreshStatus(); }, 20_000);
}

if (typeof document !== 'undefined' && $('live-panel')) {
  options = createOptions();
  const reader = $('library-reader');
  reader.addEventListener('scroll', () => {
    if (!$('live-panel').classList.contains('in-flight')) return;
    follow = reader.scrollHeight - reader.scrollTop - reader.clientHeight < 48;
    $('live-jump').hidden = follow;
  }, {passive:true});
  $('live-jump').addEventListener('click', () => {
    follow = true;
    $('live-jump').hidden = true;
    followReply();
  });
  document.querySelectorAll('[data-live-new-chat]').forEach(button =>
    button.addEventListener('click', () => openPanel('new', null)));
  $('live-continue-chat').addEventListener('click', () => {
    const id = threadId();
    if (id) openPanel('continue', id);
  });
  $('live-provider').addEventListener('click', event => {
    if (busy() || !event.target.matches('button') || provider === event.target.value) return;
    provider = event.target.value;
    $('connect-perplexity').hidden = true;
    $('live-status').textContent = '';
    state = initialLive();
    render();
    refreshStatus();
  });
  $('live-close').addEventListener('click', () => closePanel(true));
  $('chatgpt-open-settings').addEventListener('click', () => {
    window.dispatchEvent(new Event('chat-hub:open-settings'));
    $('chatgpt-settings').scrollIntoView({block:'center'});
  });
  window.addEventListener('chat-hub:chatgpt-connected', () => {
    if (!isPerplexity()) dispatch({type:'status', state:'idle'});
  });
  $('connect-perplexity').addEventListener('click', () => {
    window.dispatchEvent(new Event('chat-hub:open-settings'));
    $('perplexity-settings').scrollIntoView({block:'center'});
  });
  window.addEventListener('chat-hub:perplexity-connected', () => {
    options.reload();
    $('connect-perplexity').hidden = true;
    $('live-status').textContent = 'Connected to Perplexity.';
  });
  $('live-composer').addEventListener('submit', send);
  window.addEventListener('chat-hub:authenticated', start);
  start();
  window.addEventListener('chat-hub:conversation-loaded', event => {
    current = event.detail;
    if (started) showControls();
    if (savedId && current.id === savedId) {
      savedId = null;
      $('live-receipt').hidden = false;
      $('live-receipt').textContent = '✓ Saved to your library';
      receiptTimer = setTimeout(() => { $('live-receipt').hidden = true; }, 5000);
    }
  });
  window.addEventListener('chat-hub:conversation-loading', event => {
    clearTimeout(receiptTimer);
    $('live-receipt').hidden = true;
    if (savedId !== event.detail?.id) savedId = null;
    // Reloading the conversation being continued must not close its composer.
    if (mode && !(mode === 'continue' && event.detail?.id === continueLocalId)) closePanel();
  });
}
