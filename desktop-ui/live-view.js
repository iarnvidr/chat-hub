// Server-mode composer and live conversation view. Prompts go to the web
// server (which drives the headless browser); the reply is drawn from the
// observed stream deltas, then replaced by the saved conversation.
import {renderMarkdown} from './render.js';
import {chatgptConversationId, perplexityThread} from './continuation.js';
import {
  connectLiveStream, initialLive, liveAvailable, needsLibraryReload, promptProblem, reduceLive, rejectionCode, statusLine,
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
const isPerplexity = () => $('live-provider').value !== 'chatgpt';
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
  const body = $('live-output-body');
  body.replaceChildren();
  if (state.text) renderMarkdown(state.text, body);
  $('live-output').hidden = !state.text;
}

function render() {
  if (!isPerplexity()) $('live-status').textContent = statusLine(state);
  const save = $('live-provider').value === 'save';
  $('live-provider').hidden = !canUsePerplexity() || Boolean(target);
  $('live-provider').disabled = busy();
  $('live-text').placeholder = save ? 'https://www.perplexity.ai/search/…' :
    isPerplexity() ? 'Message Perplexity…' : 'Message ChatGPT…';
  $('live-send').textContent = save ? 'Save thread' : 'Send';
  $('live-send').disabled = busy();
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
  state = reduceLive(state, action);
  // A new chat becomes a continuing one as soon as ChatGPT names it.
  if (mode === 'new' && !target && UUID.test(state.conversationId || '')) target = state.conversationId;
  render();
  if (action.type !== 'settled' && needsLibraryReload(state)) reloadLibrary();
}

function openPanel(nextMode, nextTarget) {
  generation++;
  reloadTimers.forEach(clearTimeout);
  window.dispatchEvent(new Event('chat-hub:show-local'));
  document.body.classList.add('mobile-reader');
  $('live-provider').value = onlyPerplexity() || (nextTarget && current?.provider === 'perplexity') ? 'perplexity' : 'chatgpt';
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
  generation++;
  if (returnToList && mode === 'new') document.body.classList.remove('mobile-reader');
  mode = null;
  target = null;
  $('live-panel').hidden = true;
  if ($('reader').hidden) $('reader-empty').hidden = false;
}

async function refreshStatus() {
  if (isPerplexity()) return;
  try {
    const result = await window.ChatHub.session.liveStatus();
    dispatch({type: 'status', state: typeof result?.state === 'string' ? result.state : 'error'});
  } catch {
    dispatch({type: 'status', state: 'offline'});
  }
}

async function sendPerplexity(text) {
  const save = $('live-provider').value === 'save';
  const slug = save ? perplexityThread(text.trim()) : target;
  const status = $('live-status');
  if (save && !slug) {
    status.textContent = 'Paste a link starting with https://www.perplexity.ai/search/';
    return;
  }
  const active = generation;
  state = {...initialLive(), phase:'sending'};
  status.textContent = save ? 'Opening thread…' : 'Sending to Perplexity…';
  render();
  try {
    const {job_id} = await window.ChatHub.session.startPerplexity(slug, save ? null : text);
    for (let i = 0; i < 220; i++) {
      await new Promise(resolve => setTimeout(resolve, 1000));
      const result = await window.ChatHub.session.perplexityProgress(job_id);
      if (result.state === 'done') {
        $('search').dispatchEvent(new Event('input', {bubbles:true}));
        if (active === generation) {
          $('live-text').value = '';
          closePanel();
          window.dispatchEvent(new CustomEvent('chat-hub:open-conversation', {detail:{id:result.conversation_id}}));
        }
        return;
      }
      if (active !== generation) return; // the server finishes saving independently
      if (result.state === 'waiting') continue;
      if (result.state === 'streaming') {
        status.textContent = save ? 'Reading thread…' : 'Perplexity is replying…';
        state = {...state, phase:'streaming', text:result.answer};
        render();
        continue;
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
    if (active === generation) status.textContent = error?.status === 409
      ? 'Perplexity is busy. Try again in a moment.'
      : 'Connection lost. Check your library before sending again.';
  } finally {
    if (active === generation) { state = {...state, phase:'idle'}; render(); }
  }
}

async function send(event) {
  event.preventDefault();
  if (busy()) return;
  const text = $('live-text').value;
  const problem = promptProblem(text);
  if (problem) { $('live-status').textContent = problem; return; }
  if (isPerplexity()) return sendPerplexity(text);
  dispatch({type: 'sending', conversationId: target});
  try {
    await window.ChatHub.session.sendPrompt(target, text);
    $('live-text').value = '';
    dispatch({type: 'sent'});
  } catch (error) {
    dispatch({type: 'rejected', code: rejectionCode(error)});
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
    $('live-provider').querySelector('[value="chatgpt"]').remove();
    return;
  }
  connectLiveStream({EventSource: window.EventSource, dispatch});
  refreshStatus();
  setInterval(() => { if (!$('live-panel').hidden && !document.hidden) refreshStatus(); }, 20_000);
}

if (typeof document !== 'undefined' && $('live-panel')) {
  document.querySelectorAll('[data-live-new-chat]').forEach(button =>
    button.addEventListener('click', () => openPanel('new', null)));
  $('live-continue-chat').addEventListener('click', () => {
    const id = threadId();
    if (id) openPanel('continue', id);
  });
  $('live-provider').addEventListener('change', () => {
    $('live-status').textContent = '';
    state = initialLive();
    render();
    refreshStatus();
  });
  $('live-close').addEventListener('click', () => closePanel(true));
  $('connect-perplexity').addEventListener('click', () => {
    window.dispatchEvent(new Event('chat-hub:open-settings'));
    $('perplexity-settings').scrollIntoView({block:'center'});
  });
  window.addEventListener('chat-hub:perplexity-connected', () => {
    $('connect-perplexity').hidden = true;
    $('live-status').textContent = 'Connected to Perplexity.';
  });
  $('live-composer').addEventListener('submit', send);
  window.addEventListener('chat-hub:authenticated', start);
  start();
  window.addEventListener('chat-hub:conversation-loaded', event => {
    current = event.detail;
    if (started) showControls();
  });
  window.addEventListener('chat-hub:conversation-loading', event => {
    // Reloading the conversation being continued must not close its composer.
    if (mode && !(mode === 'continue' && event.detail?.id === continueLocalId)) closePanel();
  });
}
