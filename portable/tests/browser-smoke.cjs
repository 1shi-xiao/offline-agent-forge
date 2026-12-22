/* Dependency-free UI contract smoke checks. Run: node portable/tests/browser-smoke.cjs */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ui = path.join(__dirname, '..', 'ui');
const html = fs.readFileSync(path.join(ui, 'index.html'), 'utf8');
const source = fs.readFileSync(path.join(ui, 'app.js'), 'utf8');
const markdown = fs.readFileSync(path.join(ui, 'markdown.js'), 'utf8');
const css = fs.readFileSync(path.join(ui, 'styles.css'), 'utf8');
assert(!/https?:\/\/|@import/i.test(html + css), 'All page assets must be local');
assert(!/<script[^>]*>\s*[^<\s]/i.test(html), 'CSP-compatible external JS only');
assert(!/\b(?:localStorage|sessionStorage|innerHTML|eval)\b/.test(source), 'No persisted token or HTML evaluation');
for (const id of ['setup-panel','setup-form','setup-url','setup-model','setup-key','setup-allow-code','setup-submit','setup-error']) {
  assert(html.includes('id="' + id + '"'), 'First-run configuration control: ' + id);
}
for (const id of ['model-settings','setup-cancel','setup-stream','setup-clear-key','setup-context-window','setup-max-output','context-budget','token-usage','workspace-path','workspace-pick','workspace-apply','workspace-current']) {
  assert(html.includes('id="' + id + '"'), 'Workbench configuration control: ' + id);
}
assert(!/<input[^>]+id="setup-allow-code"[^>]+checked/.test(html), 'Code permission requires explicit opt-in');

function harness(hash = '#token=fixture%2Dtoken') {
  const elements = {}, requests = [], timers = [], saved = [], urls = [], confirmations = [];
  let confirmation = true;
  let nextTimer = 0;
  function element(tag = 'div') {
    return {tagName:tag.toUpperCase(), children:[], attributes:{}, listeners:{}, value:'', textContent:'', disabled:false, hidden:false, className:'', scrollHeight:200, scrollTop:0,
      appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
      removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
      get firstChild() { return this.children[0] || null; },
      setAttribute(k,v) { this.attributes[k] = v; if (k === 'hidden') this.hidden = true; },
      removeAttribute(k) { delete this.attributes[k]; if (k === 'hidden') this.hidden = false; },
      addEventListener(k,v) { this.listeners[k] = v; },
      focus() {}, click() { if (this.listeners.click) this.listeners.click({preventDefault(){}}); },
      fire(k) { if (this.listeners[k]) this.listeners[k].call(this,{preventDefault(){}, keyCode:0}); }
    };
  }
  for (const match of html.matchAll(/id="([^"]+)"/g)) elements[match[1]] = element();
  const document = {getElementById:id => elements[id], querySelectorAll:() => Object.values(elements), createElement:element, createTextNode:t => ({textContent:t}), body:element('body')};
  function XHR() { this.headers = {}; this.responseType = ''; this.timeout = 0; }
  XHR.prototype.open = function(method,url) { this.method = method; this.url = url; };
  XHR.prototype.setRequestHeader = function(k,v) { this.headers[k] = v; };
  XHR.prototype.send = function(body) { this.body = body; requests.push(this); };
  XHR.prototype.getResponseHeader = function() { return null; };
  XHR.prototype.respond = function(payload,status = 200) {
    this.status = status; this.readyState = 4; this.responseText = JSON.stringify(payload);
    this.response = this.responseType === 'blob' ? {fixtureBlob:true} : this.responseText;
    if (this.onload) this.onload(); else this.onreadystatechange();
  };
  const location = {hash, pathname:'/', search:''};
  const history = {replaceState(a,b,url) { urls.push(url); location.hash = ''; }};
  const navigator = {msSaveOrOpenBlob(blob,name) { saved.push(name); }};
  const context = {document, XMLHttpRequest:XHR, Blob:function(){}, JSON, location, history, navigator, confirm(message){confirmations.push(message);return confirmation;}, setTimeout(fn,ms) { const id = ++nextTimer; timers.push({fn,ms,id}); return id; }, clearTimeout(id){ const i = timers.findIndex(t => t.id === id); if (i >= 0) timers.splice(i,1); }, URL:{createObjectURL(){return 'blob:fixture';}, revokeObjectURL(){}}, console};
  context.window = context;
  vm.runInNewContext(markdown,context,{filename:'markdown.js'});
  vm.runInNewContext(source,context,{filename:'app.js'});
  const api = (part) => { const i = requests.findIndex(x => x.url.includes(part)); assert(i >= 0, 'Missing request: ' + part); return requests.splice(i,1)[0]; };
  const tick = () => { assert(timers.length); const timer = timers.shift(); assert(timer.ms <= 1000, 'Poll interval <= one second'); timer.fn(); };
  const text = node => node.textContent + (node.children || []).map(text).join('');
  return {elements, requests, timers, saved, urls, api, tick, text, confirmations, rejectExit(){confirmation=false;}};
}

const gated = harness();
gated.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:true,sessions:[],defaultWorkspace:'',defaultWorkspaceReady:false});
assert.equal(gated.elements['task-input'].disabled,true, 'Cannot even type before selecting a folder');
assert.equal(gated.elements['send-button'].disabled,true);
assert.equal(gated.elements['new-task'].disabled,true);
assert.equal(gated.elements['workspace-pick'].disabled,false, 'Folder selection stays available');
gated.elements['task-input'].value='bypass disabled input';
gated.elements['task-form'].fire('submit');
assert.equal(gated.requests.length,0, 'Forced submit without a folder makes no request');
gated.elements['workspace-pick'].click();
gated.api('/v1/workspace/pick').respond({cancelled:true,workspace:''});
assert.equal(gated.elements['task-input'].disabled,true, 'Cancel does not authorize a default folder');
gated.elements['workspace-pick'].click();
gated.api('/v1/workspace/pick').respond({cancelled:false,workspace:'D:\\missing'});
gated.api('/v1/workspace').respond({error:{kind:'workspace_unavailable',message:'Missing folder'}},409);
assert.equal(gated.elements['task-input'].disabled,true, 'Invalid folder cannot unlock input');
gated.elements['workspace-path'].value='D:\\用户项目';
gated.elements['workspace-apply'].click();
gated.api('/v1/workspace').respond({workspace:'D:\\用户项目'});
assert.equal(gated.elements['task-input'].disabled,false, 'Successful explicit application unlocks input');
gated.elements['workspace-path'].value='D:\\not-applied';
gated.elements['workspace-path'].fire('input');
assert.equal(gated.elements['task-input'].disabled,true, 'An unapplied path draft relocks input');

