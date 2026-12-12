/* Actual browser build workflow without persisted history. No model/API. */
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),cp=require('node:child_process'),crypto=require('node:crypto');
(async()=>{
 const smoke=process.argv.includes('--smoke');
 const root=process.cwd(),base=path.join(root,'research/.local/build-tool-ui-'+Date.now());fs.mkdirSync(base,{recursive:true});fs.mkdirSync(path.join(base,'downloads'));
 const session=JSON.parse(fs.readFileSync(path.join(root,'artifacts/build-console/.session.json'),'utf8'));
 const origin='http://127.0.0.1:'+session.port,auth={'Authorization':'Bearer '+session.token};
 const pause=ms=>new Promise(r=>setTimeout(r,ms));
 const phase=text=>{fs.writeFileSync(path.join(base,'phase.txt'),text);console.log(text);};
 const chrome=cp.spawn('C:/Program Files/Google/Chrome/Application/chrome.exe',['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check','--remote-debugging-port=0','--user-data-dir='+path.join(base,'chrome'),'about:blank'],{windowsHide:true,stdio:'ignore'});
 let ws;const facts={passed:false,realBuilds:[],browserExceptions:[]};
 try{
  const deadline=Date.now()+30000;while(!fs.existsSync(path.join(base,'chrome/DevToolsActivePort'))){if(Date.now()>deadline)throw Error('Browser did not start');await pause(100);}
  const port=fs.readFileSync(path.join(base,'chrome/DevToolsActivePort'),'utf8').split('\n')[0];
  const targets=await(await fetch('http://127.0.0.1:'+port+'/json')).json();ws=new WebSocket(targets.find(t=>t.type==='page').webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
  let number=0;const waiting=new Map();
  ws.addEventListener('message',event=>{const value=JSON.parse(event.data);if(value.id){const p=waiting.get(value.id);if(p){waiting.delete(value.id);value.error?p.reject(Error(value.error.message)):p.resolve(value.result);}}else if(value.method==='Runtime.exceptionThrown')facts.browserExceptions.push(value.params.exceptionDetails);});
  const call=(method,params={})=>new Promise((resolve,reject)=>{const id=++number;waiting.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
  const evaluate=async expression=>{const result=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(result.exceptionDetails)throw Error(JSON.stringify(result.exceptionDetails));return result.result.value;};
  const until=async(expression,timeout=30000)=>{const end=Date.now()+timeout;while(!await evaluate(expression)){if(Date.now()>end)throw Error('Wait timed out: '+expression);await pause(150);}};
  const screenshot=async name=>{const result=await call('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(base,name+'.png'),Buffer.from(result.data,'base64'));};
  const select=async(name,value)=>{await evaluate('document.querySelector('+JSON.stringify('input[name="'+name+'"][value="'+value+'"]')+').click()');};
  const api=async route=>{const response=await fetch(origin+route,{headers:auth});assert.equal(response.status,200);return response.json();};
  async function build(label,timeout){
   phase('Real build: '+label);const priorId=await evaluate("document.getElementById('run-id').textContent");await evaluate("document.getElementById('build').click()");
   await until("document.getElementById('run-panel').hidden===false && document.getElementById('run-id').textContent!=="+JSON.stringify(priorId));
   const id=await evaluate("document.getElementById('run-id').textContent");
   await until("['文件已校验','构建失败'].includes(document.getElementById('run-state').textContent)",timeout);
   const job=await api('/api/jobs/'+id);assert.equal(job.state,'completed',JSON.stringify(job));assert.equal(job.targetQualified,false);
   for(const artifact of job.artifacts){const response=await fetch(origin+'/api/jobs/'+id+'/artifacts/'+job.artifacts.indexOf(artifact),{headers:auth});assert.equal(response.status,200);const contents=Buffer.from(await response.arrayBuffer());assert.equal(crypto.createHash('sha256').update(contents).digest('hex'),artifact.sha256);}
   facts.realBuilds.push({id,target:job.target,scene:job.scene,format:job.format,artifacts:job.artifacts,targetQualified:job.targetQualified});
   return job;
  }
  await call('Runtime.enable');await call('Page.enable');await call('Browser.setDownloadBehavior',{behavior:'allow',downloadPath:path.join(base,'downloads')});
  await call('Emulation.setDeviceMetricsOverride',{width:1440,height:1100,deviceScaleFactor:1,mobile:false});
  await call('Page.navigate',{url:origin+'/#token='+session.token});
  await until("document.querySelectorAll('input[name=target]').length===4 && !document.getElementById('build').disabled");
  assert.equal(await evaluate("document.querySelectorAll('input[name=target]:disabled').length"),2);
  assert.equal(await evaluate("location.hash"),'');assert.equal(await evaluate("document.getElementById('run-panel').hidden"),true);facts.initialStateEmpty=true;await screenshot('initial');
  await select('scene','word-basic');assert.equal(await evaluate("document.querySelectorAll('#dependencies li').length"),2);
  const word=await build('Windows Word ZIP',90000);await screenshot('word-built');
  const sidecarIndex=word.artifacts.findIndex(x=>x.name.endsWith('.zip.sha256'));
  await evaluate('document.querySelectorAll("#artifacts .artifact > button")['+sidecarIndex+'].click()');
  const download=path.join(base,'downloads',word.artifacts[sidecarIndex].name),downloadEnd=Date.now()+20000;
  while(!fs.existsSync(download)){if(Date.now()>downloadEnd)throw Error('Browser Blob download did not finish');await pause(100);}
  assert.equal(crypto.createHash('sha256').update(fs.readFileSync(download)).digest('hex'),word.artifacts[sidecarIndex].sha256);facts.browserDownloadVerified=true;
  phase('Responsive layout');
  for(const width of [1440,1024,800,420]){
   await call('Emulation.setDeviceMetricsOverride',{width,height:1100,deviceScaleFactor:1,mobile:false});await pause(100);
   assert.equal(await evaluate('document.documentElement.scrollWidth>innerWidth'),false,'No page overflow at '+width);
   assert.equal(await evaluate("Array.from(document.querySelectorAll('.artifact')).some(e=>e.scrollWidth>e.clientWidth+1)"),false,'Artifact containment at '+width);
   await screenshot('layout-'+width);
  }
  await call('Emulation.setDeviceMetricsOverride',{width:1440,height:1100,deviceScaleFactor:1,mobile:false});
  await select('target','kylin-v10-x64');assert.equal(await evaluate("document.getElementById('build').disabled"),true);assert.equal(await evaluate("document.querySelector('input[name=scene][value=word-basic]').disabled"),true);
  await select('scene','office-common');assert.equal(await evaluate("document.getElementById('format').value"),'archive');assert.equal(await evaluate("document.querySelectorAll('#dependencies li').length"),12);
  await screenshot('linux-plan');if(!smoke){await build('Kylin office TAR.GZ',300000);await screenshot('linux-built');}
  await select('target','win7-x64');await until("!document.getElementById('build').disabled");
  await evaluate("document.getElementById('format').value='installer';document.getElementById('format').dispatchEvent(new Event('change'))");
  if(!smoke){const windows=await build('Windows office EXE and ZIP',180000);assert(windows.artifacts.some(x=>x.name.endsWith('.exe')));await screenshot('installer-built');}
  phase('Current build reload and error boundary');
  await call('Page.reload');await until("document.getElementById('run-panel').hidden===false && !document.getElementById('build').disabled");
  assert.equal(await evaluate("document.getElementById('auth-note').hidden"),true);
  assert.equal(await evaluate("document.getElementById('history')===null && document.querySelectorAll('.history-row').length===0"),true);
  const oldList=await fetch(origin+'/api/jobs',{headers:auth});assert.equal(oldList.status,404);
  const current=await api('/api/build/current');assert(current.job);
  assert.equal(fs.existsSync(path.join(root,'artifacts/build-console',current.job.id,'job.json')),false);
  facts.noPersistedJobMetadata=true;
  const rejected=await fetch(origin+'/api/build',{method:'POST',headers:{...auth,'Content-Type':'application/json'},body:JSON.stringify({target:'ubuntu-x64',scene:'office-common',format:'archive'})});assert.equal(rejected.status,400);
  assert.deepEqual(facts.browserExceptions,[]);facts.passed=true;facts.viewports=[1440,1024,800,420];facts.currentReload=true;facts.noHistoryUI=true;facts.unavailableTargetsBlocked=true;facts.selectionDependenciesVerified=true;
  await call('Browser.close');
 }catch(error){facts.error=error.stack;throw error;}
 finally{fs.writeFileSync(path.join(base,'results.json'),JSON.stringify(facts,null,2));if(ws)ws.close();chrome.kill();phase('Evidence: '+path.join(base,'results.json'));}
})().catch(error=>{console.error(error.stack);process.exitCode=1;});
