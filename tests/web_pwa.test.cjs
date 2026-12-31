const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

test('offline shell is generic, leaves API, login and other caches alone', async () => {
  const handlers = {}, deleted = [];
  let online = false;
  const response = {status:403};
  const origin = 'https://owner.test';
  vm.runInNewContext(fs.readFileSync(require.resolve('../desktop-ui/service-worker.js'), 'utf8'), {
    self: {location:{origin}, clients:{claim() {}}, addEventListener:(name, fn) => {handlers[name]=fn;}},
    caches: {delete:async key => deleted.push(key)}, URL, Response,
    fetch: async () => {if (!online) throw new Error('offline'); return response;},
  });
  let task;
  handlers.activate({waitUntil:value => {task=value;}});
  await task;
  assert.deepEqual(deleted, ['chat-hub-shell-v1']);
  const navigate = (url, method='GET') => {
    let value;
    handlers.fetch({request:{mode:'navigate',method,url},respondWith:promise => {value=promise;}});
    return value;
  };
  for (const path of ['/api/bridge/list_conversations','/api/live/perplexity','/auth/login','/other']) {
    assert.equal(navigate(origin + path),undefined);
  }
  assert.equal(navigate('https://different.test/'),undefined);
  assert.equal(navigate(origin + '/', 'POST'),undefined);
  const offline = await navigate(origin + '/?private=synthetic-secret');
  assert.equal(offline.status,503);
  assert.doesNotMatch(await offline.text(),/synthetic-secret/);
  online = true;
  assert.equal(await navigate(origin + '/'),response);
});

test('install icons exist in the declared sizes', () => {
  const manifest = JSON.parse(fs.readFileSync(require.resolve('../desktop-ui/manifest.webmanifest'),'utf8'));
  assert.equal(manifest.display,'standalone');
  for (const size of [192,512]) {
    const icon = manifest.icons.find(i=>i.sizes===size+'x'+size && i.type==='image/png');
    const data = fs.readFileSync(require.resolve('../desktop-ui/'+icon.src));
    assert.deepEqual([data.readUInt32BE(16),data.readUInt32BE(20)],[size,size]);
  }
});

test('only an exact Perplexity web thread may be saved by link', async () => {
  const {perplexityThread} = await import('../desktop-ui/continuation.js');
  const url = 'https://www.perplexity.ai/search/thread-8.x';
  assert.equal(perplexityThread(url+'?share=ignored'),'thread-8.x');
  assert.equal(perplexityThread(url.replace('/search/', '/session/')), 'thread-8.x');
  for (const bad of [url+'/x',url+'%2f',url+'..',url.replace('.ai/','.ai.example/'),url.replace('https','http')]) {
    assert.equal(perplexityThread(bad),null);
  }
});