const h = harness();
assert.deepEqual(h.urls, ['/'], 'Fragment removed immediately');
const app = h.api('/v1/app');
assert.equal(app.headers.Authorization, 'Bearer fixture-token');
app.respond({defaultWorkspace:'D:\\已选项目',defaultWorkspaceReady:true,model:{base_url:'http://intranet.test/v1',id:'local-model'},runtime:{python:'3.7.9',modules:{docx:{available:true,version:'0.8.11'}}},allowCode:true,dataDir:'D:\\任务数据',sessions:[]});
assert.equal(h.elements['send-button'].disabled,false);
h.elements['task-input'].value = 'Create a report';
h.elements['task-form'].fire('submit');
h.api('/v1/sessions').respond({workspace:'D:\\已选项目',workspaceReady:true,sessionId:'a'.repeat(32)},201);
h.api('/messages').respond({state:'running'},202);
assert.equal(h.elements['send-button'].disabled,true);
assert.equal(h.elements['session-select'].disabled,true);
const payload = '<img src=x onerror=alert(1)> literal';
h.api('/events?after=0').respond({events:[{seq:1,type:'message',data:{message:{role:'user',content:'Create a report'}}},{seq:2,type:'model.request',data:{attempt:1,messages:2}},{seq:3,type:'message',data:{message:{role:'assistant',content:payload}}},{seq:4,type:'tool.result',data:{result:{exitCode:7,stdout:'tool text',stderr:'bad exit',errorKind:null}}}]});
h.api('/v1/sessions/' + 'a'.repeat(32)).respond({state:'running',busy:true,lastSeq:4,artifacts:[],workspace:'D:\\已选项目',workspaceSelected:true,workspaceReady:true});
assert(h.text(h.elements.messages).includes(payload), 'Model HTML remains text');
assert(h.text(h.elements.timeline).includes('7'), 'Actual exit code shown');
h.elements['cancel-button'].click();
h.api('/cancel').respond({cancelRequested:true,state:'cancel_requested'});
assert.equal(h.elements['send-button'].disabled,true, 'Cancel waits for actual idle status');
h.tick();
h.api('/events?after=4').respond({events:[{seq:5,type:'turn.end',data:{state:'cancelled'}}]});
h.api('/v1/sessions/' + 'a'.repeat(32)).respond({state:'cancelled',busy:false,lastSeq:5,artifacts:[{path:'报告.docx',bytes:123}],workspace:'D:\\已选项目',workspaceSelected:true,workspaceReady:true});
assert.equal(h.elements['send-button'].disabled,false);
function findButton(node) { if (node.tagName === 'BUTTON') return node; for (const child of node.children) { const result = findButton(child); if (result) return result; } }
findButton(h.elements['artifact-list']).click();
const download = h.api('/artifacts/');
assert.equal(download.responseType,'blob');
assert.equal(download.headers.Authorization,'Bearer fixture-token');
assert(!download.url.includes('token'));
download.respond({});
assert.deepEqual(h.saved,['报告.docx']);
h.elements['task-input'].value = 'Follow up';
h.elements['task-form'].fire('submit');
assert(!h.requests.some(x => x.url === '/v1/sessions'), 'Follow-up keeps session');
h.api('/messages').respond({state:'running'},202);
h.api('/events?after=5').respond({error:{kind:'temporary',message:'retry events'}},503);
h.tick();
h.api('/events?after=5').respond({events:[{seq:6,type:'message',data:{message:{role:'user',content:'Follow up'}}}]});
h.api('/v1/sessions/' + 'a'.repeat(32)).respond({state:'failed',busy:false,lastSeq:6,error:{kind:'model_error',message:'actual model failure'},artifacts:[],workspace:'D:\\已选项目',workspaceSelected:true,workspaceReady:true});
assert(h.text(h.elements['task-error']).includes('actual model failure'));
const fresh = harness('');
assert.equal(fresh.requests.length,0, 'Refresh without token does not call API');
assert.equal(fresh.elements['auth-panel'].hidden,false);
fresh.elements['local-token'].value = 'new-token';
fresh.elements['auth-form'].fire('submit');
assert.equal(fresh.elements['local-token'].value,'', 'Password value cleared');
assert.equal(fresh.api('/v1/app').headers.Authorization,'Bearer new-token');
const malformed = harness('#token=%INVALID');
assert.deepEqual(malformed.urls,['/'], 'Even malformed token fragments are removed');
const restored = harness();
restored.api('/v1/app').respond({model:{id:'fixture',base_url:'http://intranet.test'},runtime:{},allowCode:false,dataDir:'D:\\data',sessions:[{sessionId:'b'.repeat(32)}]});
restored.api('/events?after=0').respond({events:[]});
restored.api('/v1/sessions/' + 'b'.repeat(32)).respond({state:'idle',busy:false,lastSeq:0,artifacts:[],workspace:'D:\\已选项目',workspaceSelected:true,workspaceReady:true});
restored.tick();
restored.api('/events?after=0').respond({events:[]});
const staleStatus = restored.api('/v1/sessions/' + 'b'.repeat(32));
restored.elements['task-input'].value = 'A new turn';
restored.elements['task-form'].fire('submit');
restored.api('/messages').respond({state:'running'},202);
staleStatus.respond({state:'idle',busy:false,lastSeq:0,artifacts:[],workspace:'D:\\已选项目',workspaceSelected:true,workspaceReady:true});
assert.equal(restored.elements['send-button'].disabled,true, 'Old idle poll cannot unlock active turn');
assert(restored.requests.some(x => x.url.includes('/events?after=0')), 'Submit polls a fresh generation immediately');
const firstRun = harness();
firstRun.api('/v1/app').respond({configured:false,dataDir:'D:\\data',sessions:[]});
assert.equal(firstRun.elements['setup-panel'].hidden,false, 'First run presents actual setup');
assert.equal(firstRun.elements['send-button'].disabled,true, 'No tasks before setup');
assert.equal(firstRun.elements['new-task'].disabled,true);
assert.equal(firstRun.elements['setup-url'].value,'', 'No model URL prefilled');
assert.equal(firstRun.elements['setup-model'].value,'', 'No model ID prefilled');
firstRun.elements['setup-url'].value = 'http://intranet.local/v1';
firstRun.elements['setup-model'].value = 'exact-model-id';
firstRun.elements['setup-key'].value = 'secret-api-key';
firstRun.elements['setup-allow-code'].checked = false;
firstRun.elements['setup-form'].fire('submit');
const setupRequest = firstRun.api('/v1/setup');
assert.equal(setupRequest.headers.Authorization,'Bearer fixture-token');
assert.deepEqual(JSON.parse(setupRequest.body),{base_url:'http://intranet.local/v1',model_id:'exact-model-id',api_key:'secret-api-key',allow_code_execution:false,allow_shell_execution:false,lazy_tool_schemas:true,stream:true,clear_api_key:false,context_window:32768,max_output_tokens:4096});
assert.equal(firstRun.elements['setup-submit'].disabled,true, 'Setup is serialized');
assert.equal(firstRun.elements['setup-key'].value,'', 'Model API key field cleared after request');
assert(!firstRun.text(firstRun.elements['setup-panel']).includes('secret-api-key'), 'API key never echoed');
setupRequest.respond({configured:true});
firstRun.api('/v1/app').respond({configured:true,model:{id:'exact-model-id',base_url:'http://intranet.local/v1'},runtime:{},allowCode:false,dataDir:'D:\\data',sessions:[]});
assert.equal(firstRun.elements['setup-panel'].hidden,true);
assert.equal(firstRun.elements['send-button'].disabled,true, 'Model configuration alone must not unlock tasks');
assert(firstRun.text(firstRun.elements['code-setting']).includes('已关闭'));
const badSetup = harness();
badSetup.api('/v1/app').respond({configured:false,dataDir:'D:\\data',sessions:[]});
badSetup.elements['setup-form'].fire('submit');
assert.equal(badSetup.requests.length,0, 'Empty settings stay local until completed');
assert.equal(badSetup.elements['setup-error'].hidden,false);
badSetup.elements['setup-url'].value = 'invalid-url';
badSetup.elements['setup-model'].value = 'real-id';
badSetup.elements['setup-key'].value = 'do-not-echo';
badSetup.elements['setup-allow-code'].checked = true;
badSetup.elements['setup-form'].fire('submit');
const rejectedSetup = badSetup.api('/v1/setup');
assert.equal(JSON.parse(rejectedSetup.body).allow_code_execution,true, 'Explicit code consent reaches backend');
rejectedSetup.respond({error:{kind:'invalid_config',message:'Provide a valid HTTP model URL'}},400);
assert.equal(badSetup.elements['setup-key'].value,'', 'Rejected setup also clears API key');
assert.equal(badSetup.elements['setup-panel'].hidden,false);
assert.equal(badSetup.elements['send-button'].disabled,true);
assert.equal(badSetup.elements['setup-submit'].disabled,false);
assert(badSetup.text(badSetup.elements['setup-error']).includes('invalid_config'));
assert(!badSetup.text(badSetup.elements['setup-panel']).includes('do-not-echo'));
function configuring() {
  const instance = harness();
  const infoRequest = instance.api('/v1/app');
  assert.equal(infoRequest.timeout,10000, 'Normal metadata timeout remains ten seconds');
  infoRequest.respond({configured:false,dataDir:'D:\\data',sessions:[]});
  instance.elements['setup-url'].value = 'http://intranet.local/v1';
  instance.elements['setup-model'].value = 'id';
  instance.elements['setup-key'].value = 'transient-secret';
  instance.elements['setup-form'].fire('submit');
  const save = instance.api('/v1/setup');
  assert.equal(save.timeout,30000, 'Local runtime setup has a larger bounded timeout');
  return {instance,save};
}
const ambiguous = configuring();
ambiguous.save.ontimeout();
assert.equal(ambiguous.instance.elements['setup-submit'].disabled,true, 'Reconciliation holds setup lock');
assert.equal(ambiguous.instance.elements['send-button'].disabled,true, 'Reconciliation cannot unlock chat early');
assert.equal(ambiguous.instance.elements['setup-key'].value,'');
ambiguous.instance.api('/v1/app').respond({configured:true,model:{id:'id',base_url:'http://intranet.local/v1'},runtime:{},allowCode:false,dataDir:'D:\\data',sessions:[]});
assert.equal(ambiguous.instance.elements['setup-panel'].hidden,true, 'Committed setup discovered after timeout');
assert.equal(ambiguous.instance.elements['send-button'].disabled,true);
ambiguous.save.respond({error:{kind:'already_configured',message:'Already configured'}},409);
assert.equal(ambiguous.instance.elements['send-button'].disabled,true, 'Late completed XHR cannot bypass folder selection');
const noCommit = configuring();
noCommit.save.onerror();
noCommit.instance.api('/v1/app').respond({configured:false,dataDir:'D:\\data',sessions:[]});
assert.equal(noCommit.instance.elements['setup-panel'].hidden,false);
assert.equal(noCommit.instance.elements['setup-submit'].disabled,false, 'Retry allowed after confirmed unconfigured');
assert.equal(noCommit.instance.elements['send-button'].disabled,true);
assert(noCommit.instance.text(noCommit.instance.elements['setup-error']).includes('connection_error'), 'Original setup error stays visible');
const conflict = configuring();
conflict.save.respond({error:{kind:'already_configured',message:'Already configured'}},409);
conflict.instance.api('/v1/app').respond({configured:true,model:{id:'id',base_url:'http://intranet.local/v1'},runtime:{},allowCode:false,dataDir:'D:\\data',sessions:[]});
assert.equal(conflict.instance.elements['setup-panel'].hidden,true, 'Conflict reconciles an already saved setup');
const superseded = configuring();
superseded.save.ontimeout();
const oldReconcile = superseded.instance.api('/v1/app');
superseded.instance.elements['local-token'].value = 'new-local-token';
superseded.instance.elements['auth-form'].fire('submit');
const newMetadata = superseded.instance.api('/v1/app');
oldReconcile.respond({configured:true,model:{id:'stale'},runtime:{},allowCode:false,sessions:[]});
assert.equal(superseded.instance.elements['send-button'].disabled,true, 'Old reconciliation cannot unlock chat after reauthentication');
assert.equal(superseded.instance.elements['setup-key'].value,'');
assert.equal(superseded.instance.elements['local-token'].value,'');
newMetadata.respond({configured:false,dataDir:'D:\\data',sessions:[]});
assert.equal(superseded.instance.elements['setup-submit'].disabled,false);
assert.equal(superseded.instance.elements['send-button'].disabled,true);
const exiting = harness();
exiting.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:false,dataDir:'D:\\data',sessions:[{sessionId:'c'.repeat(32)}]});
exiting.api('/events?after=0').respond({events:[]});
exiting.api('/v1/sessions/' + 'c'.repeat(32)).respond({state:'idle',busy:false,artifacts:[],workspace:'D:\\已选项目',workspaceSelected:true,workspaceReady:true});
exiting.tick();
const inFlightPoll = exiting.api('/events?after=0');
assert(exiting.elements['exit-app'], 'Workbench exposes application exit');
exiting.elements['exit-app'].click();
assert.equal(exiting.confirmations.length,1, 'Exit confirms even when selected session is idle');
assert(exiting.confirmations[0].includes('所有任务'), 'Confirmation covers other sessions');
const shutdown = exiting.api('/v1/app/exit');
assert.equal(shutdown.method,'POST');
assert.equal(shutdown.body,'{}');
assert.equal(shutdown.headers.Authorization,'Bearer fixture-token');
shutdown.respond({stopping:true});
inFlightPoll.respond({events:[]});
assert.equal(exiting.requests.length,0, 'Old polling callbacks cannot issue requests after exit');
assert.equal(exiting.timers.length,0, 'Exit clears polling');
assert.equal(exiting.elements['send-button'].disabled,true);
assert.equal(exiting.elements['new-task'].disabled,true);
assert.equal(exiting.elements['exit-app'].disabled,true);
assert(exiting.elements['connection-status'].textContent.includes('已停止'));
exiting.elements['local-token'].value='fixture-token';
exiting.elements['auth-form'].fire('submit');
assert.equal(exiting.requests.length,0, 'Stopped workbench cannot reconnect by submitting hidden auth form');
const decline = harness();
decline.api('/v1/app').respond({configured:false,dataDir:'D:\\data',sessions:[]});
decline.rejectExit();
decline.elements['exit-app'].click();
assert.equal(decline.confirmations.length,1);
assert.equal(decline.requests.length,0, 'Declined exit keeps service running');
console.log('Portable UI smoke checks passed, including confirmed application exit and stale polling protection.');

