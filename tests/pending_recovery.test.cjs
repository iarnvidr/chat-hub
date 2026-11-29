const test=require('node:test');
const assert=require('node:assert/strict');
const {pathToFileURL}=require('node:url');
const {resolve}=require('node:path');
// Import the actual ESM file; Bun rejects overlong data: module specifiers.
const modulePromise=import(pathToFileURL(resolve(__dirname,'../desktop-ui/pending-conversations.js')).href);
const KEY='chat-hub.pending-chatgpt-conversations.v1';
const ID='00000000-0000-0000-0000-000000000001';
const OTHER_ID='00000000-0000-0000-0000-000000000002';
const A='chatgpt:observed:'+'a'.repeat(64),B='chatgpt:observed:'+'b'.repeat(64);
function memory(){
  const values=new Map();
  return {getItem(key){return values.get(key)??null;},setItem(key,text){values.set(key,text);}};
}
function faultableStorage(durable){
  return {
    failReads:false,failWrites:false,writes:0,
    getItem(key){if(this.failReads)throw new Error('secret read path');return durable.getItem(key);},
    setItem(key,text){this.writes++;if(this.failWrites)throw new Error('secret write path');durable.setItem(key,text);},
  };
}

test('unknown navigation scope retains known ownership across restart',async()=>{
  const {createPendingConversationStore}=await modulePromise,storage=memory();
  const store=createPendingConversationStore(storage,()=>123);
  store.attachProviderConversation('tab',ID,A);
  store.attachProviderConversation('tab',ID,null);
  const reopened=createPendingConversationStore(storage);
  assert.equal(reopened.get('tab').account_scope,A);
  assert.equal(reopened.reconcileCaptured([{provider:'chatgpt',source_id:ID,account_scope:A}]),1);
});
test('exact saved duplicates reconcile but another account never does',async()=>{
  const {createPendingConversationStore}=await modulePromise,store=createPendingConversationStore(memory());
  store.attachProviderConversation('tab',ID,A);
  assert.equal(store.reconcileCaptured([{provider:'chatgpt',source_id:ID,account_scope:B}]),0);
  const saved={provider:'chatgpt',source_id:ID,account_scope:A};
  assert.equal(store.reconcileCaptured([saved,{...saved}]),1);
});
test('explicit scope conflicts cannot reassign pending ownership',async()=>{
  const {createPendingConversationStore}=await modulePromise,store=createPendingConversationStore(memory());
  store.attachProviderConversation('tab',ID,A);
  assert.equal(store.attachProviderConversation('tab',ID,B),null);
  assert.equal(store.setAccountScope('tab',B),false);
  assert.equal(store.get('tab').account_scope,A);
});
test('storage errors are visible while session metadata remains usable',async()=>{
  const {createPendingConversationStore}=await modulePromise;
  const store=createPendingConversationStore({getItem(){return null;},setItem(){throw new Error('secret path');}});
  store.attachProviderConversation('tab',ID,A);
  assert.equal(store.list().length,1);
  assert.equal(store.persistenceStatus().metadata_persisted,false);
  assert.equal(store.persistenceStatus().code,'pending_storage_unavailable');
  assert.ok(!JSON.stringify(store.persistenceStatus()).includes('secret'));
});
test('failed hydration preserves durable metadata and retries on the next attach',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const original=createPendingConversationStore(durable,()=>123).attachProviderConversation('a',ID,A);
  const originalBytes=durable.getItem(KEY);
  storage.failReads=true;
  const store=createPendingConversationStore(storage,()=>456);
  assert.equal(store.persistenceStatus().code,'pending_storage_unavailable');
  const attached=store.attachProviderConversation('b',OTHER_ID,B);
  assert.deepEqual(attached,{pending_id:'b',source_id:OTHER_ID,account_scope:B,created_at_ms:456});
  assert.deepEqual(store.get('b'),attached);
  assert.equal(storage.writes,0);
  assert.equal(durable.getItem(KEY),originalBytes);
  assert.equal(store.persistenceStatus().metadata_persisted,false);
  assert.equal(store.persistenceStatus().code,'pending_storage_unavailable');
  assert.doesNotMatch(JSON.stringify(store.persistenceStatus()),/secret/);

  const draft=store.createDraft('blank');
  storage.failReads=false;
  store.attachProviderConversation('b',OTHER_ID,B);
  assert.equal(storage.writes,1);
  assert.deepEqual(store.get('a'),original);
  assert.deepEqual(store.get('blank'),draft);
  assert.deepEqual(store.persistenceStatus(),{code:null,metadata_persisted:true,pending_count:2,unknown_scope_count:0});
  assert.deepEqual(createPendingConversationStore(storage).list(),[original,attached]);
});
test('recovery keeps a validated baseline when the replacement write fails',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const original=createPendingConversationStore(durable,()=>123).attachProviderConversation('a',ID,A);
  const originalBytes=durable.getItem(KEY);
  storage.failReads=true;
  const store=createPendingConversationStore(storage,()=>456);
  // The same provider UUID on a different account must remain a separate row.
  const attached=store.attachProviderConversation('b',ID,B);
  storage.failReads=false;
  storage.failWrites=true;
  store.attachProviderConversation('b',ID,B);
  assert.equal(storage.writes,1);
  assert.equal(durable.getItem(KEY),originalBytes);
  assert.equal(store.persistenceStatus().metadata_persisted,false);
  assert.equal(store.persistenceStatus().code,'pending_storage_unavailable');
  assert.doesNotMatch(JSON.stringify(store.persistenceStatus()),/secret/);

  storage.failReads=true;
  storage.failWrites=false;
  store.attachProviderConversation('b',ID,B);
  assert.equal(storage.writes,2);
  assert.equal(store.persistenceStatus().metadata_persisted,true);
  assert.deepEqual(createPendingConversationStore(durable).list(),[original,attached]);
});
test('recovery coalesces the same pending ID using whichever scope is known',async()=>{
  const {createPendingConversationStore}=await modulePromise;
  for(const [savedScope,sessionScope] of [[A,null],[null,A]]){
    const durable=memory(),storage=faultableStorage(durable);
    const original=createPendingConversationStore(durable,()=>123).attachProviderConversation('a',ID,savedScope);
    const merged={...original,account_scope:A};
    storage.failReads=true;
    const store=createPendingConversationStore(storage,()=>456);
    store.attachProviderConversation('a',ID,sessionScope);
    storage.failReads=false;
    assert.deepEqual(store.attachProviderConversation('a',ID,sessionScope),merged);
    assert.equal(storage.writes,1);
    assert.deepEqual(createPendingConversationStore(durable).list(),[merged]);
  }
});
test('recovery refuses conflicting identities under the same pending ID',async()=>{
  const {createPendingConversationStore}=await modulePromise;
  for(const [sourceId,scope] of [[ID,B],[OTHER_ID,A]]){
    const durable=memory(),storage=faultableStorage(durable);
    createPendingConversationStore(durable).attachProviderConversation('tab',ID,A);
    const originalBytes=durable.getItem(KEY);
    storage.failReads=true;
    const store=createPendingConversationStore(storage);
    const attached=store.attachProviderConversation('tab',sourceId,scope);
    storage.failReads=false;
    store.attachProviderConversation('tab',sourceId,scope);
    assert.equal(storage.writes,0);
    assert.equal(durable.getItem(KEY),originalBytes);
    assert.equal(store.persistenceStatus().metadata_persisted,false);
    assert.deepEqual(store.get('tab'),attached);
  }
});
test('recovery preserves a valid baseline when merging would exceed capacity',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const originalBytes=JSON.stringify(Array.from({length:1000},(_,i)=>({
    pending_id:`stored-${i}`,source_id:ID,account_scope:A,created_at_ms:i,
  })));
  durable.setItem(KEY,originalBytes);
  storage.failReads=true;
  const store=createPendingConversationStore(storage);
  const attached=store.attachProviderConversation('tab',OTHER_ID,B);
  storage.failReads=false;
  store.attachProviderConversation('tab',OTHER_ID,B);
  assert.equal(storage.writes,0);
  assert.equal(durable.getItem(KEY),originalBytes);
  assert.equal(store.persistenceStatus().code,'pending_capacity_exceeded');
  assert.equal(store.persistenceStatus().metadata_persisted,false);
  assert.deepEqual(store.get('tab'),attached);

  assert.equal(store.reconcileCaptured([{provider:'chatgpt',source_id:OTHER_ID,account_scope:B}]),1);
  assert.equal(storage.writes,1);
  assert.equal(durable.getItem(KEY),originalBytes);
  assert.equal(store.persistenceStatus().metadata_persisted,true);
});
test('recovery validates bytes obtained after a failed read',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const row={pending_id:'stored',source_id:ID,account_scope:A,created_at_ms:0};
  for(const input of ['', '{broken', JSON.stringify([{...row,source_id:[ID]}]),
      JSON.stringify([row,{...row,account_scope:B}])]){
    durable.setItem(KEY,input);
    storage.failReads=true;
    const store=createPendingConversationStore(storage);
    store.attachProviderConversation('tab',ID,A);
    storage.failReads=false;
    store.attachProviderConversation('tab',ID,A);
    assert.equal(storage.writes,0);
    assert.equal(durable.getItem(KEY),input);
    assert.equal(store.persistenceStatus().code,'pending_storage_invalid');
    assert.equal(store.persistenceStatus().metadata_persisted,false);
  }
});
test('capture reconciliation can recover the baseline without counting it as a removal',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const original=createPendingConversationStore(durable).attachProviderConversation('a',ID,A);
  storage.failReads=true;
  const store=createPendingConversationStore(storage);
  store.attachProviderConversation('b',OTHER_ID,B);
  storage.failReads=false;
  assert.equal(store.reconcileCaptured([{provider:'chatgpt',source_id:OTHER_ID,account_scope:B}]),1);
  assert.equal(store.persistenceStatus().metadata_persisted,true);
  assert.deepEqual(createPendingConversationStore(durable).list(),[original]);
});
test('corrupt stored data is not silently overwritten',async()=>{
  const {createPendingConversationStore}=await modulePromise;
  for(const input of ['{}','{broken']){
    let writes=0;
    const store=createPendingConversationStore({getItem(){return input;},setItem(){writes++;}});
    store.attachProviderConversation('tab',ID,A);
    assert.equal(store.persistenceStatus().code,'pending_storage_invalid');
    assert.equal(writes,0);
  }
});
test('invalid IDs and unknown account scope cannot claim persistence',async()=>{
  const {createPendingConversationStore}=await modulePromise,store=createPendingConversationStore(memory());
  assert.equal(store.attachProviderConversation('',ID,A),null);
  assert.equal(store.attachProviderConversation('x'.repeat(161),ID,A),null);
  store.attachProviderConversation('tab',ID,null);
  assert.equal(store.reconcileCaptured([{provider:'chatgpt',source_id:ID,account_scope:A}]),0);
  assert.equal(store.persistenceStatus().unknown_scope_count,1);
});

