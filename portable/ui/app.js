(function () {
  'use strict';
  var token = '', currentId = '', cursor = 0, generation = 0, timer = null;
  var ready = false, busy = false, pending = false, cancelling = false, polling = false, needsSetup = false, setupPending = false;
  var sessions = [], known = {}, messageCount = 0, stepCount = 0, composing = false;
  var exitPending = false, stopped = false;
  var resumable = false;
  var appInfo = null, editingSettings = false, workspacePending = false, selectedWorkspace = '', expectedSettings = null;
  var workspaceReady = false;
  var taskRecords = {}, catalogRows = [], taskButtons = {}, catalogTotal = 0, nextOffset = null;
  var catalogView = 'active', catalogQuery = '', catalogSequence = 0, catalogPending = false, searchTimer = null;
  var metadataPending = false, renaming = false, renameComposing = false, currentArchived = false;
  var inspectorOpen = false, navigationOpen = false;
  var permissionMode = 'auto', permissionPending = false;
  var catalogSupported = false;
  var knowledgeOpen = false, knowledgePending = false, knowledgeRevision = 0, knowledgeRecord = null, knowledgeOffset = null, knowledgeOwner = '', knowledgeQuery = '';
  var skillsOpen = false, skillsPending = false, skillRevision = 0, skillRows = {}, skillRecord = null;
  var usageSeen = {}, usageTotal = 0, usageEstimated = false;
  var streamNode = null, streamBody = null, streamReasoning = null, streamId = '', streamContent = '', streamThought = '';
  var MAX_TEXT = 24000, MAX_MESSAGES = 300, MAX_STEPS = 200;
  function el(id) { return document.getElementById(id); }
  function show(id, visible) { el(id).hidden = !visible; }
  function bounded(value, limit) {
    var text = value === undefined || value === null ? '' : String(value);
    limit = limit || MAX_TEXT;
    return text.length > limit ? text.slice(0, limit) + '\n[内容较长，已截断显示；完整记录保存在任务目录]' : text;
  }
  function text(id, value) { el(id).textContent = bounded(value); }
  function node(tag, className, value) {
    var result = document.createElement(tag);
    if (className) { result.className = className; }
    if (value !== undefined) { result.textContent = bounded(value); }
    return result;
  }
  function clear(id) { var target = el(id); while (target.firstChild) { target.removeChild(target.firstChild); } }
  function answer(target, value) {
    window.InnerHarnessMarkdown.render(target, bounded(value));
  }
  function controls() {
    var locked = !ready || busy || pending || permissionPending || exitPending || stopped || editingSettings || workspacePending || setupPending || metadataPending || renaming;
    var folderLocked = !workspaceReady || !selectedWorkspace || el('workspace-path').value.replace(/^\s+|\s+$/g,'') !== selectedWorkspace;
    el('send-button').disabled = locked || folderLocked || currentArchived;
    el('task-input').disabled = locked || folderLocked || currentArchived;
    var selectedSkill = /^\s*(\/[a-z][a-z0-9-]*)(?:\s|$)/.exec(el('task-input').value);
    text('skills-selection',selectedSkill ? selectedSkill[1] : '');
    el('task-input').placeholder = currentArchived ? '恢复任务后可以继续工作。' : folderLocked ? '先选择并应用工作文件夹，再描述任务……' : '描述任务，或继续补充要求……';
    el('new-task').disabled = locked || folderLocked;
    show('resume-button',ready && !!currentId && resumable && !busy);
    el('resume-button').disabled = locked || folderLocked || currentArchived;
    el('session-select').disabled = locked || sessions.length === 0;
    el('task-search').disabled = !ready || exitPending || stopped || editingSettings;
    el('tasks-active').disabled = !ready || exitPending || stopped || metadataPending;
    el('tasks-archived').disabled = el('tasks-active').disabled;
    el('task-more').disabled = catalogPending || !ready || exitPending || stopped;
    var record = taskRecords[currentId] || {};
    var actionLocked = !ready || !currentId || busy || pending || permissionPending || metadataPending || workspacePending || setupPending || editingSettings || exitPending || stopped || record.readOnly;
    el('task-rename').disabled = actionLocked || renaming;
    el('task-pin').disabled = actionLocked || renaming || currentArchived;
    el('task-archive').disabled = actionLocked || renaming;
    el('rename-save').disabled = metadataPending;
    el('rename-cancel').disabled = metadataPending;
    for (var taskId in taskButtons) { if (Object.prototype.hasOwnProperty.call(taskButtons,taskId)) { taskButtons[taskId].disabled = locked || catalogPending || (taskRecords[taskId] || {}).readOnly === true; } }
    show('cancel-button', ready && busy && !!currentId);
    el('cancel-button').disabled = cancelling || pending;
    text('cancel-button', cancelling ? '正在停止…' : '停止任务');
    el('exit-app').disabled = !token || exitPending || stopped;
    el('model-settings').disabled = !ready || busy || pending || permissionPending || workspacePending || setupPending || metadataPending || renaming || exitPending || stopped;
    el('workspace-pick').disabled = locked || currentArchived;
    el('workspace-apply').disabled = locked || currentArchived;
    el('workspace-path').disabled = locked || currentArchived;
    el('permission-readonly').checked = permissionMode === 'readonly';
    el('permission-readonly').disabled = locked || currentArchived;
    var knowledgeLocked = locked || !currentId || !workspaceReady || currentArchived;
    if ((knowledgeLocked || knowledgeOwner !== currentId + '|' + selectedWorkspace) && knowledgeOpen) { closeKnowledge(); }
    el('knowledge-load').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-new').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-search').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-list').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-more').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-save').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-delete').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-title').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-summary').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-content').disabled = knowledgeLocked || knowledgePending;
    el('knowledge-kind').disabled = knowledgeLocked || knowledgePending || !!knowledgeRecord;
    if (locked && skillsOpen) { closeSkills(); }
    el('skills-toggle').disabled = locked || skillsPending;
    el('skills-list').disabled = locked || skillsPending;
    el('skill-use').disabled = locked || folderLocked || currentArchived || skillsPending || !skillRecord;
    el('skill-new').disabled = locked || skillsPending;
    el('skill-save').disabled = locked || skillsPending;
    el('skill-delete').disabled = locked || skillsPending;
  }
  function closeKnowledge() {
    knowledgeOpen = false; knowledgePending = false; knowledgeRevision += 1; knowledgeRecord = null;
    show('knowledge-panel',false);
  }
  function knowledgeURL() { return '/v1/sessions/' + currentId + '/knowledge'; }
  function knowledgeForm(record) {
    knowledgeRecord = record;
    show('knowledge-editor',true); show('knowledge-delete',!!record);
    el('knowledge-kind').value = record ? record.kind : 'memory';
    el('knowledge-kind').disabled = !!record;
    el('knowledge-title').value = record ? record.title : '';
    el('knowledge-summary').value = record ? record.summary : '';
    el('knowledge-content').value = record ? record.content : '';
  }
  function knowledgeCall(method, url, value, callback) {
    var rev = ++knowledgeRevision;
    knowledgePending = true; text('knowledge-message',''); controls();
    request(method,url,value,function(error,result) {
      if (rev !== knowledgeRevision || !knowledgeOpen) { return; }
      knowledgePending = false;
      if (error) {
        text('knowledge-message',errorMessage(error)); controls();
        if (error.status === 401 || error.status === 403) { authenticateAgain(error); }
        return;
      }
      callback(result); controls();
    });
  }
  function loadKnowledge(append) {
    knowledgeOpen = true; knowledgeOwner = currentId + '|' + selectedWorkspace;
    show('knowledge-panel',true);
    if (!append) { knowledgeRecord = null; show('knowledge-editor',false); knowledgeQuery=el('knowledge-query').value; }
    var offset = append ? knowledgeOffset : 0;
    if (offset === null) { return; }
    knowledgeCall('GET',knowledgeURL()+'?query='+encodeURIComponent(knowledgeQuery)+'&offset='+offset,null,function(result) {
      if (!append) {
        clear('knowledge-list');
        var first=node('option','','选择记录'); first.value=''; el('knowledge-list').appendChild(first);
        el('knowledge-list').value='';
      }
      var rows = Array.isArray(result.records) ? result.records : [];
      rows.forEach(function(row) {
        if (!/^[a-f0-9]{32}$/.test(row.id || '')) { return; }
        var option = node('option','',(row.kind==='note'?'笔记 · ':'记忆 · ')+row.title);
        option.value=row.id; el('knowledge-list').appendChild(option);
      });
      knowledgeOffset = typeof result.nextOffset === 'number' ? result.nextOffset : null;
      show('knowledge-more',knowledgeOffset !== null);
      text('knowledge-message','共 '+(result.total || 0)+' 条记录');
    });
  }
  function closeSkills() {
    skillRecord = null;
    skillRevision += 1; skillsOpen = false; skillsPending = false;
    show('skills-panel',false); el('skills-toggle').setAttribute('aria-expanded','false');
  }
  function skillMessage(value) { text('skill-message',value || ''); }
  function skillForm(record) {
    skillRecord = record;
    var user = !record || record.source === 'user';
    show('skill-editor',user);
    show('skill-delete',!!record && user);
    text('skill-description',record ? record.description : '创建自己的可复用工作流程。');
    el('skill-name').value = record ? record.name : '';
    el('skill-name').readOnly = !!record;
    el('skill-title').value = record ? record.title : '';
    el('skill-summary').value = record ? record.description : '';
    el('skill-prompt').value = record ? record.prompt || '' : '';
    controls();
  }
  function skillCall(method, url, body, callback) {
    var revision = ++skillRevision; skillsPending = true; controls(); skillMessage('');
    request(method,url,body,function (error,result) {
      if (revision !== skillRevision || !skillsOpen) { return; }
      skillsPending = false;
      if (error) {
        skillMessage(errorMessage(error)); controls();
        if (error.status === 401 || error.status === 403) { authenticateAgain(error); }
        return;
      }
      callback(result); controls();
    });
  }
  function loadSkill(name) {
    skillRecord = null;
    if (!name) { skillForm(null); return; }
    skillCall('GET','/v1/skills/' + encodeURIComponent(name),null,skillForm);
  }
  function loadSkills(preferred) {
    skillCall('GET','/v1/skills',null,function (result) {
      var rows = Array.isArray(result.skills) ? result.skills : [];
      skillRows = {}; clear('skills-list');
      el('skills-list').appendChild(node('option','','请选择技能'));
      el('skills-list').children[0].value = '';
      rows.forEach(function(row) {
        if (!/^[a-z][a-z0-9-]{0,47}$/.test(row.name || '')) { return; }
        skillRows[row.name] = row;
        var option = node('option','',row.title + '  /' + row.name);
        option.value = row.name; el('skills-list').appendChild(option);
      });
      var chosen = preferred && skillRows[preferred] ? preferred : '';
      el('skills-list').value = chosen;
      loadSkill(chosen);
      if (result.warnings && result.warnings.length) { skillMessage('部分本地技能文件无法加载。'); }
    });
  }
  function taskError(value) { text('task-error', value); show('task-error', !!value); }
  function errorMessage(error) { return bounded((error.kind ? error.kind + '：' : '') + (error.message || '本机请求失败'), 1800); }
  function request(method, url, payload, callback, blob, timeout) {
    var xhr = new XMLHttpRequest(), finished = false;
    function done(error, result) { if (!finished) { finished = true; callback(error, result); } }
    try {
      xhr.open(method, url, true);
      xhr.timeout = timeout || (blob ? 20000 : 10000);
      xhr.setRequestHeader('Authorization', 'Bearer ' + token);
      if (blob) { xhr.responseType = 'blob'; }
      if (payload !== null) { xhr.setRequestHeader('Content-Type', 'application/json'); }
      xhr.onload = function () {
        var result;
        if (xhr.status >= 200 && xhr.status < 300 && blob) { done(null, xhr.response); return; }
        try { result = JSON.parse(xhr.responseText); } catch (ignore) { result = {}; }
        if (xhr.status < 200 || xhr.status >= 300) {
          done({kind: (result.error || {}).kind || 'http_' + xhr.status, message: (result.error || {}).message || '请求失败，请确认本机工作台仍在运行。安装版可再次点击快捷方式。', status: xhr.status});
        } else if (!result || typeof result !== 'object') {
          done({kind:'invalid_response', message:'本机服务返回了无法识别的数据。'});
        } else { done(null, result); }
      };
      xhr.onerror = function () { done({kind:'connection_error',message:'无法连接本机服务，请重新启动本机工作台。安装版可点击 Inner Harness 快捷方式。'}); };
      xhr.ontimeout = function () { done({kind:'request_timeout',message:'本机请求超时，正在等待恢复。'}); };
      xhr.send(payload === null ? null : JSON.stringify(payload));
    } catch (error) { done({kind:'browser_error',message:'浏览器无法完成本机请求，请使用 chat.cmd 控制台。'}); }
  }
  function stateLabel(state) {
    var labels = {idle:'尚未开始',running:'正在执行',cancel_requested:'正在停止',completed:'已完成',paused:'已暂停',cancelled:'已停止',failed:'执行失败',interrupted:'执行中断',waiting:'等待同步',limit_reached:'旧版轮次限制已触发'};
    return labels[state] || bounded(state, 100);
  }
  function setState(state) {
    resumable = state === 'paused' || state === 'cancelled' || state === 'limit_reached';
    text('task-state', stateLabel(state));
    el('task-state').className = 'state-badge' + (busy ? ' running' : state === 'paused' || state === 'limit_reached' ? ' paused' : state === 'failed' || state === 'interrupted' ? ' failed' : '');
    text('execution-label', stateLabel(state));
  }
  function schedule(epoch) {
    if (exitPending || stopped) { return; }
    if (timer !== null) { window.clearTimeout(timer); }
    timer = window.setTimeout(function () { timer = null; poll(epoch); }, busy ? 200 : 900);
  }
  function authenticateAgain(error) {
    generation += 1;
    ready = false; token = ''; polling = false; pending = false;
    if (timer !== null) { window.clearTimeout(timer); timer = null; }
    show('auth-panel', true); show('setup-panel',false); text('auth-error', errorMessage(error)); show('auth-error', true);
    text('connection-status', '需要本机访问令牌'); controls();
  }
  function retry(error, epoch) {
    if (epoch !== generation) { return; }
    polling = false;
    if (error.status === 401 || error.status === 403) { authenticateAgain(error); return; }
    busy = true;
    text('connection-status', '连接中断 · 正在重试');
    taskError(errorMessage(error)); setState('waiting'); controls(); schedule(epoch);
  }
  function rememberTask(value) {
    var id = value.sessionId;
    if (!/^[a-f0-9]{32}$/.test(id || '')) { return; }
    var record = taskRecords[id] || {sessionId:id,title:'新任务',pinned:false,archived:false,state:'idle'};
    var fields = ['title','pinned','archived','createdAt','updatedAt','preview','workspace','state','busy','readOnly'];
    for (var i=0;i<fields.length;i+=1) { if (value[fields[i]] !== undefined) { record[fields[i]] = value[fields[i]]; } }
    taskRecords[id] = record;
    return record;
  }
  function taskDate(value) {
    var date = new Date(value || ''), now = new Date();
    if (isNaN(date.getTime())) { return '尚未开始'; }
    if (date.toDateString() === now.toDateString()) { return ('0'+date.getHours()).slice(-2)+':'+('0'+date.getMinutes()).slice(-2); }
    return (date.getMonth()+1)+'月'+date.getDate()+'日';
  }
  function taskHeader() {
    var record = taskRecords[currentId] || {};
    currentArchived = record.archived === true;
    text('task-title',record.title || '新任务');
    el('task-title').setAttribute('title',record.title || '新任务');
    text('task-pin',record.pinned ? '取消置顶' : '置顶');
    text('task-archive',currentArchived ? '恢复任务' : '归档');
    show('archive-note',currentArchived);
    if (currentArchived) { text('task-state','已归档'); }
  }
  function taskButton(record) {
    var id = record.sessionId, button = node('button','task-item'+(id===currentId?' selected':''));
    button.type = 'button'; button.setAttribute('data-task-id',id);
    button.setAttribute('aria-current',id===currentId?'true':'false');
    button.setAttribute('title',(record.title || '新任务')+'\n'+(record.workspace || '')+'\n'+(record.preview || ''));
    button.appendChild(node('span','task-item-title',record.title || '新任务'));
    var info = node('span','task-item-info');
    info.appendChild(node('span','task-state-dot '+(record.state || 'idle')));
    var folder = (record.workspace || '').replace(/\\/g,'/').replace(/\/$/,'').split('/').pop();
    info.appendChild(node('span','',taskDate(record.updatedAt)+' · '+(record.readOnly ? '记录需检查' : stateLabel(record.state || 'idle'))+(folder?' · '+folder:'')));
    button.appendChild(info);
    button.addEventListener('click',function () {
      if (!ready || busy || pending || metadataPending || renaming || catalogPending || workspacePending || editingSettings || exitPending || stopped || record.readOnly) { return; }
      resetSession(id,true); navigationOpen = false; el('sidebar-toggle').setAttribute('aria-expanded','false');
      el('app-shell').className = 'app-shell';
    });
    taskButtons[id] = button;
    return button;
  }
  function renderTaskList() {
    clear('task-list'); taskButtons = {};
    el('task-list').setAttribute('aria-busy',catalogPending?'true':'false');
    var group = '', now = new Date(), shown = 0;
    for (var i=0;i<catalogRows.length;i+=1) {
      var record = taskRecords[catalogRows[i]];
      if (!record) { continue; }
      if ((record.archived===true)!==(catalogView==='archived')) { continue; }
      var date = new Date(record.updatedAt || '');
      var section = record.pinned ? '置顶' : catalogView==='archived' ? '已归档' : date.toDateString()===now.toDateString() ? '今天' : now.getTime()-date.getTime()<7*86400000 ? '最近七天' : '更早';
      if (section!==group) { el('task-list').appendChild(node('div','task-group-label',section)); group=section; }
      el('task-list').appendChild(taskButton(record)); shown+=1;
    }
    show('task-list-empty',shown===0);
    text('task-list-empty',catalogQuery?'没有找到匹配的任务。试试名称、摘要或文件夹。':catalogView==='archived'?'归档任务会保留在这里，可以随时恢复。':'还没有任务。选择工作目录，开始第一项工作。');
    show('task-more',nextOffset !== null);
    text('session-hint',catalogPending?'正在读取任务…':catalogTotal+' 项'+(catalogView==='archived'?'归档任务':'任务')+' · 保存在本机');
    el('tasks-active').className='task-view'+(catalogView==='active'?' active':'');
    el('tasks-archived').className='task-view'+(catalogView==='archived'?' active':'');
    el('tasks-active').setAttribute('aria-pressed',catalogView==='active'?'true':'false');
    el('tasks-archived').setAttribute('aria-pressed',catalogView==='archived'?'true':'false');
    controls();
  }
  function addSession(id,summary) {
    rememberTask(summary || {sessionId:id});
    if (!known[id]) {
      known[id]=true; sessions.push(id);
      if (sessions.length===1) { clear('session-select'); }
      var option=node('option','',(taskRecords[id] || {}).title || '新任务'); option.value=id; el('session-select').appendChild(option);
    }
    if (catalogView==='active' && !catalogQuery && !(taskRecords[id] || {}).archived && catalogRows.indexOf(id)<0) { catalogRows.push(id); }
    catalogTotal=Math.max(catalogTotal,catalogRows.length); renderTaskList();
  }
  function loadCatalog(append) {
    if (!ready || exitPending || stopped || (append && (catalogPending || nextOffset===null))) { return; }
    var sequence=++catalogSequence, offset=append?nextOffset:0;
    catalogPending=true; renderTaskList();
    request('GET','/v1/sessions?view='+catalogView+'&q='+encodeURIComponent(catalogQuery)+'&offset='+offset+'&limit=50',null,function (error,result) {
      if (sequence!==catalogSequence || exitPending || stopped) { return; }
      catalogPending=false;
      if (error || !result || !Array.isArray(result.sessions)) { text('session-hint',errorMessage(error || {message:'无法读取任务列表，请重试。'})); controls(); return; }
      if (!append) { catalogRows=[]; }
      for (var i=0;i<result.sessions.length;i+=1) {
        var record=rememberTask(result.sessions[i]);
        if (record && catalogRows.indexOf(record.sessionId)<0) { catalogRows.push(record.sessionId); }
      }
      catalogTotal=typeof result.total==='number'?result.total:catalogRows.length;
      nextOffset=typeof result.nextOffset==='number'?result.nextOffset:null;
      renderTaskList();
      if (result.warnings && result.warnings.length) { text('session-hint','部分任务记录不可用，原始记录保持不变。'); }
    });
  }
  function closeRename() { renaming=false; show('rename-form',false); show('rename-panel',false); show('rename-error',false); controls(); }
  function editMetadata(patch) {
    if (!ready || !currentId || busy || pending || metadataPending || workspacePending || editingSettings || exitPending || stopped) { return; }
    var id=currentId;
    generation+=1; polling=false; if (timer!==null) { window.clearTimeout(timer); timer=null; }
    var epoch=generation;
    metadataPending=true; controls();
    request('POST','/v1/sessions/'+id+'/metadata',patch,function (error,result) {
      if (epoch!==generation || id!==currentId || exitPending || stopped) { return; }
      metadataPending=false;
      if (error) { text('rename-error',errorMessage(error)); show('rename-error',renaming); taskError(errorMessage(error)); controls(); schedule(epoch); return; }
      rememberTask(result); closeRename(); taskHeader(); loadCatalog(false); controls(); schedule(epoch);
    });
  }
  function renderMessage(message) {
    if (message.role !== 'user' && message.role !== 'assistant') { return; }
    var content = message.content;
    if (!content && message.tool_calls && message.tool_calls.length) { content = '正在调用本机工具。'; }
    if (!content && !message.reasoning && !message.reasoning_content) { return; }
    var target = el('messages');
    if (messageCount >= MAX_MESSAGES && target.firstChild) { target.removeChild(target.firstChild); }
    else { messageCount += 1; }
    var localNotice = message.source === 'workbench';
    var item = node('article', 'message ' + message.role + (localNotice ? ' notice' : ''));
    item.appendChild(node('div','message-heading',localNotice ? '工作台' : message.role === 'user' ? '你' : '智能体'));
    var body = node('div','message-body');
    if (message.role === 'assistant') { answer(body, content); }
    else { body.textContent = bounded(content); }
    item.appendChild(body); target.appendChild(item);
    var thought = message.reasoning_content || message.reasoning;
    if (thought) {
      var reasoning = node('details','message-reasoning'); reasoning.appendChild(node('summary','','思考过程'));
      reasoning.appendChild(node('pre','',thought)); item.appendChild(reasoning);
    }
    show('welcome',false); el('conversation-scroll').scrollTop = el('conversation-scroll').scrollHeight;
    return item;
  }
  function finishStream(discard) {
    if (streamNode) {
      if (discard) { el('messages').removeChild(streamNode); messageCount -= 1; }
      else { streamNode.firstChild.textContent = '智能体 · 输出未完成'; streamNode.className = 'message assistant'; }
    }
    streamNode = null; streamBody = null; streamReasoning = null; streamContent = ''; streamThought = '';
  }
  function renderDelta(data) {
    if (data.requestId !== streamId) { return; }
    if (!streamNode) {
      streamNode = renderMessage({role:'assistant',content:'…'}); streamNode.className = 'message assistant streaming';
      streamNode.firstChild.textContent = '智能体 · 正在输出'; streamBody = streamNode.children[1];
    }
    streamContent = (streamContent + (data.content || '')).slice(0,MAX_TEXT);
    streamThought = (streamThought + (data.reasoning_content || data.reasoning || '')).slice(0,MAX_TEXT);
    answer(streamBody, streamContent || '正在思考…');
    if (streamThought) {
      if (!streamReasoning) {
        var details = node('details','message-reasoning'); details.appendChild(node('summary','','思考过程'));
        streamReasoning = node('pre'); details.appendChild(streamReasoning); streamNode.appendChild(details);
      }
      streamReasoning.textContent = streamThought;
    }
    show('welcome',false); el('conversation-scroll').scrollTop = el('conversation-scroll').scrollHeight;
  }
  function renderStep(event) {
    var data = event.data || {}, title = '', detail = '', output = '', failure = false;
    if (event.type === 'model.request') { title = '请求模型'; detail = '第 ' + data.attempt + ' 次请求 · ' + data.messages + ' 条上下文消息'; }
    else if (event.type === 'model.usage') { title = data.purpose === 'compaction' ? '摘要模型用量' : '模型用量'; detail = '输入 ' + data.promptTokens + ' · 输出 ' + data.completionTokens + ' · 合计 ' + data.totalTokens + ' tokens' + (data.source === 'provider' ? '（服务端实报）' : '（本地估算）'); }
    else if (event.type === 'context.compacted') { title = '上下文已压缩'; detail = '较早历史转为有界摘要，原始记录保留；摘要可能遗漏细节。'; }
    else if (event.type === 'context.summary_started') { title = '正在生成历史摘要'; }
    else if (event.type === 'context.checkpoint') { title = '语义摘要已保存'; detail = '压缩了 ' + data.removedTurns + ' 个历史回合，原始记录保留。'; }
    else if (event.type === 'context.summary_failed') { title = '语义摘要失败'; detail = '未覆盖已保存的历史摘要，可继续使用原始历史或本地摘录。'; }
    else if (event.type === 'agent.reminder') { title = '重复调用提醒'; detail = bounded(data.text,1800); }
    else if (event.type === 'tool.injection_suspected') { title = '工具内容提醒'; detail = '工具返回内容包含疑似指令，已向模型标记为不可信数据。'; }
    else if (event.type === 'plan.updated') {
      title = '计划与验收';
      detail = bounded(data.progress || '',2000);
      if (Array.isArray(data.items)) {
        output = data.items.map(function (item) {
          var status = {pending:'待处理',in_progress:'进行中',completed:'已完成'}[item.status] || item.status;
          return '[' + status + '] ' + (item.kind === 'acceptance' ? '验收 · ' : '') + item.description +
            (item.evidence ? '\n  依据：' + item.evidence : '');
        }).join('\n');
      }
    }
    else if (event.type === 'tool.result') {
      var result = data.result || {};
      failure = !!result.error || !!result.errorKind || (typeof result.exitCode === 'number' && result.exitCode !== 0);
      title = failure ? '本机工具返回异常' : '本机工具返回结果';
      detail = typeof result.exitCode === 'number' ? '退出码：' + result.exitCode : '';
      if (result.errorKind) { detail += ' · ' + result.errorKind; }
      if (result.error) { detail += ' ' + errorMessage(result.error); }
      if (result.sandbox && typeof result.sandbox.reason === 'string') { detail += ' · ' + bounded(result.sandbox.reason,1800); }
      if (result.cancelled) { detail += ' · 已取消'; }
      if (result.timedOut) { detail += ' · 超时'; }
      output = (result.stdout ? '输出\n' + bounded(result.stdout,6000) : '') + (result.stderr ? '\n错误输出\n' + bounded(result.stderr,6000) : '');
      if (result.fileResult) {
        output = bounded(JSON.stringify(result.fileResult, null, 2), 6000);
      }
    } else if (event.type === 'turn.end') {
      title = stateLabel(data.state);
      detail = data.stop && typeof data.stop.message === 'string' ? bounded(data.stop.message,1800) : data.error ? errorMessage(data.error) :
        data.state === 'limit_reached' ? '此历史回合触发了旧版次数限制。新版已移除此限制，可以点击继续任务。' : '本轮任务结束';
      failure = data.state === 'failed' || data.state === 'interrupted';
    } else if (event.type === 'turn.queued') { title = '任务已接收'; detail = '等待执行'; }
    else { return; }
    var target = el('timeline');
    if (stepCount >= MAX_STEPS && target.firstChild) { target.removeChild(target.firstChild); }
    else { stepCount += 1; }
    var item = node('li',failure ? 'failure' : ''); item.setAttribute('data-seq',String(event.seq));
    item.appendChild(node('strong','',title)); if (detail) { item.appendChild(node('p','',detail)); }
    if (output) { item.appendChild(node('pre','',output)); } target.appendChild(item); show('timeline-empty',false);
  }
  function renderContext(value) {
    if (!value || typeof value.contextWindow !== 'number' || typeof value.inputBudget !== 'number') { return; }
    var input = typeof value.estimatedInputTokens === 'number' ? value.estimatedInputTokens : 0;
    var calibration = typeof value.calibrationFactor === 'number'
      ? ' · 校准系数 ' + value.calibrationFactor.toFixed(2) + '（' + (value.calibrationSamples || 0) + ' 次样本）' : '';
    var schemas = value.toolSchemas;
    var tools = schemas ? ' · 工具 ' + schemas.loaded + '/' + schemas.total + ' 已加载' : '';
    text('context-budget','窗口 ' + value.contextWindow + ' · 输入容量 ' + value.inputBudget + ' · 当前估算 ' + input + ' tokens' + calibration + tools);
  }
  function renderUsage(value) {
    if (!value || typeof value.promptTokens !== 'number' || typeof value.completionTokens !== 'number' || typeof value.totalTokens !== 'number') { return; }
    var estimated = value.source !== 'provider';
    text('token-usage','最近调用：输入 ' + value.promptTokens + ' · 输出 ' + value.completionTokens + ' · 合计 ' + value.totalTokens + ' tokens' + (estimated ? '（本地估算）' : '（服务端实报）'));
    if (value.requestId && !Object.prototype.hasOwnProperty.call(usageSeen,value.requestId)) {
      usageSeen[value.requestId] = true; usageTotal += value.totalTokens; usageEstimated = usageEstimated || estimated;
    }
    text('token-total','本任务累计：' + usageTotal + ' tokens' + (usageEstimated ? '（含估算）' : ''));
  }
  function processEvents(events) {
    if (!Array.isArray(events)) { throw new Error('Invalid event list'); }
    for (var i = 0; i < events.length; i += 1) {
      var event = events[i];
      if (typeof event.seq !== 'number' || event.seq <= 0 || Math.floor(event.seq) !== event.seq || !event.data || typeof event.type !== 'string') { throw new Error('Invalid event'); }
      if (event.seq <= cursor) { continue; }
      if (event.seq !== cursor + 1) { throw new Error('Event gap'); }
      if (event.type === 'model.request') { finishStream(true); streamId = event.data.requestId || ''; }
      if (event.type === 'assistant.delta') { renderDelta(event.data); }
      if (event.type === 'context.status') { renderContext(event.data); }
      if (event.type === 'model.usage') { renderUsage(event.data); }
      if (event.type === 'context.checkpoint') {
        text('context-note','已保存语义摘要。下次请求与恢复会话时使用摘要，原始记录保留。');
      }
      if (event.type === 'context.compacted') {
        var batchCount = event.data.compactedToolBatches || 0;
        var compactedParts = [];
        if (event.data.removedTurns > 0) { compactedParts.push('较早历史'); }
        if (event.data.compressedToolResults > 0) { compactedParts.push(event.data.compressedToolResults + ' 条工具输出'); }
        if (batchCount > 0) { compactedParts.push('本轮 ' + batchCount + ' 批已完成工具调用'); }
        text('context-note', '已压缩' + compactedParts.join('、') + '。原始记录保留，摘要可能遗漏细节。');
      }
      if (event.type === 'turn.notice' || event.type === 'agent.reminder') {
        if (event.type === 'turn.notice') { finishStream(false); }
        renderMessage({role:'assistant',source:'workbench',content:event.data.message || event.data.text || ''});
      }
      if (event.type === 'message') {
        if ((event.data.message || {}).role === 'assistant') { finishStream(true); }
        var committedMessage = event.data.message || {};
        if (event.data.localOnly && committedMessage.role === 'assistant') {
          renderMessage({role:'assistant',source:'workbench',content:committedMessage.content});
        } else if (committedMessage.role === 'user' && typeof event.data.displayText === 'string') {
          renderMessage({role:'user',content:event.data.displayText});
        } else { renderMessage(committedMessage); }
      }
      if (event.type === 'turn.end') { finishStream(false); streamId = ''; }
      renderStep(event);
      cursor = event.seq;
    }
  }
  function downloadArtifact(path, button) {
    if (exitPending || stopped) { return; }
    var id = currentId, epoch = generation;
    button.disabled = true; text('download-status','正在下载 ' + path);
    var encoded = path.split('/').map(function (part) { return encodeURIComponent(part); }).join('/');
    request('GET','/v1/sessions/' + id + '/artifacts/' + encoded,null,function (error, blob) {
      if (epoch !== generation) { return; }
      button.disabled = false;
      if (error) { text('download-status',errorMessage(error)); return; }
      var filename = path.split('/').pop();
      try {
        if (window.navigator.msSaveOrOpenBlob) { window.navigator.msSaveOrOpenBlob(blob,filename); }
        else {
          var url = window.URL.createObjectURL(blob), anchor = node('a');
          anchor.href = url; anchor.download = filename; document.body.appendChild(anchor); anchor.click(); document.body.removeChild(anchor);
          window.setTimeout(function () { window.URL.revokeObjectURL(url); },30000);
        }
        text('download-status','已交给浏览器保存：' + filename);
      } catch (ignore) { text('download-status','浏览器无法保存文件；请在任务目录中取出文件，或使用 chat.cmd 控制台。'); }
    },true);
  }
  var artifactSignature = '';
  function renderArtifacts(files) {
    var signature = JSON.stringify(files);
    if (signature === artifactSignature) { return; }
    artifactSignature = signature; clear('artifact-list'); text('artifact-count',files.length); show('artifact-empty',files.length === 0);
    for (var i = 0; i < files.length; i += 1) {
      (function (file) {
        var card = node('div','artifact-card'), description=node('div','artifact-description');
        description.appendChild(node('strong','artifact-name',file.path));
        description.appendChild(node('span','artifact-meta',file.bytes + ' bytes')); card.appendChild(description);
        var button = node('button','','下载文件'); button.type = 'button';
        button.addEventListener('click',function () { downloadArtifact(file.path,button); });
        card.appendChild(button); el('artifact-list').appendChild(card);
      }(files[i]));
    }
  }
  function poll(epoch) {
    if (epoch !== generation || !currentId || !ready || polling || pending) { return; }
    polling = true;
    var id = currentId;
    request('GET','/v1/sessions/' + id + '/events?after=' + cursor,null,function (error,result) {
      if (epoch !== generation) { return; }
      if (error) { retry(error,epoch); return; }
      try { processEvents(result.events); } catch (ignore) { retry({kind:'invalid_events',message:'执行记录暂时无法同步，正在重试。'},epoch); return; }
      request('GET','/v1/sessions/' + id,null,function (statusError,status) {
        if (epoch !== generation) { return; }
        if (statusError) { retry(statusError,epoch); return; }
        polling = false;
        if (typeof status.busy !== 'boolean' || !Array.isArray(status.artifacts)) { retry({kind:'invalid_status',message:'任务状态暂时无法同步。'},epoch); return; }
        var wasBusy = (taskRecords[id] || {}).busy === true;
        busy = status.busy; cancelling = busy && status.state === 'cancel_requested';
        if (!permissionPending) { permissionMode = status.permissionMode === 'readonly' ? 'readonly' : 'auto'; }
        if (!workspacePending) {
          workspaceReady = status.workspaceSelected === true && status.workspaceReady === true;
          if (status.workspaceSelected === false) { setWorkspaceDisplay('',true); }
          else if (status.workspace) { setWorkspaceDisplay(status.workspace,true); }
          if (!workspaceReady) { text('workspace-feedback',status.workspaceSelected === false ? '此旧任务尚未选择工作文件夹，请选择并应用后继续。' : '工作文件夹不可用，请重新选择后继续。'); }
          else { text('workspace-feedback',el('workspace-path').value===selectedWorkspace?'工作文件夹已应用，材料和成果保存在此目录。':'目录修改尚未应用，请先点击“应用路径”。'); }
        }
        var summary = {}; for (var key in status) { if (Object.prototype.hasOwnProperty.call(status,key)) { summary[key]=status[key]; } }
        summary.sessionId=id; rememberTask(summary);
        setState(status.state); taskHeader(); renderTaskList(); taskError(status.error ? errorMessage(status.error) : '');
        renderContext(status.context);
        text('connection-status','已连接本机服务');
        renderArtifacts(status.artifacts); controls(); schedule(epoch);
        if (catalogSupported && wasBusy && !busy) { loadCatalog(false); }
      });
    });
  }
  function resetSession(id, startPoll) {
    closeKnowledge(); permissionMode = 'auto'; permissionPending = false;
    finishStream(true); streamId = '';
    generation += 1; currentId = id; cursor = 0; polling = false; artifactSignature = '';
    busy = !!id && startPoll; pending = false; cancelling = false; messageCount = 0; stepCount = 0;
    renaming=false; metadataPending=false; show('rename-panel',false); show('rename-form',false);
    usageSeen = {}; usageTotal = 0; usageEstimated = false;
    text('token-usage','尚无模型调用用量'); text('token-total','本任务累计：0 tokens');
    var configured = (appInfo || {}).model || {};
    text('context-budget','配置窗口 ' + (configured.context_window || 32768) + ' · 单次最大输出 ' + (configured.max_output_tokens || 4096) + ' tokens');
    text('context-note','服务返回用量时显示实报值，否则显示本地估算；失败或中断时统计可能不完整。');
    if (startPoll) { workspaceReady = false; setWorkspaceDisplay(''); }
    if (timer !== null) { window.clearTimeout(timer); timer = null; }
    clear('messages'); clear('timeline'); clear('artifact-list');
    show('welcome',true); show('timeline-empty',true); show('artifact-empty',true);
    text('artifact-count','0'); text('download-status',''); taskError(''); text('session-id',id ? '任务编号：' + id : '');
    el('session-select').value = id; setState(startPoll ? 'waiting' : 'idle'); taskHeader(); renderTaskList(); controls();
    if (startPoll) { poll(generation); }
  }
  function createSession(callback) {
    if (exitPending || stopped || metadataPending || renaming || busy || pending || permissionPending || workspacePending || editingSettings) { return; }
    if (!workspaceReady || !selectedWorkspace || el('workspace-path').value.replace(/^\s+|\s+$/g,'') !== selectedWorkspace) {
      taskError('请先选择并应用工作文件夹。'); controls(); return;
    }
    pending = true; controls();
    var epoch = generation;
    var createPayload = {workspace:selectedWorkspace};
    if (permissionMode === 'readonly') { createPayload.permission_mode = 'readonly'; }
    request('POST','/v1/sessions',createPayload,function (error,result) {
      if (epoch !== generation) { return; }
      pending = false;
      if (error) { if (error.kind === 'workspace_unavailable' || error.kind === 'workspace_required') { workspaceReady = false; } taskError(errorMessage(error)); controls(); return; }
      if (!/^[a-f0-9]{32}$/.test(result.sessionId || '')) { taskError('本机服务返回的任务编号无效。'); controls(); return; }
      addSession(result.sessionId,result); resetSession(result.sessionId,false);
      permissionMode = result.permissionMode === 'readonly' ? 'readonly' : 'auto';
      if (result.workspace) { setWorkspaceDisplay(result.workspace); }
      workspaceReady = result.workspaceReady === true; controls();
      if (callback) { callback(); } else { el('task-input').focus(); poll(generation); }
      if (catalogSupported) { loadCatalog(false); }
    });
  }
  function send(supplied) {
    var prompt = (typeof supplied === 'string' ? supplied : el('task-input').value).replace(/^\s+|\s+$/g,'');
    if (!prompt || !ready || busy || pending || permissionPending || exitPending || stopped || workspacePending || editingSettings || metadataPending || renaming || currentArchived) { return; }
    if (!workspaceReady || !selectedWorkspace) { taskError('请先选择并应用工作文件夹。'); controls(); return; }
    if (el('workspace-path').value.replace(/^\s+|\s+$/g,'') !== selectedWorkspace) {
      taskError('文件夹路径尚未应用，请先点击“应用路径”，再发送任务。'); return;
    }
    if (!currentId) { createSession(function () { send(supplied); }); return; }
    // Invalidate idle polling already in flight before starting another turn.
    generation += 1; polling = false;
    if (timer !== null) { window.clearTimeout(timer); timer = null; }
    pending = true; taskError(''); controls();
    var epoch = generation;
    request('POST','/v1/sessions/' + currentId + '/messages',{text:prompt,workspace:selectedWorkspace},function (error) {
      if (epoch !== generation) { return; }
      pending = false;
      if (error) {
        if (error.status === 401 || error.status === 403) { authenticateAgain(error); return; }
        if (error.kind === 'workspace_unavailable' || error.kind === 'workspace_required' || error.kind === 'workspace_changed') { workspaceReady = false; }
        taskError(errorMessage(error)); busy = true; setState('waiting'); controls(); schedule(epoch); return;
      }
      if (typeof supplied !== 'string') { el('task-input').value = ''; }
      busy = true; cancelling = false; rememberTask({sessionId:currentId,busy:true,state:'running'}); setState('running'); controls(); poll(epoch);
    });
  }
  function applyAppInfo(info) {
      var previousRecord=taskRecords[currentId];
      appInfo = info; editingSettings = false; expectedSettings = null;
      catalogSupported = typeof info.sessionsTotal==='number';
      catalogSequence+=1; catalogPending=false; metadataPending=false; renaming=false;
      if (searchTimer!==null) { window.clearTimeout(searchTimer); searchTimer=null; }
      selectedWorkspace = info.defaultWorkspace || '';
      workspaceReady = info.defaultWorkspaceReady === true;
      setWorkspaceDisplay(selectedWorkspace);
      show('setup-cancel',false);
      needsSetup = info.configured === false;
      show('auth-panel',false); show('setup-panel',needsSetup); show('workbench',!needsSetup);
      if (needsSetup) {
        text('setup-title','准备这台电脑的工作台'); el('setup-stream').checked = true;
        el('setup-lazy-tools').checked = true;
        el('setup-context-window').value = '32768'; el('setup-max-output').value = '4096';
        ready = false; busy = false; pending = false;
        text('connection-status','已连接本机服务 · 请配置模型');
        text('model-id','尚未配置模型'); text('model-url','在右侧填写实际部署信息'); text('data-dir',info.dataDir || '未提供目录');
        text('runtime-info','保存后检查本机运行环境'); text('code-setting','本机代码执行：尚未选择');
        controls(); el('setup-url').focus(); return;
      }
      ready = true; text('connection-status','已连接本机服务');
      text('model-id',(info.model || {}).id || '未配置模型'); text('model-url',(info.model || {}).base_url || '未配置地址'); text('data-dir',info.dataDir || '未提供目录');
      var runtime = info.runtime || {}, parts = [];
      if (runtime.python) { parts.push('Python ' + runtime.python); }
      var modules = runtime.modules || {};
      for (var name in modules) { if (Object.prototype.hasOwnProperty.call(modules,name)) { parts.push(name + ' ' + (modules[name].available ? modules[name].version || '可用' : '不可用')); } }
      text('runtime-info',parts.length ? parts.join(' · ') : '未启用脚本运行环境');
      text('code-setting',info.allowCode ? (info.allowShell ? '本机代码执行：Python 和 Shell' : '本机代码执行：Python') : '本机代码执行：已关闭');
      var sandbox = info.sandbox || {};
      text('sandbox-status',!info.allowCode ? '执行限制：代码执行关闭' : sandbox.mode === 'off' ? '执行限制：未配置系统隔离' : !sandbox.available ? '执行限制：暂不可用，脚本将被拒绝' : '执行限制：工作区写限制（部分隔离）；读取和网络仍开放。执行时验证是否生效。');
      var office = info.office || {};
      text('office-capabilities',Array.isArray(office.formats) ? office.formats.join(' · ') + (office.expanded ? '（日常办公包）' : '（基础包）') : '能力包未提供清单，请查看实际运行环境中的模块。');
      sessions = []; known = {}; taskRecords={}; catalogRows=[]; catalogTotal=0; nextOffset=null; catalogView='active'; catalogQuery=''; el('task-search').value=''; clear('session-select');
      var items = info.sessions || [];
      for (var i = 0; i < items.length; i += 1) { if (/^[a-f0-9]{32}$/.test(items[i].sessionId || '')) { addSession(items[i].sessionId,items[i]); } }
      catalogTotal=typeof info.sessionsTotal==='number'?info.sessionsTotal:catalogRows.length;
      nextOffset=typeof info.sessionsNextOffset==='number'?info.sessionsNextOffset:null;
      if (previousRecord && !previousRecord.readOnly && !known[previousRecord.sessionId]) {
        rememberTask(previousRecord); known[previousRecord.sessionId]=true; sessions.push(previousRecord.sessionId);
        var previousOption=node('option','',previousRecord.title || '新任务'); previousOption.value=previousRecord.sessionId; el('session-select').appendChild(previousOption);
      }
      var selectedId=known[currentId] && !(taskRecords[currentId] || {}).readOnly ? currentId : '';
      for (var candidate=0;!selectedId && candidate<sessions.length;candidate+=1) { if (!(taskRecords[sessions[candidate]] || {}).readOnly) { selectedId=sessions[candidate]; } }
      if (selectedId) { resetSession(selectedId,true); }
      else { if (!sessions.length) { el('session-select').appendChild(node('option','','尚无任务')); } resetSession('',false); }
  }
  function connect() {
    if (exitPending || stopped) { return; }
    generation += 1; ready = false; polling = false; finishSetup(); controls();
    var epoch = generation;
    text('connection-status','正在读取本机信息'); show('auth-error',false);
    request('GET','/v1/app',null,function (error,info) {
      if (epoch !== generation) { return; }
      if (error) { authenticateAgain(error); return; }
      applyAppInfo(info);
    });
  }
  function finishSetup(error) {
    setupPending = false; el('setup-submit').disabled = false; text('setup-submit',editingSettings ? '保存设置' : '保存并开始');
    if (error) { text('setup-error',errorMessage(error)); show('setup-error',true); }
  }
  function reconcileSetup(originalError, epoch) {
    text('setup-submit','正在确认配置…');
    request('GET','/v1/app',null,function (error,info) {
      if (epoch !== generation) { return; }
      if (error) {
        finishSetup(originalError || error);
        if (error.status === 401 || error.status === 403) { authenticateAgain(error); }
        return;
      }
      var saved = info.configured === true;
      if (editingSettings && expectedSettings) {
        var actual = info.model || {};
        saved = saved && actual.base_url === expectedSettings.base_url && actual.id === expectedSettings.model_id &&
          actual.stream === expectedSettings.stream && info.allowCode === expectedSettings.allow_code_execution &&
          (info.allowShell === true) === expectedSettings.allow_shell_execution &&
          (actual.lazy_tool_schemas !== false) === expectedSettings.lazy_tool_schemas &&
          (actual.context_window || 32768) === expectedSettings.context_window && (actual.max_output_tokens || 4096) === expectedSettings.max_output_tokens;
      }
      if (saved) { finishSetup(); applyAppInfo(info); }
      else { finishSetup(originalError || {kind:'setup_not_saved',message:'配置尚未保存，请检查本机服务后重试。'}); }
    });
  }
  var match = /^#token=([^&]*)$/.exec(window.location.hash);
  try {
    if (window.location.hash) { window.history.replaceState(null,'',window.location.pathname); }
  } catch (ignore) {
    token = ''; show('unsupported',true); show('auth-panel',false);
    if (window.location.replace) { window.location.replace(window.location.pathname); }
    return;
  }
  try { if (match) { token = decodeURIComponent(match[1]); } } catch (invalidFragment) { token = ''; }
  var probe;
  try { probe = new XMLHttpRequest(); } catch (ignoreXHR) { probe = null; }
  if (!probe || !('responseType' in probe) || !window.Blob || !window.JSON || !window.history || !window.history.replaceState || !el('task-form').addEventListener || !('textContent' in el('messages')) || (!window.navigator.msSaveOrOpenBlob && !(window.URL && window.URL.createObjectURL && 'download' in document.createElement('a')))) {
    token = ''; show('unsupported',true); show('auth-panel',false); text('connection-status','请使用控制台'); return;
  }
  el('permission-readonly').addEventListener('change',function () {
    var mode = el('permission-readonly').checked ? 'readonly' : 'auto';
    if (el('permission-readonly').disabled || permissionPending) { controls(); return; }
    if (!currentId) { permissionMode=mode; controls(); return; }
    generation += 1; polling=false;
    if (timer !== null) { window.clearTimeout(timer); timer=null; }
    permissionPending=true; controls();
    var epoch=generation;
    request('POST','/v1/sessions/'+currentId+'/permission',{mode:mode},function(error,result) {
      if (epoch!==generation) { return; }
      permissionPending=false;
      if (error) { taskError(errorMessage(error)); }
      else { permissionMode=result.permissionMode === 'readonly' ? 'readonly' : 'auto'; taskError(''); }
      controls(); poll(epoch);
    });
  });
  el('knowledge-load').addEventListener('click',function () {
    if (!el('knowledge-load').disabled) { loadKnowledge(false); }
  });
  el('knowledge-search').addEventListener('click',function () { if (!knowledgePending) { loadKnowledge(false); } });
  el('knowledge-more').addEventListener('click',function () { if (!knowledgePending) { loadKnowledge(true); } });
  el('knowledge-new').addEventListener('click',function () {
    if (el('knowledge-new').disabled) { return; }
    knowledgeOpen = true; knowledgeOwner = currentId + '|' + selectedWorkspace;
    show('knowledge-panel',true); knowledgeForm(null); controls();
  });
  el('knowledge-list').addEventListener('change',function () {
    if (!this.value) { show('knowledge-editor',false); knowledgeRecord=null; return; }
    knowledgeCall('GET',knowledgeURL()+'/'+encodeURIComponent(this.value),null,knowledgeForm);
  });
  el('knowledge-save').addEventListener('click',function () {
    if (el('knowledge-save').disabled) { return; }
    var value = {kind:el('knowledge-kind').value,title:el('knowledge-title').value,
                 summary:el('knowledge-summary').value,content:el('knowledge-content').value};
    if (knowledgeRecord) { value.id=knowledgeRecord.id; }
    knowledgeCall('POST',knowledgeURL(),value,function () { loadKnowledge(false); });
  });
  el('knowledge-delete').addEventListener('click',function () {
    if (el('knowledge-delete').disabled || !knowledgeRecord) { return; }
    if (!window.confirm('删除本条工作区知识？')) { return; }
    knowledgeCall('DELETE',knowledgeURL()+'/'+encodeURIComponent(knowledgeRecord.id),null,function () { loadKnowledge(false); });
  });
  el('skills-toggle').addEventListener('click',function () {
    if (skillsOpen) { closeSkills(); controls(); return; }
    if (el('skills-toggle').disabled) { return; }
    skillsOpen = true; show('skills-panel',true); el('skills-toggle').setAttribute('aria-expanded','true');
    skillRecord = null; loadSkills('');
  });
  el('skill-close').addEventListener('click',function () { closeSkills(); controls(); });
  el('skills-list').addEventListener('change',function () { if (!skillsPending) { loadSkill(this.value); } });
  el('skill-new').addEventListener('click',function () { if (!el('skill-new').disabled) { el('skills-list').value = ''; skillForm(null); } });
  el('skill-use').addEventListener('click',function () {
    if (el('skill-use').disabled || !skillRecord) { return; }
    var command = '/' + skillRecord.name;
    var draft = el('task-input').value;
    var prefix = /^\s*\/([a-z][a-z0-9-]*)(?:\s+|$)/.exec(draft);
    if (prefix && Object.prototype.hasOwnProperty.call(skillRows,prefix[1])) { draft = draft.slice(prefix[0].length); }
    el('task-input').value = command + ' ' + draft;
    text('skills-selection','/' + skillRecord.name);
    closeSkills(); controls(); el('task-input').focus();
  });
  el('skill-save').addEventListener('click',function () {
    if (el('skill-save').disabled) { return; }
    var value = {name:el('skill-name').value.trim(),title:el('skill-title').value,
                 description:el('skill-summary').value,prompt:el('skill-prompt').value};
    skillCall('POST','/v1/skills',value,function (result) { loadSkills(result.name); });
  });
  el('skill-delete').addEventListener('click',function () {
    if (el('skill-delete').disabled || !skillRecord || skillRecord.source !== 'user') { return; }
    if (!window.confirm('删除技能 /' + skillRecord.name + '？')) { return; }
    skillCall('DELETE','/v1/skills/' + encodeURIComponent(skillRecord.name),null,function () { loadSkills(''); });
  });
  el('task-form').addEventListener('submit',function (event) { event.preventDefault(); send(); });
  el('resume-button').addEventListener('click',function () {
    if (!resumable || busy || pending || currentArchived || metadataPending || renaming) { return; }
    send('继续当前任务。先检查已有文件和最近执行结果，接着完成未完成的部分；不要重复已经完成的操作。');
  });
  el('exit-app').addEventListener('click',function () {
    if (!token || exitPending || stopped) { return; }
    if (!window.confirm('退出本机工作台将停止所有任务和正在运行的脚本。确认退出？')) { return; }
    exitPending = true; generation += 1; ready = false; polling = false;
    if (timer !== null) { window.clearTimeout(timer); timer = null; }
    controls(); text('connection-status','正在停止本机服务…');
    request('POST','/v1/app/exit',{},function (error,result) {
      exitPending = false;
      if (error || result.stopping !== true) {
        taskError(errorMessage(error || {message:'本机服务未确认停止。'}));
        connect(); return;
      }
      stopped = true; token = ''; busy = false; pending = false; cancelling = false;
      controls(); show('auth-panel',false); show('setup-panel',false);
      var fields = document.querySelectorAll('button,input,textarea,select');
      for (var i = 0; i < fields.length; i += 1) { fields[i].disabled = true; }
      text('connection-status','本机服务已停止 · 可以关闭此页面');
      text('task-state','已停止'); text('execution-label','已停止');
    });
  });
  function setWorkspaceDisplay(path, preserveDraft) {
    var draft = preserveDraft && el('workspace-path').value !== selectedWorkspace;
    selectedWorkspace = path || '';
    if (!draft) { el('workspace-path').value = selectedWorkspace; }
    text('workspace-current',selectedWorkspace || '尚未选择，无法开始任务');
  }
  function applyWorkspace(path) {
    path = path.replace(/^\s+|\s+$/g,'');
    if (!path) { text('workspace-feedback','请选择文件夹或填写绝对路径。'); return; }
    el('workspace-path').value = path;
    workspaceReady = false;
    // Invalidate status requests captured before the folder change.
    generation += 1; polling = false;
    if (timer !== null) { window.clearTimeout(timer); timer = null; }
    workspacePending = true; controls(); text('workspace-feedback','正在检查工作文件夹…');
    var epoch = generation, id = currentId;
    function saveDefault() {
      request('POST','/v1/workspace',{workspace:path},function (error,result) {
        if (epoch !== generation) { return; }
        workspacePending = false;
        if (error) { text('workspace-feedback',errorMessage(error)); }
        else { setWorkspaceDisplay(result.workspace); workspaceReady = true; text('workspace-feedback','工作文件夹已应用。后续脚本在这里读写，旧文件不会搬移。'); }
        controls(); if (id && !polling) { poll(generation); }
      });
    }
    if (id) {
      request('POST','/v1/sessions/' + id + '/workspace',{workspace:path},function (error,result) {
        if (epoch !== generation) { return; }
        if (error) { workspacePending = false; text('workspace-feedback',errorMessage(error)); controls(); schedule(generation); return; }
        setWorkspaceDisplay(result.workspace); artifactSignature = ''; saveDefault();
      });
    } else { saveDefault(); }
  }
  el('workspace-apply').addEventListener('click',function () {
    if (ready && !busy && !pending && !workspacePending && !metadataPending && !renaming && !currentArchived && !editingSettings && !exitPending && !stopped) { applyWorkspace(el('workspace-path').value); }
  });
  el('workspace-path').addEventListener('input',function () { controls(); });
  el('workspace-pick').addEventListener('click',function () {
    if (!ready || busy || pending || workspacePending || metadataPending || renaming || currentArchived || editingSettings || exitPending || stopped) { return; }
    workspacePending = true; controls(); text('workspace-feedback','请在系统弹窗中选择文件夹；如未看到，请检查后台窗口。');
    var epoch = generation;
    request('POST','/v1/workspace/pick',{},function (error,result) {
      if (epoch !== generation) { return; }
      workspacePending = false; controls();
      if (error) { text('workspace-feedback',errorMessage(error) + ' 也可以直接粘贴路径后点击“应用路径”。'); return; }
      if (result.cancelled) { text('workspace-feedback','已取消选择，工作文件夹保持原样。'); return; }
      applyWorkspace(result.workspace);
    },false,600000);
  });
  el('model-settings').addEventListener('click',function () {
    if (!ready || busy || pending || setupPending || workspacePending || metadataPending || renaming || exitPending || stopped) { return; }
    editingSettings = true; show('setup-panel',true); show('workbench',false); show('setup-cancel',true); show('setup-error',false);
    var model = (appInfo || {}).model || {};
    text('setup-title','模型设置'); text('setup-submit','保存设置');
    text('setup-key-hint',model.hasKey ? '已保存 · 留空保留原密钥' : '可选 · 尚未保存密钥');
    el('setup-url').value = model.base_url || ''; el('setup-model').value = model.id || '';
    el('setup-key').value = ''; el('setup-clear-key').checked = false;
    el('setup-stream').checked = model.stream !== false; el('setup-allow-code').checked = appInfo.allowCode === true;
    el('setup-allow-shell').checked = appInfo.allowShell === true;
    el('setup-lazy-tools').checked = model.lazy_tool_schemas !== false;
    el('setup-context-window').value = String(model.context_window || 32768);
    el('setup-max-output').value = String(model.max_output_tokens || 4096);
    controls(); el('setup-url').focus();
  });
  el('setup-cancel').addEventListener('click',function () {
    if (setupPending || exitPending || stopped) { return; }
    editingSettings = false; expectedSettings = null; el('setup-key').value = '';
    show('setup-panel',false); show('workbench',true); controls();
  });
  el('setup-form').addEventListener('submit',function (event) {
    event.preventDefault();
    if (!token || (!needsSetup && !editingSettings) || setupPending || exitPending || stopped) { return; }
    var baseUrl = el('setup-url').value.replace(/^\s+|\s+$/g,''), modelId = el('setup-model').value.replace(/^\s+|\s+$/g,'');
    if (!baseUrl || !modelId) { text('setup-error','请填写实际模型接口地址和精确的模型 ID。'); show('setup-error',true); return; }
    var contextWindow = Number(el('setup-context-window').value), maxOutput = Number(el('setup-max-output').value);
    if (Math.floor(contextWindow) !== contextWindow || contextWindow < 1024 || contextWindow > 2097152 || Math.floor(maxOutput) !== maxOutput || maxOutput < 128 || maxOutput > 65536 || contextWindow - maxOutput - Math.max(128,Math.ceil(contextWindow / 20)) < 256) {
      text('setup-error','请填写有效上下文窗口和输出上限：窗口 1024–2097152，输出 128–65536；扣除输出与安全余量后，至少保留 256 tokens 输入容量。'); show('setup-error',true); return;
    }
    var payload = {base_url:baseUrl,model_id:modelId,api_key:el('setup-key').value,allow_code_execution:el('setup-allow-code').checked === true,
      allow_shell_execution:el('setup-allow-shell').checked === true,
      lazy_tool_schemas:el('setup-lazy-tools').checked === true,
      stream:el('setup-stream').checked === true,clear_api_key:el('setup-clear-key').checked === true,context_window:contextWindow,max_output_tokens:maxOutput};
    expectedSettings = {base_url:baseUrl,model_id:modelId,stream:payload.stream,allow_code_execution:payload.allow_code_execution,allow_shell_execution:payload.allow_shell_execution,lazy_tool_schemas:payload.lazy_tool_schemas,context_window:contextWindow,max_output_tokens:maxOutput};
    generation += 1; var epoch = generation;
    setupPending = true; el('setup-submit').disabled = true; text('setup-submit','正在保存…'); show('setup-error',false);
    // Clear the visible password immediately; keep no model credential in page state.
    el('setup-key').value = '';
    request('POST',editingSettings ? '/v1/settings' : '/v1/setup',payload,function (error,result) {
      if (epoch !== generation) { return; }
      if (error) {
        if (error.kind === 'request_timeout' || error.kind === 'connection_error' || error.status === 409) { reconcileSetup(error,epoch); return; }
        finishSetup(error);
        if (error.status === 401 || error.status === 403) { authenticateAgain(error); }
        return;
      }
      if (result.configured !== true) { finishSetup({kind:'setup_not_saved',message:'配置尚未保存，请检查本机服务。'}); return; }
      reconcileSetup(null,epoch);
    },false,30000);
    payload.api_key = '';
  });
  el('task-input').addEventListener('input',controls);
  el('task-input').addEventListener('compositionstart',function () { composing = true; });
  el('task-input').addEventListener('compositionend',function () { composing = false; });
  el('task-input').addEventListener('keydown',function (event) { if (event.keyCode === 13 && !event.shiftKey && !event.isComposing && !composing) { event.preventDefault(); send(); } });
  el('new-task').addEventListener('click',function () { if (ready && !busy && !pending && !permissionPending && !metadataPending && !renaming) { createSession(); } });
  el('session-select').addEventListener('change',function () { if (ready && !busy && !pending && !permissionPending && !metadataPending && !renaming && !workspacePending && !editingSettings && known[this.value]) { resetSession(this.value,true); } });
  el('task-search').addEventListener('input',function () {
    if (!ready || exitPending || stopped) { return; }
    catalogQuery=this.value.replace(/^\s+|\s+$/g,''); catalogSequence+=1; catalogPending=true; controls();
    if (searchTimer!==null) { window.clearTimeout(searchTimer); }
    searchTimer=window.setTimeout(function () { searchTimer=null; loadCatalog(false); },180);
  });
  function changeTaskView(view) {
    if (!ready || metadataPending || exitPending || stopped) { return; }
    catalogView=view; nextOffset=null; loadCatalog(false);
  }
  el('tasks-active').addEventListener('click',function () { changeTaskView('active'); });
  el('tasks-archived').addEventListener('click',function () { changeTaskView('archived'); });
  el('task-more').addEventListener('click',function () { loadCatalog(true); });
  el('task-rename').addEventListener('click',function () {
    if (el('task-rename').disabled || !currentId) { return; }
    renaming=true; el('rename-title').value=(taskRecords[currentId] || {}).title || '';
    show('rename-panel',true); show('rename-form',true); show('rename-error',false); controls(); el('rename-title').focus();
  });
  el('rename-title').addEventListener('compositionstart',function () { renameComposing=true; });
  el('rename-title').addEventListener('compositionend',function () { renameComposing=false; });
  el('rename-title').addEventListener('keydown',function (event) {
    if ((event.keyCode===13 || event.which===13) && (renameComposing || event.isComposing)) { event.preventDefault(); }
    if ((event.keyCode===27 || event.which===27) && !metadataPending) { closeRename(); }
  });
  el('rename-cancel').addEventListener('click',function () { if (!metadataPending) { closeRename(); } });
  el('rename-form').addEventListener('submit',function (event) {
    event.preventDefault(); if (!renaming || renameComposing || metadataPending) { return; }
    var title=el('rename-title').value.replace(/^\s+|\s+$/g,'');
    if (!title || title.length>80 || /[\x00-\x1f\x7f]/.test(title)) { text('rename-error','请输入1–80字的单行任务名称。'); show('rename-error',true); return; }
    editMetadata({title:title});
  });
  el('task-pin').addEventListener('click',function () {
    if (el('task-pin').disabled || currentArchived) { return; }
    editMetadata({pinned:!(taskRecords[currentId] || {}).pinned});
  });
  el('task-archive').addEventListener('click',function () {
    if (el('task-archive').disabled) { return; }
    if (!currentArchived && !window.confirm('归档后会从最近任务中收起，记录和工作文件全部保留，可随时恢复。确认归档？')) { return; }
    editMetadata({archived:!currentArchived});
  });
  function setInspector(open) {
    inspectorOpen=open; show('inspector-panel',open); el('inspector-toggle').setAttribute('aria-expanded',open?'true':'false');
    el('workbench').className='workbench'+(open?' inspector-open':'');
  }
  el('inspector-toggle').addEventListener('click',function () { setInspector(!inspectorOpen); });
  el('inspector-close').addEventListener('click',function () { setInspector(false); el('inspector-toggle').focus(); });
  el('sidebar-toggle').addEventListener('click',function () {
    navigationOpen=!navigationOpen; el('app-shell').className='app-shell'+(navigationOpen?' nav-open':'');
    el('sidebar-toggle').setAttribute('aria-expanded',navigationOpen?'true':'false');
  });
  function inspectorTab(events) {
    show('execution-section',events); show('artifact-section',!events);
    el('inspector-files').className='inspector-tab'+(!events?' active':'');
    el('inspector-events').className='inspector-tab'+(events?' active':'');
    el('inspector-files').setAttribute('aria-pressed',!events?'true':'false');
    el('inspector-events').setAttribute('aria-pressed',events?'true':'false');
  }
  el('inspector-files').addEventListener('click',function () { inspectorTab(false); });
  el('inspector-events').addEventListener('click',function () { inspectorTab(true); });
  setInspector(false); inspectorTab(false);
  el('cancel-button').addEventListener('click',function () {
    if (!busy || pending || cancelling || !currentId || exitPending || stopped) { return; }
    cancelling = true; controls(); var epoch = generation;
    request('POST','/v1/sessions/' + currentId + '/cancel',{},function (error) {
      if (epoch !== generation) { return; }
      if (error) { cancelling = false; taskError(errorMessage(error)); controls(); }
      else { setState('cancel_requested'); }
      if (!polling) { schedule(epoch); }
    });
  });
  el('auth-form').addEventListener('submit',function (event) {
    event.preventDefault(); if (exitPending || stopped) { return; }
    var value = el('local-token').value.replace(/^\s+|\s+$/g,''); el('local-token').value = '';
    if (!value) { text('auth-error','请从数据目录 .private/backend-token 文件复制本机口令；它不是模型 API 密钥。'); show('auth-error',true); return; }
    token = value; connect();
  });
  controls();
  if (token) { connect(); } else { show('auth-panel',true); text('connection-status','需要本机访问令牌'); }
}());