const settingsUI = harness();
settingsUI.api('/v1/app').respond({configured:true,model:{id:'old-model',base_url:'http://old.intra/v1',hasKey:true,stream:true},allowCode:true,runtime:{},sessions:[],defaultWorkspace:'D:\\项目甲',defaultWorkspaceReady:true});
settingsUI.elements['model-settings'].click();
assert.equal(settingsUI.elements['setup-panel'].hidden,false);
assert.equal(settingsUI.elements['setup-model'].value,'old-model');
assert.equal(settingsUI.elements['setup-key'].value,'');
settingsUI.elements['setup-model'].value='new-model';
settingsUI.elements['setup-allow-shell'].checked=true;
assert.equal(settingsUI.elements['setup-lazy-tools'].checked,true);
settingsUI.elements['setup-lazy-tools'].checked=false;
settingsUI.elements['setup-form'].fire('submit');
const updateSettings = settingsUI.api('/v1/settings');
assert.equal(JSON.parse(updateSettings.body).api_key,'', 'Blank keeps saved key on server');
assert.equal(JSON.parse(updateSettings.body).allow_shell_execution,true, 'Separate Shell consent reaches backend');
assert.equal(JSON.parse(updateSettings.body).lazy_tool_schemas,false);
updateSettings.respond({configured:true});
settingsUI.api('/v1/app').respond({configured:true,model:{id:'new-model',base_url:'http://old.intra/v1',hasKey:true,stream:true,lazy_tool_schemas:false},allowCode:true,allowShell:true,runtime:{},sessions:[],defaultWorkspace:'D:\\项目甲',defaultWorkspaceReady:true});
assert.equal(settingsUI.elements['model-id'].textContent,'new-model');
settingsUI.elements['workspace-pick'].click();
settingsUI.api('/v1/workspace/pick').respond({cancelled:false,workspace:'D:\\项目乙'});
const saveFolder = settingsUI.api('/v1/workspace');
assert.equal(JSON.parse(saveFolder.body).workspace,'D:\\项目乙');
saveFolder.respond({workspace:'D:\\项目乙'});
settingsUI.elements['task-input'].value='读取目录里的文件';
settingsUI.elements['task-form'].fire('submit');
const selectedSession = settingsUI.api('/v1/sessions');
assert.equal(JSON.parse(selectedSession.body).workspace,'D:\\项目乙');
selectedSession.respond({sessionId:'d'.repeat(32),workspace:'D:\\项目乙',workspaceReady:true},201);
settingsUI.api('/messages').respond({state:'running'},202);
settingsUI.api('/events?after=0').respond({events:[
  {seq:1,type:'model.request',data:{requestId:'r1',attempt:1,messages:1}},
  {seq:2,type:'assistant.delta',data:{requestId:'r1',content:'第一段'}},
  {seq:3,type:'assistant.delta',data:{requestId:'r1',content:'第二段'}}]});
