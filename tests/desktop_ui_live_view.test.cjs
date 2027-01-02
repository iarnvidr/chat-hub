const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const load = async () => import(require('node:url').pathToFileURL(require.resolve('../desktop-ui/live-stream.js')).href);

const live = (kind, messageId, delta = '', conversationId = null) =>
  ({type: 'live', event: {kind, messageId, delta, conversationId}});
const run = (reduceLive, state, ...actions) => actions.reduce(reduceLive, state);

test('ChatGPT sync distinguishes a confirmed cache from incomplete discovery', async () => {
  const {historyMessage} = await import('../desktop-ui/chatgpt-session.js');
  const counts = {discovered:21, saved:21, failed:0};
  assert.match(historyMessage({...counts,state:'incomplete'}), /verify the entire library/);
  assert.equal(historyMessage({...counts,state:'complete'}), '21 of 21 conversations saved.');
  assert.match(historyMessage({state:'needs_sign_in'}), /signed out/);
});

test('new chat guidance previews the instruction and rejects invalid domains and files', async () => {
  const {instruction, fileProblem} = await import('../desktop-ui/compose-options.js');
  assert.equal(instruction('', 'ignored'), '');
  assert.match(instruction('sites', 'A.org, docs.example.com'), /a.org, docs.example.com/);
  assert.equal(instruction('sites', 'https://example.com/a'), null);
  const file = {name:'file.PDF', size:123};
  assert.equal(fileProblem([file], '.pdf'), '');
  assert.ok(fileProblem([file,file], '.pdf'));
  assert.ok(fileProblem([{...file,size:8388609}], '.pdf'));
  assert.ok(fileProblem([file], '.txt'));
});

test('Perplexity reports observed activity and only claims saving after capture', async () => {
  const {perplexityStatus} = await load();
  const waiting = stage => perplexityStatus({state:'waiting', stage});
  assert.match(waiting('opening_thread'), /Opening/);
  assert.match(waiting('checking_session'), /session/);
  assert.match(waiting('submitted'), /Sent/);
  assert.match(waiting('searching'), /searching/);
  assert.match(waiting('reading_sources'), /sources/);
  assert.equal(waiting('private upstream text'), 'Waiting for Perplexity');
  assert.match(perplexityStatus({state:'streaming'}), /replying/);
  assert.match(perplexityStatus({state:'streaming',stage:'confirming'}), /Checking/);
  assert.match(perplexityStatus({state:'saving'}), /Saving/);
  assert.match(perplexityStatus({state:'streaming'}, true), /Reading/);
});

test('live view needs server mode with the live capability; provider view stays desktop-only', async () => {
  const {liveAvailable, providerViewAvailable} = await load();
  assert.equal(liveAvailable({transport: 'http', capabilities: {live: true}}), true);
  for (const input of [
    {transport: 'http', capabilities: {live: false}}, {transport: 'http', capabilities: {}}, {transport: 'http'},
    {transport: 'fixture', capabilities: {live: true}}, {native: true, transport: 'tauri', capabilities: {live: true}}, {},
  ]) assert.equal(liveAvailable(input), false);
  assert.equal(providerViewAvailable({native: true}), true);
  assert.equal(providerViewAvailable({capabilities: {provider_view: true}}), true);
  for (const input of [{capabilities: {provider_view: false, live: true}}, {capabilities: {}}, {}])
    assert.equal(providerViewAvailable(input), false);
});

test('stream deltas build the reply progressively and done requests a library reload', async () => {
  const {initialLive, reduceLive, needsLibraryReload, statusLine} = await load();
  let state = run(reduceLive, initialLive(), {type: 'sending', conversationId: null}, {type: 'sent'});
  assert.equal(statusLine(state), 'Sent. Waiting for the reply…');
  state = run(reduceLive, state, live('start', 'm1', '', 'c1'), live('delta', 'm1', 'Hel'), live('delta', 'm1', 'lo'));
  assert.deepEqual([state.phase, state.text, state.conversationId], ['streaming', 'Hello', 'c1']);
  assert.equal(needsLibraryReload(state), false);
  state = reduceLive(state, live('done', 'm1'));
  assert.equal(state.phase, 'done');
  assert.equal(state.text, 'Hello');
  assert.equal(needsLibraryReload(state), true);
  assert.equal(reduceLive(state, {type: 'settled', keepText: false}).text, '');
  assert.equal(reduceLive(state, {type: 'settled', keepText: true}).text, 'Hello');
  // A different message id starts a fresh reply.
  assert.equal(reduceLive(state, live('delta', 'm2', 'next')).text, 'next');
});

