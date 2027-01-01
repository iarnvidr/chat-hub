const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(require.resolve('../desktop-ui/data.js'),'utf8').replaceAll('export function','function').replace('export async function','async function').replace('new URL(path, import.meta.url)','path')+'\nglobalThis.api={fixtureAdapter,normalizeSearch,normalizeList,httpBridge};';
const ctx=vm.createContext({document:{cookie:'chat_hub_csrf=synthetic-csrf'},fetch:async p=>({ok:true,json:async()=>JSON.parse(fs.readFileSync(path.resolve(__dirname,'../tests/fixtures/api-v1/'+p.split('/').pop()),'utf8'))})});vm.runInContext(source,ctx);const {fixtureAdapter,normalizeSearch,httpBridge}=ctx.api;
const apiFixture=name=>JSON.parse(fs.readFileSync(path.resolve(__dirname,'fixtures/api-v1/'+name),'utf8'));
test('search hits normalize to summaries without dropping hit metadata or nullable anchors',async()=>{const hit=normalizeSearch(JSON.parse(fs.readFileSync(path.resolve(__dirname,'fixtures/api-v1/search-page-1.json'),'utf8'))).items;assert.equal(hit[0].snippet,'println!("amber telescope");');assert.equal(hit[0].search_node_id,'n-a');assert.equal(hit[0].search_message_id,'msg-a');assert.equal(hit[0].search_leaf_node_id,'n-a');assert.equal(hit[0].selected_branch,true);assert.equal(hit[0].search_hit,true);});
test('list and detail fixture preserve normative contracts',async()=>{const a=fixtureAdapter(),page=await a.listConversations(),d=await a.getConversation('cv-a');assert.equal(page.items[0].id,'cv-a');assert.equal(d.selection.source_current_node_id,'n-a');assert.equal(d.selection.selected_node_id,'n-a');assert.equal(d.selection.thread_complete,true);assert.deepEqual(Array.from(d.branches,b=>[b.leaf_node_id,b.selected]),[['n-a',true],['n-b',false]]);});
test('HTTP bridge uses cookie sessions, CSRF headers, and JSON command bodies',async()=>{const calls=[];const bridge=httpBridge({fetchImpl:async(url,options)=>{calls.push({url,options});return{ok:true,status:200,json:async()=>({ok:true})};}});await bridge.login('synthetic-token');await bridge.invoke('list_conversations',{query:'example'});await bridge.capabilities();await bridge.logout();assert.deepEqual(calls.map(({url,options})=>[url,options.method,options.credentials,options.cache]),[['/api/session','POST','same-origin','no-store'],['/api/bridge/list_conversations','POST','same-origin','no-store'],['/api/capabilities',undefined,'same-origin','no-store'],['/api/session','DELETE','same-origin','no-store']]);assert.equal(calls[0].options.body,JSON.stringify({token:'synthetic-token'}));assert.equal(calls[1].options.body,JSON.stringify({args:{query:'example'}}));assert.equal(calls[1].options.headers['X-CSRF-Token'],'synthetic-csrf');assert.equal(calls[3].options.headers['X-CSRF-Token'],'synthetic-csrf');assert.equal(calls.every(call=>!call.url.includes('synthetic-token')),true);assert.equal(calls.every(call=>!('Authorization'in call.options.headers)),true);});
test('HTTP bridge rejects unsafe commands and exposes stable error codes',async()=>{const bridge=httpBridge({fetchImpl:async()=>({ok:false,status:401,json:async()=>({code:'unauthorized'})})});assert.throws(()=>bridge.invoke('../session'),error=>error.message==='invalid_command');await assert.rejects(()=>bridge.capabilities(),error=>error.code==='unauthorized'&&error.status===401);});
test('PWA auth and service worker keep private API data out of browser caches',()=>{const html=fs.readFileSync(require.resolve('../desktop-ui/index.html'),'utf8'),auth=fs.readFileSync(require.resolve('../desktop-ui/auth.js'),'utf8'),worker=fs.readFileSync(require.resolve('../desktop-ui/service-worker.js'),'utf8');assert.match(html,/type="password" autocomplete="current-password"/);assert.match(auth,/caps\.service_worker !== true/);assert.doesNotMatch(worker,/cache[s]?\.(put|open|match|add)/);assert.doesNotMatch(auth,/localStorage|sessionStorage/);});
test('alternate selection changes selected branch only',async()=>{const d=await fixtureAdapter().getConversation('cv-a','n-b');assert.equal(d.selection.source_current_node_id,'n-a');assert.equal(d.selection.selected_node_id,'n-b');});
test('fallback detail is served only for its matching conversation id',async()=>{const a=fixtureAdapter(),d=await a.getConversation('cv-b');assert.equal(d.conversation.id,'cv-b');assert.equal(d.conversation.title,'Synthetic fallback');await assert.rejects(a.getConversation('missing'),/not found/i);});
test('search grouping keeps saved sources and null versus string null distinct',async()=>{
  const {groupSearchConversations}=await import('../desktop-ui/search.js');
  const title={id:'logical',search_conversation_id:'copy-a',search_node_id:null};
  const rows=groupSearchConversations([title,
    {...title,search_node_id:'null'},
    {...title,search_conversation_id:'copy-b'},title]);
  assert.equal(rows.length,1);
  assert.deepEqual(rows[0].matching_hits.map(hit=>[hit.conversation_id,hit.node_id]),[
    ['copy-a',null],['copy-a','null'],['copy-b',null],
  ]);
});
test('import cancellation uses official fixture wrapper shape',()=>{const r=apiFixture('import-cancelled.json');assert.deepEqual(Object.keys(r),['cancelled','result']);assert.equal(r.cancelled,true);assert.equal(r.result,null);});
test('official import receipt preserves truncation and error fields',()=>{const r=apiFixture('import-result.json');assert.equal(r.errors[0].code,'invalid_conversation');assert.equal(r.errors_truncated,false);});
test('actual app uses normative search normalization and safe allowlisted errors',()=>{const app=fs.readFileSync(require.resolve('../desktop-ui/app.js'),'utf8');assert.match(app,/normalizeSearch/);assert.match(app,/safeError/);assert.doesNotMatch(app,/Could not load conversations: \$\{s\}/);});
test('provider session requests include the CSRF header', async () => {
  const headers = [];
  const bridge = httpBridge({fetchImpl:async (url, opts) => {
    headers.push(opts.headers['X-CSRF-Token']);
    return {ok:true, status:200, json:async () => ({state:'needs_sign_in'})};
  }});
  await bridge.chatgptSession('check');
  await bridge.perplexitySession('check');
  assert.deepEqual(headers,['synthetic-csrf','synthetic-csrf']);
});