settingsUI.api('/v1/sessions/'+'d'.repeat(32)).respond({state:'running',busy:true,artifacts:[],workspace:'D:\\项目乙',workspaceSelected:true,workspaceReady:true});
assert(settingsUI.text(settingsUI.elements.messages).includes('第一段第二段'), 'Real deltas render during execution');
settingsUI.tick();
settingsUI.api('/events?after=3').respond({events:[{seq:4,type:'message',data:{message:{role:'assistant',content:'第一段第二段'}}},{seq:5,type:'turn.end',data:{state:'completed'}}]});
settingsUI.api('/v1/sessions/'+'d'.repeat(32)).respond({state:'completed',busy:false,artifacts:[],workspace:'D:\\项目乙',workspaceSelected:true,workspaceReady:true});
assert.equal(settingsUI.elements.messages.children.length,1, 'Committed response replaces the streaming draft');
assert.equal(settingsUI.elements['workspace-current'].textContent,'D:\\项目乙');
console.log('Model settings, streamed response and selected working folder checks passed.');

const contextUI = harness();
const contextId = '9'.repeat(32);
contextUI.api('/v1/app').respond({configured:true,model:{id:'fixture',base_url:'http://model/v1',stream:true,context_window:16384,max_output_tokens:2048},
  allowCode:false,runtime:{},sessions:[{sessionId:contextId}],defaultWorkspace:'D:\\work',defaultWorkspaceReady:true});
