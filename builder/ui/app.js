(function(){
  'use strict';
  var token='',data=null,target='win7-x64',scene='office-common',format='portable',activeId=null,submitting=false,stopped=false;
  var el=function(id){return document.getElementById(id);};
  var node=function(tag,cls,text){var n=document.createElement(tag);if(cls){n.className=cls;}if(text!==undefined){n.textContent=text;}return n;};
  function error(text){el('page-error').textContent=text||'';el('page-error').hidden=!text;}
  function toast(text){el('toast').textContent=text;el('toast').hidden=false;setTimeout(function(){el('toast').hidden=true;},3200);}
  function request(method,path,body){
    var headers={'Authorization':'Bearer '+token};if(body!==undefined){headers['Content-Type']='application/json';}
    return fetch(path,{method:method,headers:headers,body:body!==undefined?JSON.stringify(body):undefined,cache:'no-store'}).then(function(response){
      if(response.status===401){el('auth-note').hidden=false;throw new Error('构建会话已失效，请从启动入口重新打开。');}
      return response.json().then(function(value){if(!response.ok){throw new Error(value.error||'本机请求失败。');}return value;});
    });
  }
  function stateLabel(value){return {queued:'等待中',running:'构建中',completed:'文件已校验',failed:'构建失败',interrupted:'已中断'}[value]||value;}
  function find(list,id){return list.filter(function(value){return value.id===id;})[0];}
  function recipe(){return data&&data.recipes.filter(function(r){return r.target===target&&r.scene===scene&&r.format===format;})[0];}
  function renderChoices(){
    var focused=document.activeElement,focusName=focused&&focused.name,focusValue=focused&&focused.value;
    var targets=el('targets');targets.textContent='';
    data.targets.forEach(function(value){
      var card=node('label','platform-card'+(value.id===target?' selected':'')+(!value.enabled?' unavailable':''));
      var input=node('input');input.type='radio';input.name='target';input.value=value.id;input.checked=value.id===target;input.disabled=!value.enabled;
      input.addEventListener('change',function(){target=value.id;var previous=find(data.scenes,scene);if(!previous||!previous.targets.includes(target)){scene='';}format=target==='win7-x64'?'portable':'archive';renderChoices();renderPlan();});
      card.appendChild(input);card.appendChild(node('div','family',value.family));card.appendChild(node('span','platform-name',value.name));card.appendChild(node('span','platform-detail',value.detail));card.appendChild(node('span','platform-status',value.enabled?'已提供配方':'待添加配方'));card.title=value.note;targets.appendChild(card);
    });
    var scenes=el('scenes');scenes.textContent='';
    data.scenes.forEach(function(value){
      var enabled=value.targets.includes(target);var card=node('label','scene-card'+(value.id===scene?' selected':'')+(!enabled?' unavailable':''));
      var input=node('input');input.type='radio';input.name='scene';input.value=value.id;input.checked=value.id===scene;input.disabled=!enabled;
      input.addEventListener('change',function(){scene=value.id;renderChoices();renderPlan();});card.appendChild(input);
      var title=node('span','scene-title',value.name);if(value.recommended){title.appendChild(node('span','recommended','推荐'));}card.appendChild(title);
      card.appendChild(node('span','scene-description',enabled?value.description:'此平台尚未提供这份独立场景配方。'));
      var tags=node('div','format-tags');value.formats.forEach(function(f){tags.appendChild(node('span','format-tag',f));});card.appendChild(tags);scenes.appendChild(card);
    });
    var formats=el('format');formats.textContent='';var values=data.recipes.filter(function(r){return r.target===target&&r.scene===scene;}).map(function(r){return r.format;});
    values.forEach(function(value){var option=node('option','',data.formats[value]);option.value=value;formats.appendChild(option);});
    if(values.indexOf(format)<0){format=values[0]||'';}formats.value=format;formats.disabled=values.length===0;
    if(focusName==='target'||focusName==='scene'){var restored=document.querySelector('input[name="'+focusName+'"][value="'+focusValue+'"]');if(restored&&!restored.disabled){restored.focus();}}
  }
  function renderPlan(){
    var platform=find(data.targets,target),scenario=find(data.scenes,scene),chosen=recipe();
    el('plan-heading').textContent=platform.name;el('plan-subtitle').textContent=platform.detail;
    el('plan-scene').textContent=scenario?scenario.name:'请选择适用场景';el('plan-runtime').textContent=platform.runtime;
    el('plan-format').textContent=data.formats[format]||'—';el('format-note').textContent=target==='win7-x64'?'便携包完整解压后使用；安装包提供当前用户安装入口。':'此配方生成 Linux 离线归档，保留执行权限与依赖清单。';
    el('scene-limits').textContent=scenario?scenario.limits:'请先选择这个平台已有的场景配方。';el('qualification-note').textContent=platform.note;
    el('recipe-state').textContent=chosen?(chosen.ready?'素材已就绪':'缺少素材'):'未选择场景';el('recipe-state').className='badge'+(chosen&&chosen.ready?' ready':'');
    var deps=chosen?chosen.dependencies:[];el('dependency-count').textContent='场景依赖 · '+deps.length+' 项';el('dependency-summary').textContent='查看完整依赖版本（'+deps.length+'）';
    el('dependencies').textContent='';deps.forEach(function(value){var row=node('li');row.appendChild(node('span','',value.name));row.appendChild(node('code','',value.version));el('dependencies').appendChild(row);});
    el('input-note').textContent=chosen?(chosen.ready?chosen.validation:'缺少：'+chosen.missing.join('、')):'';
    el('materials-root').textContent=chosen?chosen.materialsRoot||'':'';
    el('build').disabled=!chosen||!chosen.ready||!!activeId||submitting;
    el('build').textContent=submitting?'正在创建构建…':activeId?'已有构建进行中…':'开始构建';
    el('exit').disabled=!!activeId||submitting||stopped;
  }
  function bytes(value){return value>=1048576?(value/1048576).toFixed(1)+' MiB':value>=1024?(value/1024).toFixed(1)+' KiB':value+' B';}
  function copy(value){
    if(navigator.clipboard){navigator.clipboard.writeText(value).then(function(){toast('SHA256 已复制');}).catch(function(){toast('无法复制，请手动选取校验值。');});}
    else{toast('请手动选取下方 SHA256。');}
  }
  function download(job,index,artifact,button){
    button.disabled=true;button.textContent='正在读取…';
    fetch('/api/jobs/'+job.id+'/artifacts/'+index,{headers:{'Authorization':'Bearer '+token}}).then(function(response){if(!response.ok){throw new Error('文件校验或下载失败，请刷新当前构建。');}return response.blob();}).then(function(blob){
      var url=URL.createObjectURL(blob),link=node('a');link.href=url;link.download=artifact.name;document.body.appendChild(link);link.click();link.remove();setTimeout(function(){URL.revokeObjectURL(url);},30000);toast('文件已交给浏览器下载');
    }).catch(function(problem){error(problem.message);}).finally(function(){button.disabled=false;button.textContent='下载';});
  }
  function renderJob(job){
    el('run-panel').hidden=false;el('run-id').textContent=job.id;el('run-title').textContent=job.phaseLabel;
    el('run-state').textContent=stateLabel(job.state);el('run-state').className='badge '+job.state;
    el('run-selection').textContent=job.targetName+' · '+job.sceneName+' · '+data.formats[job.format];
    var busy=job.state==='running'||job.state==='queued';el('run-progress').className='progress-note'+(busy?' busy':'');
    el('run-progress').textContent=busy?'正在使用本机素材构建。窗口可以保持打开，进度会自动更新。':job.state==='completed'?'文件与清单已校验。搬入内网后，请在目标电脑完成场景验收。':'本次未生成可下载产物。请检查素材后重新构建。';
    el('run-events').textContent='';job.events.forEach(function(event){el('run-events').appendChild(node('li','',event.label));});
    el('run-error').hidden=!job.error;el('run-error').textContent=job.error||'';el('artifacts').textContent='';
    job.artifacts.forEach(function(artifact,index){
      var row=node('div','artifact'),info=node('div','artifact-info');info.appendChild(node('div','artifact-name',artifact.name));var meta=node('div','artifact-meta');meta.appendChild(node('span','',bytes(artifact.bytes)));
      var copyButton=node('button','copy-hash','复制校验值');copyButton.type='button';copyButton.addEventListener('click',function(){copy(artifact.sha256);});meta.appendChild(copyButton);info.appendChild(meta);info.appendChild(node('div','artifact-sha','SHA256  '+artifact.sha256));row.appendChild(info);
      var button=node('button','button','下载');button.type='button';button.addEventListener('click',function(){download(job,index,artifact,button);});row.appendChild(button);el('artifacts').appendChild(row);
    });
  }
  function refreshCurrent(){
    return request('GET','/api/build/current').then(function(value){activeId=value.activeId;if(value.job){renderJob(value.job);}else{el('run-panel').hidden=true;}renderPlan();});
  }
  function refresh(){return request('GET','/api/catalog').then(function(value){data=value;renderChoices();renderPlan();return refreshCurrent();});}
  el('format').addEventListener('change',function(){format=this.value;renderPlan();});
  el('refresh').addEventListener('click',function(){error('');this.disabled=true;refresh().then(function(){toast('已刷新素材与当前构建');}).catch(function(problem){error(problem.message);}).finally(function(){el('refresh').disabled=false;});});
  el('exit').addEventListener('click',function(){
    if(this.disabled||!window.confirm('退出后不保留构建状态。已生成的软件包仍保留在输出目录。')){return;}
    this.disabled=true;request('POST','/api/shutdown',{}).then(function(){stopped=true;el('build').disabled=true;el('refresh').disabled=true;el('exit').textContent='已退出';toast('构建台已退出，可关闭此页面。');}).catch(function(problem){error(problem.message);el('exit').disabled=false;});
  });
  el('build').addEventListener('click',function(){
    if(this.disabled){return;}submitting=true;renderPlan();error('');
    request('POST','/api/build',{target:target,scene:scene,format:format}).then(function(job){activeId=job.id;renderJob(job);el('run-panel').scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',block:'start'});return refreshCurrent();}).catch(function(problem){error(problem.message);}).finally(function(){submitting=false;renderPlan();});
  });
  try{var fragment=new URLSearchParams(location.hash.slice(1));token=fragment.get('token')||sessionStorage.getItem('inner-build-token')||'';if(token){sessionStorage.setItem('inner-build-token',token);}history.replaceState(null,'',location.pathname);}catch(problem){error('浏览器未能保存本次构建会话。');}
  if(!token){el('auth-note').hidden=false;el('refresh').disabled=true;return;}
  refresh().catch(function(problem){error(problem.message);});
  setInterval(function(){if(stopped||!data||!el('auth-note').hidden){return;}refreshCurrent().catch(function(problem){if(!stopped){error(problem.message);}});},2000);
}());