test('resync, interrupted streams, busy, sign-in and offline states have distinct handling', async () => {
  const {initialLive, reduceLive, needsLibraryReload, statusLine, rejectionCode} = await load();
  const base = run(reduceLive, initialLive(), live('delta', 'm1', 'x'));
  assert.equal(needsLibraryReload(reduceLive(base, {type: 'resync'})), true);
  const interrupted = reduceLive(base, live('error', 'm1'));
  assert.equal(interrupted.phase, 'interrupted');
  assert.equal(needsLibraryReload(interrupted), true);
  assert.equal(reduceLive(initialLive(), {type: 'rejected', code: 'busy'}).phase, 'busy');
  assert.match(statusLine(reduceLive(initialLive(), {type: 'rejected', code: 'busy'})), /busy/);
  const signIn = reduceLive(initialLive(), {type: 'status', state: 'needs_sign_in'});
  assert.match(statusLine(signIn), /signed out on the server/i);
  assert.match(statusLine(reduceLive(initialLive(), {type: 'status', state: 'offline'})), /offline/);
  assert.equal(reduceLive(initialLive(), {type: 'rejected', code: 'browser_unavailable'}).service, 'offline');
  assert.equal(rejectionCode({status: 409}), 'busy');
  assert.equal(rejectionCode({code: 'browser_unavailable'}), 'browser_unavailable');
  assert.equal(rejectionCode(new Error('x')), 'failed');
});

test('live text is bounded and malformed or oversized events are dropped', async () => {
  const {initialLive, reduceLive, parseLiveEvent, MAX_LIVE_CHARS} = await load();
  const long = 'a'.repeat(16_384);
  let state = initialLive();
  for (let i = 0; i < Math.ceil(MAX_LIVE_CHARS / long.length) + 2; i++) state = reduceLive(state, live('delta', 'm', long));
  assert.equal(state.text.length, MAX_LIVE_CHARS);
  const ok = {kind: 'delta', message_id: 'm', conversation_id: null, text_delta: 'hi'};
  assert.deepEqual({...parseLiveEvent(JSON.stringify(ok))}, {kind: 'delta', conversationId: null, messageId: 'm', delta: 'hi'});
  for (const bad of ['not json', 'null', '"x"', JSON.stringify({...ok, kind: 'other'}), JSON.stringify({...ok, message_id: 5}),
    JSON.stringify({...ok, text_delta: 'x'.repeat(16_385)}), JSON.stringify({...ok, conversation_id: 7})]) assert.equal(parseLiveEvent(bad), null);
});

test('prompt validation matches the server limits in bytes', async () => {
  const {promptProblem, MAX_PROMPT_BYTES} = await load();
  assert.equal(promptProblem('hello'), '');
  assert.notEqual(promptProblem('   '), '');
  assert.equal(promptProblem('a'.repeat(MAX_PROMPT_BYTES)), '');
  assert.notEqual(promptProblem('a'.repeat(MAX_PROMPT_BYTES + 1)), '');
  assert.notEqual(promptProblem('é'.repeat(MAX_PROMPT_BYTES / 2 + 1)), ''); // 2 bytes each
});

test('the stream connection forwards events, resyncs and reconnects with a reload', async () => {
  const {connectLiveStream} = await load();
  const sources = [];
  class FakeSource {
    constructor(url) { this.url = url; this.handlers = {}; this.closed = false; sources.push(this); }
    addEventListener(name, handler) { this.handlers[name] = handler; }
    close() { this.closed = true; }
  }
  const seen = [];
  const connection = connectLiveStream({EventSource: FakeSource, dispatch: action => seen.push(action)});
  const source = sources[0];
  assert.equal(source.url, '/api/live/stream');
  source.handlers.open();
  assert.deepEqual(seen, []); // first open is not a resync
  source.handlers.live({data: JSON.stringify({kind: 'delta', message_id: 'm', conversation_id: null, text_delta: 'a'})});
  source.handlers.live({data: 'garbage'});
  source.handlers.resync({data: '{}'});
  source.handlers.error();
  source.handlers.open();
  assert.deepEqual(seen.map(a => a.type === 'status' ? `status:${a.state}` : a.type),
    ['live', 'resync', 'status:offline', 'status:idle', 'resync']);
  connection.close();
  assert.equal(source.closed, true);
});