contextUI.api('/events?after=0').respond({events:[
  {seq:1,type:'context.status',data:{contextWindow:16384,inputBudget:13516,estimatedInputTokens:1100,source:'estimate',compacted:false,toolSchemas:{enabled:true,loaded:7,deferred:8,total:15}}},
  {seq:2,type:'model.usage',data:{requestId:'usage-1',promptTokens:100,completionTokens:20,totalTokens:120,source:'provider'}},
  {seq:3,type:'context.compacted',data:{removedMessages:12,retainedTurns:1,summaryTruncated:false,detailsMayBeLost:true,originalJournalPreserved:true}}
]});
contextUI.api('/v1/sessions/'+contextId).respond({state:'idle',busy:false,artifacts:[],workspace:'D:\\work',workspaceSelected:true,workspaceReady:true});
assert(contextUI.text(contextUI.elements['context-budget']).includes('16384'));
assert(contextUI.text(contextUI.elements['context-budget']).includes('工具 7/15 已加载'));
assert(contextUI.text(contextUI.elements['token-usage']).includes('120'));
assert(contextUI.text(contextUI.elements.timeline).includes('上下文已压缩'));
contextUI.elements['model-settings'].click();
assert.equal(String(contextUI.elements['setup-context-window'].value),'16384');
assert.equal(String(contextUI.elements['setup-max-output'].value),'2048');
contextUI.elements['setup-context-window'].value='8192';
contextUI.elements['setup-max-output'].value='8192';
contextUI.elements['setup-form'].fire('submit');
assert.equal(contextUI.requests.length,0,'Output must leave room in context before a save is sent');
assert(contextUI.text(contextUI.elements['setup-error']).includes('输出'));
contextUI.elements['setup-context-window'].value='1024';
contextUI.elements['setup-max-output'].value='900';
contextUI.elements['setup-form'].fire('submit');
assert.equal(contextUI.requests.length,0,'Reserve at least 256 input tokens plus safety margin');
contextUI.elements['setup-context-window'].value='8192';
contextUI.elements['setup-max-output'].value='1024';
contextUI.elements['setup-form'].fire('submit');
const contextSaved=JSON.parse(contextUI.api('/v1/settings').body);
assert.equal(contextSaved.context_window,8192);
assert.equal(contextSaved.max_output_tokens,1024);
console.log('Context settings, provider usage, compression and invalid-budget UI checks passed.');

const sandboxFailureUI = harness();
const sandboxFailureId = '7'.repeat(32);
sandboxFailureUI.api('/v1/app').respond({configured:true,model:{id:'fixture'},allowCode:true,runtime:{},
  sessions:[{sessionId:sandboxFailureId}],defaultWorkspace:'D:\\test',defaultWorkspaceReady:true});
sandboxFailureUI.api('/events?after=0').respond({events:[{seq:1,type:'tool.result',data:{result:{
  errorKind:'sandbox_unavailable',exitCode:125,cleanupVerified:true,
  sandbox:{enforced:false,stage:'validate_workspace',win32Error:1307,
    reason:'ERROR_INVALID_OWNER: selected workspace D:\\test is owned by another account'}
}}}]});
sandboxFailureUI.api('/v1/sessions/'+sandboxFailureId).respond({state:'failed',busy:false,artifacts:[],
  workspace:'D:\\test',workspaceSelected:true,workspaceReady:true});
assert(sandboxFailureUI.text(sandboxFailureUI.elements.timeline).includes('ERROR_INVALID_OWNER'),
  'Show the actual native sandbox reason without relying on model speculation');
assert(sandboxFailureUI.text(sandboxFailureUI.elements.timeline).includes('D:\\test'));

settingsUI.tick();
settingsUI.api('/events?after=5').respond({events:[]});
const staleFolderStatus = settingsUI.api('/v1/sessions/'+'d'.repeat(32));
settingsUI.elements['workspace-path'].value='D:\\项目丙';
settingsUI.elements['workspace-apply'].click();
settingsUI.api('/v1/sessions/'+'d'.repeat(32)+'/workspace').respond({workspace:'D:\\项目丙'});
settingsUI.api('/v1/workspace').respond({workspace:'D:\\项目丙'});
staleFolderStatus.respond({state:'completed',busy:false,artifacts:[],workspace:'D:\\项目乙',workspaceSelected:true,workspaceReady:true});
assert.equal(settingsUI.elements['workspace-current'].textContent,'D:\\项目丙', 'Old in-flight status must not revert the chosen folder');

const legacy = harness();
const legacyId = 'e'.repeat(32);
legacy.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:true,
  defaultWorkspace:'D:\\其他任务的目录',defaultWorkspaceReady:true,sessions:[{sessionId:legacyId}]});
assert.equal(legacy.elements['task-input'].disabled,true, 'Reopening waits for this task folder validation');
legacy.api('/events?after=0').respond({events:[]});
legacy.api('/v1/sessions/'+legacyId).respond({state:'idle',busy:false,artifacts:[],workspace:'C:\\legacy-default',workspaceSelected:false,workspaceReady:false});
assert.equal(legacy.elements['task-input'].disabled,true, 'A legacy task cannot borrow the global default folder');
assert.equal(legacy.elements['workspace-path'].value,'');
assert.equal(legacy.elements['workspace-pick'].disabled,false);
legacy.elements['task-input'].value='bypass legacy folder gate';
legacy.elements['task-form'].fire('submit');
assert.equal(legacy.requests.length,0);
legacy.elements['workspace-path'].value='D:\\正在输入的目录';
legacy.elements['workspace-path'].fire('input');
legacy.tick();
legacy.api('/events?after=0').respond({events:[]});
legacy.api('/v1/sessions/'+legacyId).respond({state:'idle',busy:false,artifacts:[],workspace:'C:\\legacy-default',workspaceSelected:false,workspaceReady:false});
assert.equal(legacy.elements['workspace-path'].value,'D:\\正在输入的目录', 'Idle legacy polling must preserve path drafts');
legacy.elements['workspace-path'].value='D:\\本人选择';
legacy.elements['workspace-apply'].click();
legacy.api('/v1/sessions/'+legacyId+'/workspace').respond({workspace:'D:\\本人选择'});
legacy.api('/v1/workspace').respond({workspace:'D:\\本人选择'});
assert.equal(legacy.elements['task-input'].disabled,false);
legacy.api('/events?after=0').respond({events:[]});
legacy.api('/v1/sessions/'+legacyId).respond({state:'idle',busy:false,artifacts:[],workspace:'D:\\本人选择',workspaceSelected:true,workspaceReady:false});
assert.equal(legacy.elements['task-input'].disabled,true, 'A deleted or unwritable folder locks further input');
assert.equal(legacy.elements['workspace-pick'].disabled,false);
console.log('Mandatory workspace, legacy tasks, invalid paths and forced submit checks passed.');

