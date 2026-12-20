(() => {
  const scenario = new URLSearchParams(location.search).get('case');
  let downloads = [
  ['2026-12 订单核对表（最终确认版）.xlsx','法国站 · 订单核对','completed',true,231443],
  ['product-catalog-final-2026-12-19-export-'+ 'no-spaces-very-long-file-name-'.repeat(5) +'.zip','产品测试环境 · 北美站点 / 超长名称测试'.repeat(8),'completed',true,3198841234],
  ['活动首图.png','设计评审','failed',false,0],
  ['日本市场月度报告.pdf','日本站 · 支付测试','completed',false,500321],
  ['notes.txt','移动端文档','completed',true,0]
].map(([filename,identity_name,status,exists,size],i)=>{
  const directory = i===1 ? 'D:\\'+'Shared projects 2026\\'.repeat(12)+'海外站点' : 'D:\\Downloads\\'+['订单与结算','商品资料','图片','调研报告','临时'][i];
  return {id:'dl'+i, filename, directory, path:directory+'\\'+filename, size, identity_id:'demo'+i, identity_name, status, exists, at:'2026-12-'+(19-i)+' 1'+(5-i)+':24:32'};
});
const names = ['法国站 · 目录检查','日语版 · 支付测试','英国站 · 帮助中心','无障碍回归','设计评审 / 德语版','新加坡 · 预发布','北美演示环境','排版检查','日本本地化','团队文档','登录页 · 法语版','订单确认'];
  const countries = ['FR','JP','GB','US','DE','SG','CA','US','JP','FR','FR','GB'];
  const langs = ['fr-FR','ja-JP','en-GB','en-US','de-DE','en-SG','en-CA','en-US','ja-JP','fr-FR','fr-FR','en-GB'];
  const rows=names.map((name,i)=>({
    id:'testenv'+i,name,note:i===1?'仅用于测试支付页面与订单确认页':i===3?'测试数据 · 键盘操作':i===5?'今日回归':'',
    os:['windows','macos','linux'][i%3],country:countries[i],locale:langs[i],languages:[langs[i]],timezone:'UTC',
    created_at:'2026-12-18T03:00:00+0800',network_mode:i%2?'proxy':'direct', proxy_server:null, proxy_source:i%2?'demo':null,
    proxy_node:i%2?'测试网络 · '+countries[i]+' 0'+i:null, ui_locale:'zh-CN',memory_cache:true,disabled_extensions:[],
    running:i===0||i===1,status:i===0?'running':i===1?'starting':'stopped',pid:i<=1?300+i:null
  }));
  if (scenario === 'single') rows.splice(1);
  if (scenario === 'history') rows[2].last_failure = 'extension_failed';
  if (scenario === 'empty') rows.splice(0);
  if (scenario === 'duplicate') rows[2].name = rows[0].name;
  if (scenario === 'manual') Object.assign(rows[0], {
    network_mode:'proxy', proxy_server:'http://demo:SECRET_MARKER@localhost:10001'
  });
  if(scenario==='damaged') Object.assign(rows[2], {
    damaged:true, name:'配置异常',note:'identity.json 无法读取或与目录不符，请检查原文件或从备份恢复',
    os:'',country:'',locale:'',languages:[],network_mode:''
  });
  if(scenario==='many' || scenario==='fifty'){
    const count = scenario === 'many' ? 1000 : 50;
    for(let i=rows.length;i<count;i++)rows.push({...rows[2],name:'排版测试环境 '+i,id:'testenv'+i});
  }
  const small=[{name:'巴黎-小组',type:'test'}], old=Array.from({length:12},(_,i)=>({name:'东京-旧'+i,type:'test'})),fresh=[{name:'更新后-甲',type:'test'},{name:'更新后-乙',type:'test'}];
  const source=(name,label,ns)=>({name,label,nodes:ns.length,path:'demo',url:'https://example.invalid',updated_at:'2026-12-19'});
  const env={ready:true,python_detected:true,dependencies_ready:true,fonts_ready:true,checks:[
    {key:'python',label:'Python 解释器',ok:true,detail:'3.14'},
    {key:'dependencies',label:'依赖包',ok:true,detail:'已就绪'},
    {key:'engine',label:'浏览器引擎',ok:true,detail:'已就绪'}],manual_commands:'demo',root:'demo'};
  if (scenario === "setup") env.ready = false;
  const trash = [];
  let updated = false;
  window.unhandled = [];
  window.disabled = [];
  window.entries = rows;
  window.downloadRows = downloads;
  window.calls=[];
  Object.defineProperty(navigator, "clipboard", {
    value: {writeText: async value => {
      if (window.copyDenied) throw Error('denied');
      window.copiedText = value;
    }}
  });
  document.execCommand = () => false;
  window.isTauri = true;
  const callbacks = new Map();
  let listener = 0;
  window.__TAURI_EVENT_PLUGIN_INTERNALS__ = {unregisterListener:(_event,id)=>callbacks.delete(id)};
  window.requestWindowClose = () => { for(const fn of callbacks.values()) void fn({payload:null}); };
  window.__TAURI_INTERNALS__={
    metadata:{currentWindow:{label:'main'}},
    transformCallback:cb=>{ callbacks.set(++listener,cb); return listener; },
    invoke:async (cmd,a={})=>{
    window.calls.push({cmd,a:structuredClone(a)});
    switch(cmd){
      case 'plugin:event|listen':return a.handler;
      case 'plugin:event|unlisten':case 'plugin:window|destroy':return null;
      case 'plugin:app|version':return '0.1.24';
      case 'update_startup':return scenario === 'interrupted' ? {message:'模拟更新未完成，已保留旧文件',path:'mock-backup'} : null;
      case 'list_identities_cached':
        if(scenario==='late-cache')await new Promise(r=>window.deliverCache=r);
        return rows.map(it=>({...it,running:false,status:'stopped',pid:null}));
      case 'list_identities':
        if (window.failList || scenario === 'list-error' && !window.recovered) throw Error('列表读取失败');
        return scenario==='late-cache' ? [] : structuredClone(rows);
      case 'environment_check':
        if(scenario==='cold')await new Promise(r=>window.deliverEnv=r);
        return env;
      case 'check_update':return {current:'0.1.24',latest:'0.1.25',kind:'patch',size:6400000,available:true,notes:'演示更新',sha256:'abc'};
      case 'inactive_caches':return [{name:'engine-previous',path:'mock',size:20480}];
      case 'ext_list':return {extensions:[{slug:'sample',name:'示例扩展',version:'1.0',engine:false,source:'local',removable:true}]};
      case 'download_settings':
        if (scenario === 'late-settings') await new Promise(r => window.finishSettings = r);
        return {proxy:scenario === 'late-settings' ? 'http://127.0.0.1:9988' : '',mirror:''};
      case 'save_download_settings':
        if (window.refuseSave) throw Error('暂时无法写入');
        return null;
      case 'list_downloads': {
        if (window.failDownloads) throw Error('读取失败');
        const snapshot = structuredClone(downloads);
        if (window.delayDownloads) {
          window.delayDownloads = false;
          await new Promise(r => window.releaseDownloadRead = r);
        }
        return snapshot;
      }
      case 'open_path':case 'reveal_path':return null;
      case 'clear_downloads':
        if (window.delayClear) await new Promise(r => window.finishClear = r);
        downloads = downloads.filter(d => !a.ids.includes(d.id));
        return {ok:true,removed:a.ids.length};
      case 'data_overview':return {dir:'Demo',packs_dir:'Demo',packs:[]};
      case 'proxy_sources':return {sources:[source('demo','测试订阅',updated?fresh:old),source('small','小组订阅',small)],core:{found:false,path:null}};
      case 'proxy_nodes': {
        const result={nodes:a.source==='small'?small:updated?fresh:old,source:a.source};
        if (scenario === 'delayed-nodes' && !updated) await new Promise(r => window.deliverNodes=r);
        return result;
      }
      case 'proxy_refresh':updated=true;return {...source('demo','测试订阅',fresh),nodes:fresh,count:2};
      case 'system_proxy':return {enabled:false,server:''};
      case 'test_download_proxy':await new Promise(r=>window.deliverTest=r);return {ok:true,status:200,latency_ms:82};
      case 'download_update':return 'mock';
      case 'update_status':return {busy:true,message:'模拟下载',downloaded:100,total:400};
      case 'stop_identity':
        if (a.id === window.blocked) throw Error('模拟停止失败，进程仍在运行');
        Object.assign(rows.find(it=>it.id===a.id),{running:false,status:'stopped',pid:null});
        return {status:'stopped'};
      case 'delete_identity':
        trash.push(rows.splice(rows.findIndex(it=>it.id===a.id),1)[0]);
        return {deleted:a.id,purged:false,key:a.id};
      case 'recovery_list':return trash.map(row=>({id:row.id,key:row.id,kind:'trash',stamp:'20261219091400',
          name:row.name,path:'Demo',conflict:false,valid:true}));
      case 'recovery_restore': {
        const index=trash.findIndex(item=>item.id===a.key);
        if(index<0) throw Error('missing item');
        const [row]=trash.splice(index,1);rows.push(row);return row;
      }
      case 'recovery_purge':trash.pop();return {};
      case 'preview_pack':return {id:'testenv0',name:rows[0].name,files:3,required:2048,
          conflict:true,token:'demo-single'};
      case 'import_pack': {
        const imported={...rows[0],id:'imported01',running:false,status:'stopped',pid:null};
        rows.push(imported);return imported;
      }
      case 'preview_restore':
        if (window.delayPreview) await new Promise(r => window.finishPreview = r);
        return {add:43,replace:2,skipped:1,files:45,profiles:['testenv0','mock'],
          conflicts:['testenv0'],required:824695,token:'demo-preview'};
      case 'import_all_data':return {files:45,data:'Demo'};
      case 'export_all_data':return {files:18,profiles:rows.length,archive:'demo.zip'};
      case 'pick_dialog':return window.chosen || null;
      case 'edit_identity':case 'rebuild_identity': {
        const target=rows.find(it=>it.id===a.id);
        return Object.assign(target, a.req);
      }
      case 'install_update':return null;
      case 'font_overview':
        if (scenario === 'fonts' && !window.fontsReady) return {ready:false,missing_size:2**22,packs:[
          {id:'cached',name:'基础',size:1000,required:true,cached:true},
          {id:'needed',name:'缺少',size:2**22,required:true,cached:false},
          {id:'optional',name:'其他',size:2000,required:false,cached:false}]};
        return {ready:true,packs:[],missing_size:0};
      case 'install_runtime':window.fontsReady=!window.incomplete;return {path:'mock'};
      case 'runtime_status':return {busy:false};
      case 'launch_identity':return null;
      case 'hibernate_identity': {
        const target = rows.find(it => it.id === a.id);
        if (target) { target.running = false; target.status = 'stopped'; target.hibernated = true; target.hibernated_tabs = 2; }
        return { stopped: a.id, hibernated: true };
      }
      case 'hibernate_all_identities': {
        for (const it of rows) { if (it.running) { it.running = false; it.status = 'stopped'; it.hibernated = true; it.hibernated_tabs = 1; } }
        return { count: 1 };
      }
      case 'runtime_prefs': return { performance_mode: a.performanceMode || 'balanced' };
      case 'manager_prefs': return { close_to_tray: false };
      case 'save_manager_prefs': return { close_to_tray: !!a.closeToTray };
      case 'hide_to_tray': return null;
      case 'open_profile_dir':return null;
      case 'launch_history':
        if (window.failHistory) throw Error('读取失败 https://test:SECRET_MARKER@localhost/path?token=KEY_MARKER');
        return {items:['extension_failed','requested','ready','network_failed','closed'].map((event,i)=>({
          id: rows[2].id, event, name: i===3 ? 'LONG_ALIAS'.repeat(22) : rows[2].name,
          at: '2026-12-18 15:33:02', network: i ? '直连' : 'http://demo:SECRET_MARKER@localhost:10001'
        }))};
      case 'clash_configs':return {configs:[{name:'配置甲',file:'a',path:'mock-a',nodes:2,client:'Demo'},{name:'配置乙',file:'b',path:'mock-b',nodes:1,client:'Demo'}]};
      case 'proxy_import':
        if (scenario === 'conflict' && a.conflict === 'ask')
          return {conflict:true,label:'测试订阅',name:'demo',revision:'v1',count:1,remote:true};
        if(a.value==='mock-b' && !window.fixed)throw Error('第二项演示错误');
        return {name:'sample',label:'已导入',nodes:small,count:1};
      default: window.unhandled.push(cmd); throw Error('Unmocked command '+cmd);
    }
  }};
})();