test('one refresh reconciles both recovered durable rows and session rows',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  createPendingConversationStore(durable).attachProviderConversation('a',ID,A);
  storage.failReads=true;
  const store=createPendingConversationStore(storage);
  store.attachProviderConversation('b',OTHER_ID,B);
  assert.equal(storage.writes,0);
  storage.failReads=false;
  const removed=store.reconcileCaptured([
    {provider:'chatgpt',source_id:ID,account_scope:A},
    {provider:'chatgpt',source_id:OTHER_ID,account_scope:B},
  ]);
  assert.deepEqual(store.list(),[]);
  assert.deepEqual(createPendingConversationStore(durable).list(),[]);
  assert.equal(storage.writes,1);
  assert.equal(removed,2);
  assert.equal(store.persistenceStatus().metadata_persisted,true);
});

test('refresh retries startup hydration even without session rows',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const original=createPendingConversationStore(durable).attachProviderConversation('a',ID,A);
  storage.failReads=true;
  const store=createPendingConversationStore(storage);
  storage.failReads=false;
  assert.equal(store.reconcileCaptured([
    {provider:'paseo-chatgpt',source_id:ID,account_scope:A},
    {provider:'chatgpt',source_id:ID,account_scope:B},
  ]),0);
  assert.deepEqual(store.list(),[original]);
  assert.equal(store.persistenceStatus().metadata_persisted,true);
  assert.deepEqual(createPendingConversationStore(durable).list(),[original]);
});