const switcher = harness();
const taskA='1'.repeat(32), taskB='2'.repeat(32);
switcher.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},sessions:[{sessionId:taskA},{sessionId:taskB}],defaultWorkspace:'D:\\A',defaultWorkspaceReady:true});
switcher.api('/events?after=0').respond({events:[]});
switcher.api('/v1/sessions/'+taskA).respond({state:'idle',busy:false,artifacts:[],workspace:'D:\\A',workspaceSelected:true,workspaceReady:true});
switcher.elements['workspace-path'].value='D:\\未应用草稿';
switcher.elements['workspace-path'].fire('input');
switcher.elements['session-select'].value=taskB;
switcher.elements['session-select'].fire('change');
switcher.api('/events?after=0').respond({events:[]});
switcher.api('/v1/sessions/'+taskB).respond({state:'idle',busy:false,artifacts:[],workspace:'D:\\B',workspaceSelected:true,workspaceReady:true});
assert.equal(switcher.elements['workspace-current'].textContent,'D:\\B', 'Switching tasks binds to the actual new task directory');
switcher.elements['workspace-path'].value='D:\\A';
switcher.elements['workspace-path'].fire('input');
assert.equal(switcher.elements['task-input'].disabled,true, 'Previous task directory cannot authorize the new task');

const pausedUI = harness(), pausedId='6'.repeat(32);
pausedUI.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},sessions:[{sessionId:pausedId}],defaultWorkspace:'D:\\work',defaultWorkspaceReady:true});
pausedUI.api('/events?after=0').respond({events:[
  {seq:1,type:'agent.reminder',data:{count:3,text:'[工作台运行提醒] 重复调用，请检查结果。'}},
  {seq:2,type:'turn.notice',data:{state:'paused',message:'模型没有返回正文，本轮已暂停。'}},
  {seq:3,type:'turn.end',data:{state:'paused',stop:{kind:'empty_response',message:'模型没有返回正文。'}}}
]});
pausedUI.api('/v1/sessions/'+pausedId).respond({state:'paused',busy:false,artifacts:[],workspace:'D:\\work',workspaceSelected:true,workspaceReady:true});
assert.equal(pausedUI.elements['task-state'].textContent,'已暂停');
assert(pausedUI.text(pausedUI.elements.messages).includes('工作台'));
assert(pausedUI.text(pausedUI.elements.timeline).includes('模型没有返回正文'));
assert.equal(pausedUI.elements['resume-button'].hidden,false);
assert.equal(pausedUI.elements['resume-button'].disabled,false);
pausedUI.elements['task-input'].value='保留这段未发送草稿';
pausedUI.elements['workspace-path'].value='D:\\unapplied';
pausedUI.elements['workspace-path'].fire('input');
pausedUI.elements['resume-button'].click();
assert.equal(pausedUI.requests.length,0,'Continue cannot bypass an unapplied workspace path');
pausedUI.elements['workspace-path'].value='D:\\work';
pausedUI.elements['workspace-path'].fire('input');
pausedUI.elements['resume-button'].click();
const resumedRequest=pausedUI.api('/messages');
assert(JSON.parse(resumedRequest.body).text.includes('继续当前任务'));
resumedRequest.respond({state:'running'},202);
assert.equal(pausedUI.elements['task-input'].value,'保留这段未发送草稿');
pausedUI.api('/events?after=3').respond({events:[]});
pausedUI.api('/v1/sessions/'+pausedId).respond({state:'running',busy:true,artifacts:[],workspace:'D:\\work',workspaceSelected:true,workspaceReady:true});
assert.equal(pausedUI.elements['resume-button'].hidden,true,'Running turns never display Continue');
console.log('Stopping explanations, advisory reminders and safe Continue checks passed.');

const managed = harness();
const managedA = '1'.repeat(32), managedB = '2'.repeat(32);
const taskSummary = (id,title,extra={}) => ({sessionId:id,title,pinned:false,archived:false,
  createdAt:'2026-10-15T08:00:00Z',updatedAt:'2026-10-16T09:00:00Z',preview:'整理项目材料',
  workspace:'D:\\项目材料',state:'idle',busy:false,...extra});
managed.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:false,
  sessions:[taskSummary(managedA,'项目汇报演示文稿'),taskSummary(managedB,'周度进展报告')],
  sessionsTotal:2,sessionsNextOffset:null,defaultWorkspace:'D:\\项目材料',defaultWorkspaceReady:true});
managed.api('/events?after=0').respond({events:[]});
managed.api('/v1/sessions/'+managedA).respond({...taskSummary(managedA,'项目汇报演示文稿'),artifacts:[],lastSeq:0,
  workspaceSelected:true,workspaceReady:true});