test('the web bridge sends prompts as CSRF-protected same-origin POSTs and reads status', async () => {
  const source = fs.readFileSync(require.resolve('../desktop-ui/data.js'), 'utf8')
    .replaceAll('export function', 'function').replace('export async function', 'async function')
    .replace('new URL(path, import.meta.url)', 'path') + '\nglobalThis.api={httpBridge};';
  const calls = [];
  const context = vm.createContext({
    document: {cookie: 'chat_hub_session=s; chat_hub_csrf=token123'},
    fetch: async (url, options) => { calls.push({url, options}); return {ok: true, status: 202, json: async () => ({accepted: true, job_id: 'j'})}; },
    URL,
  });
  vm.runInContext(source, context);
  const bridge = context.api.httpBridge({fetchImpl: context.fetch});
  assert.equal((await bridge.sendPrompt(null, 'hi')).accepted, true);
  await bridge.liveStatus();
  const [prompt, status] = calls;
  assert.equal(prompt.url, '/api/live/prompt');
  assert.equal(prompt.options.method, 'POST');
  assert.equal(prompt.options.credentials, 'same-origin');
  assert.equal(prompt.options.headers['X-CSRF-Token'], 'token123');
  assert.deepEqual(JSON.parse(prompt.options.body), {conversation_id: null, text: 'hi'});
  assert.equal(status.url, '/api/live/status');
  assert.equal(status.options.headers['X-CSRF-Token'], undefined);
  await bridge.startPerplexity('example-thread', null);
  await bridge.perplexityProgress('abc');
  assert.equal(calls[2].url, '/api/live/perplexity');
  assert.equal(calls[2].options.headers['X-CSRF-Token'], 'token123');
  assert.deepEqual(JSON.parse(calls[2].options.body), {slug:'example-thread', text:null});
  assert.equal(calls[3].url, '/api/live/perplexity/abc');
  assert.equal(calls[3].options.cache, 'no-store');
});
test('ChatGPT sign-in keeps the email form usable and offers a distinct verification step', async () => {
  const {installChatGPTSettings} = await import('../desktop-ui/chatgpt-session.js');
  const fields = {};
  const element = id => fields[id] ||= {
    hidden:true, value:'', addEventListener(name,fn){ this[name] = fn; },
    setAttribute(){}, focus(){}, querySelector(){return element('submit');},
  };
  const actions = [];
  let state = 'needs_sign_in';
  const win = Object.assign(element('window'), {ChatHub:{
    capabilities:{chatgpt:true},
    session:{
      async chatgptSession(action){ actions.push(action); return {state}; },
      async chatgptHistory(){ return {state:'complete',saved:0,discovered:0}; },
    },
  },dispatchEvent(){}});
  installChatGPTSettings(win, {getElementById:element});
  const flush = () => new Promise(resolve => setTimeout(resolve,0));
  win['chat-hub:workspace-settings']({detail:{open:true}});
  await flush();
  const form = element('chatgpt-connect'), input = element('chatgpt-input');
  const submit = () => form.submit({preventDefault(){}});
  assert.equal(form.hidden,false);
  assert.equal(element('chatgpt-sync').hidden,true);
  input.value = 'owner@example.test';
  state = 'email_failed';
  submit();
  assert.match(element('submit').textContent,/Requesting/);
  submit();
  await flush();
  assert.equal(form.hidden,false);
  assert.equal(input.value,'owner@example.test');
  state = 'challenge';
  submit();
  await flush();
  assert.equal(form.hidden,true);
  assert.match(element('chatgpt-status').textContent,/security check/);
  state = 'code';
  await element('chatgpt-check').click();
  assert.equal(input.value,'');
  assert.equal(input.inputMode,'numeric');
  input.value = '123456';
  state = 'connected';
  submit();
  await flush();
  assert.deepEqual(actions,['check','email','email','check','code']);
  assert.equal(input.value,'');
  assert.equal(form.hidden,true);
  assert.equal(element('chatgpt-sync').hidden,false);
  win.ChatHub.capabilities.interactive_signin = true;
  state = 'needs_sign_in';
  await element('chatgpt-check').click();
  assert.equal(form.hidden,true);
  assert.equal(element('chatgpt-signin').hidden,false);
  assert.match(element('chatgpt-status').textContent,/Google/);
  state = 'connected';
  await element('chatgpt-check').click();
  assert.equal(element('chatgpt-signin').hidden,true);
});
