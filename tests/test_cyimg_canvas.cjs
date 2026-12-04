const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');
const scripts=path.join(__dirname,'../frontend/scripts');
const frontend=path.join(__dirname,'../frontend');
const read=name=>fs.readFileSync(path.join(scripts,name),'utf8');
const context={window:{}};
vm.runInNewContext(read('desktop-cyimg-model.js'),context);
const model=context.window.DesktopCyimgModel;

test('绘栾图像和视频是独立 typed Canvas 节点',()=>{
  assert.deepEqual(Array.from(model.TYPES),['cyimg_image','cyimg_video']);
  assert.equal(model.MENU_ITEMS.length,2);
  for(const type of model.TYPES){
    const node=model.normalize({id:'test',type,modelId:'',parameters:null});
    assert.ok(node.width>=600);assert.ok(node.height>=400);
    assert.deepEqual(Object.keys(node.parameters),[]);
  }
});
test('绘栾节点仅展示模型参数，提示词与素材只从画布连接读取',()=>{
  const sandbox={window:{addEventListener(){}}};
  vm.runInNewContext(read('desktop-canvas-cyimg.js'),sandbox);
  const controller=sandbox.window.DesktopCanvasCyimg.create({model});
  for(const type of model.TYPES){
    const html=controller.nodeHtml({id:'cyimg-test',type,parameters:{}});
    assert.doesNotMatch(html,/<textarea|type="file"|data-cyimg-prompt|data-cyimg-file/);
    assert.match(html,/data-cyimg-source-hint/);
    assert.match(html,/class="desk-generation-action desk-cyimg__run"/);
  }
  const source=read('desktop-canvas-cyimg.js');
  assert.match(source,/getTextNodes\(s\.id\)\.map\(node=>materializeText\(node\)\)/);
  assert.doesNotMatch(source,/s\.node\.prompt|s\.files|data-cyimg-file/);
});
test('连线只允许正确的素材和结果类型',()=>{
  for(const source of ['text','image','image_group'])for(const target of model.TYPES)
    assert.ok(model.policy({type:source},{type:target}));
  assert.ok(model.policy({type:'video'},{type:'cyimg_video'}));
  assert.ok(model.policy({type:'audio'},{type:'cyimg_video'}));
  assert.ok(model.policy({type:'cyimg_image'},{type:'image'}));
  assert.ok(model.policy({type:'cyimg_video'},{type:'video'}));
  for(const [source,target] of [['video','cyimg_image'],['cyimg_image','video'],['cyimg_video','image'],['upscale','cyimg_video']])
    assert.equal(model.policy({type:source},{type:target}),null);
});
test('认证 API 适配不携带 Key；桌面资源顺序和缓存版本已更新',async()=>{
  const calls=[];
  const api={json:async (url,options)=>{calls.push([url,options]);return{ok:true}},
    request:async()=>({ok:true,json:async()=>({upload_token:'tok'})}),blob:async()=>new Blob(['test'])};
  const sandbox={window:{location:{href:'http://localhost:18463/desktop.html',origin:'http://localhost:18463'},
    DesktopTasks:{createClient:()=>({submit(){},progress(){},cancel(){},result(){}})}},
    location:{href:'http://localhost:18463/desktop.html',origin:'http://localhost:18463'},
    DesktopApi:{getStatus:async()=>({}),importImageUrl:async()=>({blob:new Blob(['test'])})},
    DesktopTasks:{createClient:()=>({submit(){},progress(){},cancel(){},result(){}})},api,URL,Blob};
  vm.runInNewContext(read('desktop-cyimg-api.js'),sandbox);
  await sandbox.window.DesktopCyimgAPI.catalog();
  await sandbox.window.DesktopCyimgAPI.submit({kind:'image',model_id:'synthetic',prompt:'test'});
  assert.equal(calls[0][0],'/api/cyimg/catalog');
  assert.equal(calls[1][0],'/api/cyimg/submit');
  assert.doesNotMatch(JSON.stringify(calls),/api_key|X-API-Key|secret/i);
  const html=fs.readFileSync(path.join(frontend,'desktop.html'),'utf8');
  const order=['desktop-api.js','desktop-cyimg-model.js','desktop-cyimg-api.js','desktop-canvas-cyimg.js','desktop-canvas.js'];
  for(let i=1;i<order.length;i++)assert.ok(html.indexOf(order[i-1])<html.indexOf(order[i]));
  for(const name of ['styles/desktop-cyimg.css','scripts/desktop-cyimg-model.js','scripts/desktop-canvas-cyimg.js','scripts/desktop-cyimg-api.js','scripts/desktop-settings.js','styles/desktop-controls.css'])
    assert.ok(hasCacheKey(html,name),name);
  const cyimgCss=fs.readFileSync(path.join(frontend,'styles/desktop-cyimg.css'),'utf8');
  assert.match(cyimgCss,/desk-cyimg__fields\{[^}]*overflow:visible/);
  assert.match(cyimgCss,/desk-node--cyimg:has\(\.desk-select-shell\.is-open\)/);
  assert.match(read('desktop-settings.js'),/desktop:cyimg-settings-updated/);
  assert.match(read('desktop-canvas-cyimg.js'),/addEventListener\('desktop:cyimg-settings-updated'/);
});

test('同一绘栾节点重复提交会清理旧 jobId/s.job，showStatus 不回退旧结果，且晋升新 task_id', async () => {
  const flush = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };
  const makeDeferred = () => {
    let resolve;
    const promise = new Promise(r => { resolve = r; });
    return { promise, resolve };
  };
  const makeEl = () => ({
    textContent: '',
    innerHTML: '',
    value: '',
    hidden: false,
    disabled: false,
    checked: false,
    style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    setAttribute() {},
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
    addEventListener() {}
  });
  const elMap = new Map();
  const getEl = id => {
    if (!elMap.has(id)) {
      const map = {
        '[data-cyimg-model]': makeEl(),
        '[data-cyimg-fields]': makeEl(),
        '[data-cyimg-status]': makeEl(),
        '[data-cyimg-run]': makeEl(),
        '[data-cyimg-resend]': makeEl(),
        '[data-cyimg-source-hint]': makeEl(),
        '[data-cyimg-credit]': makeEl(),
        '[data-cyimg-progress]': makeEl(),
        '[data-cyimg-bar]': makeEl(),
        '[data-cyimg-stage]': makeEl(),
        '[data-cyimg-percent]': makeEl()
      };
      elMap.set(id, { ...makeEl(), querySelector: sel => map[sel] || makeEl() });
    }
    return elMap.get(id);
  };

  const T1 = 'cyimg_' + '1'.repeat(32);
  const T2 = 'cyimg_' + '2'.repeat(32);
  const nodes = {
    txt: { id: 'txt', type: 'text', content: 'neon cyberpunk cat' },
    cy: { id: 'cy', type: 'cyimg_image', modelId: 'synthetic', parameters: {}, status: 'idle' }
  };
  const edges = [{ id: 'e1', from: 'txt', to: 'cy' }];

  const sandbox = {
    AbortController: class AbortController {
      constructor() { this.signal = {}; }
      abort() {}
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    addEventListener() {},
    removeEventListener() {}
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read('desktop-tasks.js'), sandbox);
  vm.runInContext(read('desktop-task-status-store.js'), sandbox);
  vm.runInContext(read('desktop-cyimg-model.js'), sandbox);
  vm.runInContext(read('desktop-canvas-cyimg.js'), sandbox);

  const store = sandbox.window.DesktopTaskStatusStore.create({ maxHistory: 20 });
  const registry = sandbox.window.DesktopTasks.createRegistry({
    reportStatus: entry => store.upsert(entry.task, {
      message: entry.message,
      tone: entry.tone,
      explicitFocus: entry.explicitFocus
    })
  });

  const submitPlan = [];
  const jobPlan = {
    [T1]: { task_id: T1, status: 'succeeded', progress: 100, progress_text: '绘栾生成完成' },
    [T2]: { task_id: T2, status: 'processing', progress: 45, progress_text: '绘栾生成中' }
  };

  const ctrl = sandbox.window.DesktopCanvasCyimg.create({
    model: sandbox.window.DesktopCyimgModel,
    api: {
      catalog: async () => ({
        api_key_configured: true,
        models: { image: [{ id: 'synthetic', label: 'Synthetic', channel: 'c:1', fields: [], credit_estimate: 1 }], video: [] }
      }),
      submit: async () => {
        const next = submitPlan.shift();
        return typeof next === 'function' ? next() : next;
      },
      job: async id => jobPlan[id]
    },
    getCanvas: () => ({ nodes, edges }),
    getNodeState: id => nodes[id] || null,
    getNodeElement: id => (nodes[id] ? getEl(id) : null),
    getImageReferences: () => [],
    getTextNodes: id => edges.filter(e => e.to === id && nodes[e.from]?.type === 'text').map(e => nodes[e.from]),
    materializeText: node => node.content || '',
    audioAssets: { get: async () => null },
    addNode: () => '',
    connectNodes() {},
    setImageFromResult: async () => {},
    refreshVideoNode() {},
    saveState() {},
    reportStatus: feedback => registry.report('cyimg', feedback)
  });

  registry.register('cyimg', { client: () => ({}), showStatus: ctrl.showStatus });
  ctrl.reconcile();
  const keys = items => Array.from(items, e => e.key);

  submitPlan.push({ task_id: T1, status: 'queued' });
  await ctrl.run('cy');
  await flush();
  assert.deepEqual(keys(store.list('history')), [`task:${T1}`]);
  assert.deepEqual(keys(store.list('active')), []);

  const submit2 = makeDeferred();
  submitPlan.push(() => submit2.promise);
  const run2Promise = ctrl.run('cy');
  await flush();
  registry.showStatus('cy');
  assert.deepEqual(keys(store.list('history')), [`task:${T1}`]);
  assert.deepEqual(keys(store.list('active')), ['node:cyimg:cy']);
  assert.equal(store.list('active')[0].task.status, 'submitting');
  assert.match(store.list('active')[0].message, /上传素材并提交任务/);
  assert.doesNotMatch(store.list('active')[0].message, /绘栾生成完成/);

  submit2.resolve({ task_id: T2, status: 'queued' });
  await run2Promise;
  await flush();
  assert.deepEqual(keys(store.list('active')), [`task:${T2}`]);
  assert.equal(store.list('active')[0].task.status, 'processing');
  assert.deepEqual(keys(store.list('history')), [`task:${T1}`]);
});