assert.equal(managed.elements['task-title'].textContent,'项目汇报演示文稿','Task headings use readable persisted titles');
assert(managed.elements['workspace-feedback'].textContent.includes('已应用'),'Reloaded tasks accurately show the applied working folder');
assert(!managed.elements['task-title'].textContent.includes(managedA.slice(0,8)));
assert(managed.text(managed.elements['task-list']).includes('周度进展报告'));
assert.equal(managed.elements['inspector-panel'].hidden,true,'Conversation gets full width initially');
managed.elements['inspector-toggle'].click();
assert.equal(managed.elements['inspector-panel'].hidden,false);
managed.elements['task-input'].value='不要清空的草稿';
managed.elements['task-rename'].click();
assert.equal(managed.elements['rename-panel'].hidden,false);
managed.elements['rename-title'].value='季度总结 <img src=x>';
managed.elements['rename-form'].fire('submit');
const renameRequest = managed.api('/metadata');
assert.deepEqual(JSON.parse(renameRequest.body),{title:'季度总结 <img src=x>'});
managed.elements['new-task'].click();
assert(!managed.requests.some(r=>r.method==='POST' && r.url==='/v1/sessions'),'Pending metadata prevents forced task switch');
renameRequest.respond(taskSummary(managedA,'季度总结 <img src=x>'));
managed.api('/v1/sessions?').respond({sessions:[taskSummary(managedA,'季度总结 <img src=x>'),taskSummary(managedB,'周度进展报告')],total:2,nextOffset:null,warnings:[]});
assert.equal(managed.elements['task-title'].textContent,'季度总结 <img src=x>');
assert.equal(managed.elements['task-input'].value,'不要清空的草稿');
assert.equal(managed.elements['rename-panel'].hidden,true);
managed.elements['task-pin'].click();
assert.deepEqual(JSON.parse(managed.requests.find(r=>r.url.endsWith('/metadata')).body),{pinned:true});
managed.api('/metadata').respond(taskSummary(managedA,'季度总结 <img src=x>',{pinned:true}));
managed.api('/v1/sessions?').respond({sessions:[taskSummary(managedA,'季度总结 <img src=x>',{pinned:true})],total:2,nextOffset:1,warnings:[]});
assert(managed.text(managed.elements['task-list']).includes('置顶'));
managed.elements['task-more'].click();
const moreRequest = managed.api('/v1/sessions?');
assert(moreRequest.url.includes('offset=1'));
moreRequest.respond({sessions:[taskSummary(managedB,'周度进展报告')],total:2,nextOffset:null,warnings:[]});
assert(managed.text(managed.elements['task-list']).includes('周度进展报告'));
managed.elements['task-archive'].click();
assert(managed.confirmations[0].includes('保留'));
managed.api('/metadata').respond(taskSummary(managedA,'季度总结 <img src=x>',{pinned:true,archived:true}));
managed.api('/v1/sessions?').respond({sessions:[taskSummary(managedB,'周度进展报告')],total:1,nextOffset:null,warnings:[]});
assert.equal(managed.elements['task-input'].disabled,true,'Archived tasks cannot type or execute');
managed.elements['task-form'].fire('submit');
managed.elements['resume-button'].click();
assert(!managed.requests.some(r=>r.url.endsWith('/messages')),'Archive gate also guards forced submit/Continue');
assert.equal(managed.elements['task-archive'].textContent,'恢复任务');
managed.elements['task-archive'].click();
managed.api('/metadata').respond(taskSummary(managedA,'季度总结 <img src=x>',{pinned:true}));
managed.api('/v1/sessions?').respond({sessions:[taskSummary(managedA,'季度总结 <img src=x>',{pinned:true}),taskSummary(managedB,'周度进展报告')],total:2,nextOffset:null,warnings:[]});
assert.equal(managed.elements['task-input'].disabled,false);
assert.equal(managed.elements['task-input'].value,'不要清空的草稿');
function searchRequest(h,value) {
  h.elements['task-search'].value=value;h.elements['task-search'].fire('input');
  const index=h.timers.findIndex(t=>t.ms===180);
  assert(index>=0,'Search is debounced');h.timers.splice(index,1)[0].fn();
  return h.api('/v1/sessions?');
}
const staleSearch=searchRequest(managed,'项目');
const freshSearch=searchRequest(managed,'周度');
freshSearch.respond({sessions:[taskSummary(managedB,'周度进展报告')],total:1,nextOffset:null,warnings:[]});
staleSearch.respond({sessions:[taskSummary(managedA,'过期搜索结果')],total:1,nextOffset:null,warnings:[]});
assert(managed.text(managed.elements['task-list']).includes('周度进展报告'));
assert(!managed.text(managed.elements['task-list']).includes('过期搜索结果'),'Late search response cannot overwrite newer results');
assert.equal(managed.elements['task-input'].value,'不要清空的草稿');
managed.elements['tasks-archived'].click();
const archivedListing=managed.api('/v1/sessions?');
assert(archivedListing.url.includes('view=archived'));
archivedListing.respond({sessions:[],total:0,nextOffset:null,warnings:[]});
assert.equal(managed.elements['task-list-empty'].hidden,false);
console.log('Readable task catalog, persistent actions, archive gates, pagination and stale-search checks passed.');

const corruptOnly=harness();
corruptOnly.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:false,
  sessions:[taskSummary(managedA,'无法读取的任务',{readOnly:true,state:'unavailable'})],sessionsTotal:1,sessionsNextOffset:null,
  defaultWorkspace:'D:\\项目材料',defaultWorkspaceReady:true});
assert(!corruptOnly.requests.some(r=>r.url.includes('/events')),'Corrupt catalog rows are never activated automatically');
assert.equal(corruptOnly.elements['new-task'].disabled,false,'A damaged-only history cannot prevent new work');
assert(corruptOnly.text(corruptOnly.elements['task-list']).includes('无法读取的任务'));

// A new active task must not appear inside an archived/search result view.
managed.elements['new-task'].click();
const newManagedId='3'.repeat(32);
managed.api('/v1/sessions').respond({...taskSummary(newManagedId,'新任务'),workspaceReady:true},201);
assert(!managed.text(managed.elements['task-list']).includes('新任务'),'Creating in archived view cannot mix active records into it');
managed.api('/v1/sessions?').respond({sessions:[],total:0,nextOffset:null,warnings:[]});
managed.api('/events?after=0').respond({events:[]});
managed.api('/v1/sessions/'+newManagedId).respond({...taskSummary(newManagedId,'新任务'),artifacts:[],workspaceSelected:true,workspaceReady:true});

const reorder=harness();
reorder.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:false,
  sessions:[taskSummary(managedA,'原本较新',{updatedAt:'2026-10-16T10:00:00Z'}),taskSummary(managedB,'刚完成的旧任务')],
  sessionsTotal:2,sessionsNextOffset:null,defaultWorkspace:'D:\\项目材料',defaultWorkspaceReady:true});
reorder.api('/events?after=0').respond({events:[]});
reorder.api('/v1/sessions/'+managedA).respond({...taskSummary(managedA,'原本较新'),artifacts:[],workspaceSelected:true,workspaceReady:true});
reorder.elements['session-select'].value=managedB;reorder.elements['session-select'].fire('change');
reorder.api('/events?after=0').respond({events:[]});
reorder.api('/v1/sessions/'+managedB).respond({...taskSummary(managedB,'刚完成的旧任务',{state:'running',busy:true}),artifacts:[],workspaceSelected:true,workspaceReady:true});
reorder.tick();reorder.api('/events?after=0').respond({events:[]});
reorder.api('/v1/sessions/'+managedB).respond({...taskSummary(managedB,'刚完成的旧任务',{state:'completed',updatedAt:'2026-10-16T11:00:00Z'}),artifacts:[],workspaceSelected:true,workspaceReady:true});
reorder.api('/v1/sessions?').respond({sessions:[taskSummary(managedB,'刚完成的旧任务',{updatedAt:'2026-10-16T11:00:00Z'}),taskSummary(managedA,'原本较新')],total:2,nextOffset:null,warnings:[]});
const renderedRows=reorder.elements['task-list'].children.filter(child=>child.attributes['data-task-id']);
assert.equal(renderedRows[0].attributes['data-task-id'],managedB,'Completion refreshes authoritative activity order');
console.log('Catalog completion refresh, archived-view consistency and damaged-history recovery checks passed.');