test('refresh alone can drop an already saved durable row after failed startup hydration',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  createPendingConversationStore(durable).attachProviderConversation('a',ID,A);
  storage.failReads=true;
  const store=createPendingConversationStore(storage);
  storage.failReads=false;
  assert.equal(store.reconcileCaptured([{provider:'chatgpt',source_id:ID,account_scope:A}]),1);
  assert.deepEqual(store.list(),[]);
  assert.deepEqual(createPendingConversationStore(durable).list(),[]);
});

test('recovery checks merge capacity after dropping a saved durable row',async()=>{
  const {createPendingConversationStore}=await modulePromise,durable=memory(),storage=faultableStorage(durable);
  const retained=Array.from({length:999},(_,i)=>({
    pending_id:`stored-${i}`,source_id:OTHER_ID,account_scope:A,created_at_ms:i,
  }));
  durable.setItem(KEY,JSON.stringify([{pending_id:'a',source_id:ID,account_scope:A,created_at_ms:0},...retained]));
  storage.failReads=true;
  const store=createPendingConversationStore(storage);
  const attached=store.attachProviderConversation('b',ID,B);
  storage.failReads=false;
  assert.equal(store.reconcileCaptured([{provider:'chatgpt',source_id:ID,account_scope:A}]),1);
  assert.equal(store.persistenceStatus().metadata_persisted,true);
  assert.deepEqual(store.list(),[...retained,attached]);
  assert.deepEqual(createPendingConversationStore(durable).list(),[...retained,attached]);
});