const skills = harness();
skills.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:true,
  sessions:[],defaultWorkspace:'C:\\work',defaultWorkspaceReady:true});
skills.elements['skills-toggle'].click();
const exampleSkill = {name:'project-check',title:'项目检查',description:'检查内容',source:'user'};
skills.api('/v1/skills').respond({skills:[exampleSkill],warnings:[]});
skills.elements['skills-list'].value='project-check';
skills.elements['skills-list'].fire('change');
skills.api('/v1/skills/project-check').respond(Object.assign({prompt:'检查 {input}'},exampleSkill));
assert.equal(skills.elements['skill-prompt'].value,'检查 {input}');
skills.elements['task-input'].value='需求一';
skills.elements['skill-use'].click();
assert.equal(skills.elements['task-input'].value,'/project-check 需求一');
assert.equal(skills.elements['skills-panel'].hidden,true);
skills.elements['skills-toggle'].click();
skills.api('/v1/skills').respond({skills:[exampleSkill],warnings:[]});
skills.elements['skill-new'].click();
skills.elements['skill-name'].value='new-skill';
skills.elements['skill-title'].value='新技能';
skills.elements['skill-summary'].value='说明';
skills.elements['skill-prompt'].value='模板 {input}';
skills.elements['skill-save'].click();
const saveSkill = skills.api('/v1/skills');
assert.equal(saveSkill.method,'POST');
assert.deepEqual(JSON.parse(saveSkill.body),{name:'new-skill',title:'新技能',description:'说明',prompt:'模板 {input}'});
saveSkill.respond({name:'new-skill'});
skills.api('/v1/skills').respond({skills:[Object.assign({},exampleSkill,{name:'new-skill'})],warnings:[]});
skills.api('/v1/skills/new-skill').respond({name:'new-skill',title:'新技能',description:'说明',prompt:'模板 {input}',source:'user'});
skills.elements['skill-delete'].click();
const deleteSkill = skills.api('/v1/skills/new-skill');
assert.equal(deleteSkill.method,'DELETE');
deleteSkill.respond({deleted:'new-skill'});
skills.api('/v1/skills').respond({skills:[],warnings:[]});
console.log('Skill library discovery, selection, editing and deletion checks passed.');

const knowledge = harness();
knowledge.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:true,
  sessions:[{sessionId:'a'.repeat(32)}],defaultWorkspace:'D:\\work',defaultWorkspaceReady:true});
knowledge.api('/events?after=0').respond({events:[]});
knowledge.api('/v1/sessions/'+'a'.repeat(32)).respond({busy:false,state:'idle',workspace:'D:\\work',workspaceSelected:true,workspaceReady:true,artifacts:[]});
knowledge.elements['knowledge-load'].click();
const knowledgeRoute='/v1/sessions/'+'a'.repeat(32)+'/knowledge';
const factId='f'.repeat(32);
knowledge.api(knowledgeRoute+'?').respond({records:[{id:factId,kind:'memory',title:'项目偏好'}],total:1,nextOffset:null});
knowledge.elements['knowledge-list'].value=factId;
knowledge.elements['knowledge-list'].fire('change');
knowledge.api(knowledgeRoute+'/'+factId).respond({id:factId,kind:'memory',title:'项目偏好',summary:'',content:'使用中文'});
assert.equal(knowledge.elements['knowledge-content'].value,'使用中文');
knowledge.elements['knowledge-content'].value='使用简体中文';
knowledge.elements['knowledge-save'].click();
const saveFact=knowledge.api(knowledgeRoute);
assert.equal(saveFact.method,'POST');
assert.deepEqual(JSON.parse(saveFact.body),{id:factId,kind:'memory',title:'项目偏好',summary:'',content:'使用简体中文'});
saveFact.respond({id:factId});
knowledge.api(knowledgeRoute+'?').respond({records:[{id:factId,kind:'memory',title:'项目偏好'}],total:1,nextOffset:null});
knowledge.elements['knowledge-list'].value=factId;
knowledge.elements['knowledge-list'].fire('change');
knowledge.api(knowledgeRoute+'/'+factId).respond({id:factId,kind:'memory',title:'项目偏好',summary:'',content:'使用简体中文'});
knowledge.elements['knowledge-delete'].click();
const deleteFact=knowledge.api(knowledgeRoute+'/'+factId);
assert.equal(deleteFact.method,'DELETE');
deleteFact.respond({deleted:factId});
knowledge.api(knowledgeRoute+'?').respond({records:[],total:0,nextOffset:null});
assert.equal(knowledge.elements['knowledge-editor'].hidden,true);
console.log('Workspace knowledge search, record editing and deletion checks passed.');

const readonly = harness();
readonly.api('/v1/app').respond({configured:true,model:{id:'fixture'},runtime:{},allowCode:true,
  sessions:[],defaultWorkspace:'D:\\work',defaultWorkspaceReady:true});
readonly.elements['permission-readonly'].checked=true;
readonly.elements['permission-readonly'].fire('change');
readonly.elements['task-input'].value='分析材料';
readonly.elements['task-form'].fire('submit');
const createReadonly=readonly.api('/v1/sessions');
assert.equal(JSON.parse(createReadonly.body).permission_mode,'readonly');
const readonlyId='d'.repeat(32);
createReadonly.respond({sessionId:readonlyId,workspace:'D:\\work',workspaceReady:true,permissionMode:'readonly'});
readonly.api('/messages').respond({state:'running'},202);
readonly.api('/events?after=0').respond({events:[]});
readonly.api('/v1/sessions/'+readonlyId).respond({busy:false,state:'completed',workspace:'D:\\work',
  workspaceSelected:true,workspaceReady:true,permissionMode:'readonly',artifacts:[]});
assert.equal(readonly.elements['permission-readonly'].checked,true);
readonly.elements['permission-readonly'].checked=false;
readonly.elements['permission-readonly'].fire('change');
const changeReadonly=readonly.api('/permission');
assert.equal(JSON.parse(changeReadonly.body).mode,'auto');
changeReadonly.respond({sessionId:readonlyId,permissionMode:'auto'});
assert.equal(readonly.elements['permission-readonly'].checked,false);
console.log('Session readonly mode selection and switching checks passed.');
