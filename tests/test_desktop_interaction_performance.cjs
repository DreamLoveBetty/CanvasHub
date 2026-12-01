const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');

const root = path.resolve(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');

function classListStub(initial = []) {
  const set = new Set(initial);
  return {
    add: (...names) => names.forEach(n => set.add(n)),
    remove: (...names) => names.forEach(n => set.delete(n)),
    toggle: (name, force) => {
      if (force === undefined) {
        if (set.has(name)) { set.delete(name); return false; }
        set.add(name); return true;
      }
      if (force) set.add(name); else set.delete(name);
      return Boolean(force);
    },
    contains: name => set.has(name),
  };
}

test('incremental connection refresh updates only affected paths without rebuilding svg innerHTML', () => {
  const nodes = {
    n1: { id: 'n1', type: 'input', x: 0, y: 0, width: 200, height: 100 },
    n2: { id: 'n2', type: 'image', x: 300, y: 0, width: 200, height: 100 },
    n3: { id: 'n3', type: 'input', x: 0, y: 300, width: 200, height: 100 },
    n4: { id: 'n4', type: 'image', x: 300, y: 300, width: 200, height: 100 },
  };
  const edges = [
    { id: 'e1', from: 'n1', to: 'n2' },
    { id: 'e2', from: 'n3', to: 'n4' },
  ];
  let pathElements = [];
  let innerHtmlWrites = 0;
  let innerHtml = '';
  const svg = {
    attributes: {},
    setAttribute(name, value) { this.attributes[name] = value; },
    get innerHTML() { return innerHtml; },
    set innerHTML(markup) {
      innerHtmlWrites += 1;
      innerHtml = markup;
      pathElements = [];
      const regex = /<path class="([^"]+)" data-edge-id="([^"]+)"[^>]* d="([^"]*)"/g;
      let match;
      while ((match = regex.exec(markup)) !== null) {
        const attrs = { d: match[3] };
        pathElements.push({
          isConnected: true,
          classList: classListStub(match[1].split(/\s+/)),
          dataset: { edgeId: match[2] },
          getAttribute: key => attrs[key],
          setAttribute: (key, val) => { attrs[key] = val; },
        });
      }
    },
    querySelectorAll: selector => (selector === '[data-edge-id]' ? pathElements : []),
  };
  const nodeEls = Object.fromEntries(Object.entries(nodes).map(([id, n]) => [id, {
    dataset: { nodeId: id },
    offsetWidth: n.width,
    offsetHeight: n.height,
    classList: classListStub(),
    querySelector: () => null,
    style: { setProperty() {} },
  }]));
  const context = vm.createContext({
    window: { matchMedia: () => ({ matches: false }) },
    document: {
      body: { dataset: {} },
      querySelector: selector => (selector === '.desk-link-layer' ? svg : null),
      querySelectorAll: () => [],
    },
    DesktopState: { state: { canvas: { nodes, edges, selectedNodeId: '' } } },
    performance: { now: () => 0 },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
  });
  vm.runInNewContext(read('frontend/scripts/desktop-canvas-connections.js'), context);
  const api = context.window.DesktopCanvasConnections.create({
    IMAGE_GROUP_LIQUID_VISIBLE_OUTSET_PX: 2,
    LINK_VIEWBOX: '-3000 -3000 8000 8000',
    NODE_MENU_ITEMS: [],
    ORDINARY_MENU_CLOSE_FALLBACK_MS: 180,
    activeInteractionRef: { current: null },
    clamp: (v, lo, hi) => Math.max(lo, Math.min(hi, v)),
    clearFloatingConnectionPort() {},
    clearConnectionProximity() {},
    contextMenuConnectionSourceAnchorRef: { current: null },
    contextMenuConnectionSourceIdRef: { current: '' },
    contextMenuConnectionSourceSideRef: { current: 'right' },
    contextMenuElRef: { current: null },
    dominantPortSide: () => 'right',
    edgeMenuElRef: { current: null },
    els: {},
    escapeHtml: s => String(s),
    getConnectionPortAnchor: (id) => ({ x: nodes[id].x + nodes[id].width, y: nodes[id].y + nodes[id].height / 2 }),
    getNodeElement: id => nodeEls[id],
    getNodeState: id => nodes[id],
    getNodeVisualOffset: () => ({ x: 0, y: 0 }),
    hoveredEdgeIdRef: { current: '' },
    makeClassicCurvePath: (a, b) => `M${a.x},${a.y} L${b.x},${b.y}`,
    makeSmoothStepPath: (a, b) => `M${a.x},${a.y} L${b.x},${b.y}`,
    normalizePortSide: s => s || 'right',
    oppositePortSide: () => 'left',
    pendingConnectionDropPointRef: { current: null },
    renderMiniMap() {},
    screenToWorld: (x, y) => ({ x, y }),
    selectedEdgeIdRef: { current: '' },
    syncNodeEdgeStroke() {},
  });

  api.updateLinkPath();
  assert.equal(innerHtmlWrites, 1);
  assert.equal(api.hasIndexedEdgeVisuals(), true);
  const e1Before = pathElements.find(el => el.dataset.edgeId === 'e1').getAttribute('d');
  const e2Before = pathElements.find(el => el.dataset.edgeId === 'e2').getAttribute('d');

  nodes.n1.x = 60;
  assert.equal(api.refreshNodesConnectionGeometry(['n1']), true);
  assert.equal(innerHtmlWrites, 1, 'incremental geometry update avoids rewriting svg.innerHTML');
  assert.notEqual(pathElements.find(el => el.dataset.edgeId === 'e1').getAttribute('d'), e1Before);
  assert.equal(pathElements.find(el => el.dataset.edgeId === 'e2').getAttribute('d'), e2Before);
});

test('selection toolbar positionOnly fast path and snap cache skip layout reads', () => {
  const nodes = {
    a: { id: 'a', type: 'text', x: 0, y: 0, width: 100, height: 80 },
    b: { id: 'b', type: 'text', x: 200, y: 0, width: 100, height: 80 },
    c: { id: 'c', type: 'text', x: 400, y: 0, width: 100, height: 80 },
  };
  let offsetReads = 0;
  let alignQueries = 0;
  let getElementCalls = 0;
  const makeNodeEl = node => ({
    get offsetWidth() { offsetReads += 1; return node.width; },
    get offsetHeight() { offsetReads += 1; return node.height; },
  });
  const nodeEls = Object.fromEntries(Object.entries(nodes).map(([k, v]) => [k, makeNodeEl(v)]));
  const countParent = { style: { setProperty() {} } };
  const toolbar = {
    style: {},
    classList: classListStub(),
    querySelector: () => ({ hidden: false }),
    querySelectorAll: selector => {
      if (selector === '[data-align]') alignQueries += 1;
      return [{ dataset: { align: 'left' }, disabled: false }];
    },
  };
  const boundsEl = { style: {}, classList: classListStub() };
  const els = {
    deskSelectionToolbar: toolbar,
    deskSelectionBounds: boundsEl,
    deskSelectionCount: { textContent: '', parentElement: countParent },
    deskSelectionGroupBtn: { textContent: '', dataset: {}, setAttribute() {}, title: '' },
  };
  const canvas = { x: 0, y: 0, scale: 1, selectedNodeIds: ['a', 'b'], selectedNodeId: 'a', nodes };
  const context = vm.createContext({ window: {} });
  vm.runInNewContext(read('frontend/scripts/desktop-canvas-selection.js'), context);
  const api = context.window.DesktopCanvasSelection.create({
    getCanvas: () => canvas,
    els,
    getNodeElement: id => { getElementCalls += 1; return nodeEls[id]; },
    getBoundsFromRects: rects => {
      if (!rects.length) return null;
      const x = Math.min(...rects.map(r => r.x));
      const y = Math.min(...rects.map(r => r.y));
      const right = Math.max(...rects.map(r => r.x + r.width));
      const bottom = Math.max(...rects.map(r => r.y + r.height));
      return { x, y, width: right - x, height: bottom - y, right, bottom, centerX: (x + right) / 2, centerY: (y + bottom) / 2 };
    },
    rectsIntersect: () => true,
    applyNodeLayout() {},
    setSelectedNodes() {},
    updateLinkPath() {},
    saveSettings() {},
    showTransientMessage() {},
    imageNodeSource: () => '',
    IS_MAC_PLATFORM: true,
    IMAGE_GROUP_MAX_ITEMS: 12,
    SNAP_THRESHOLD_PX: 9,
  });

  api.updateSelectionToolbar();
  assert.ok(offsetReads > 0);
  assert.equal(alignQueries, 1);
  assert.equal(boundsEl.style.left, '0px');

  offsetReads = 0;
  alignQueries = 0;
  nodes.a.x = 50;
  api.updateSelectionToolbar({ positionOnly: true });
  assert.equal(offsetReads, 0, 'positionOnly updates toolbar geometry with zero layout reads');
  assert.equal(alignQueries, 0, 'positionOnly skips scanning align buttons');
  assert.equal(boundsEl.style.left, '50px');

  getElementCalls = 0;
  const nodeSizes = new Map(Object.entries(nodes).map(([k, v]) => [k, { width: v.width, height: v.height }]));
  const staticBounds = new Map(Object.entries(nodes).map(([k, v]) => [k, { x: v.x, y: v.y, width: v.width, height: v.height }]));
  const snap = api.resolveSnap(['a'], { a: { x: 0, y: 0 } }, 398, 0, { nodeSizes, staticBounds });
  assert.equal(getElementCalls, 0, 'cached bounds avoid DOM reads during resolveSnap');
  assert.equal(snap.dx, 400);
});

test('hover edge handle detection coalesces via rAF and pre-filters distant nodes before getBoundingClientRect', () => {
  const frames = new Map();
  let nextId = 1;
  let nearRectReads = 0;
  let farRectReads = 0;
  const nodes = {
    near: { id: 'near', type: 'input', x: 100, y: 100, width: 200, height: 100 },
    far: { id: 'far', type: 'input', x: 2000, y: 2000, width: 200, height: 100 },
  };
  const floatingPortStub = () => ({ dataset: {}, classList: classListStub(), setAttribute() {}, style: { setProperty() {} } });
  const makeNodeEl = (id, onRead) => {
    const port = floatingPortStub();
    return {
      isConnected: true,
      dataset: { nodeId: id },
      classList: classListStub(),
      style: { setProperty() {} },
      firstChild: null,
      insertBefore() {},
      offsetWidth: 200,
      offsetHeight: 100,
      matches: () => false,
      querySelector: selector => (selector.includes('floating') ? port : null),
      getBoundingClientRect() {
        onRead();
        return { left: nodes[id].x, top: nodes[id].y, right: nodes[id].x + 200, bottom: nodes[id].y + 100, width: 200, height: 100 };
      },
    };
  };
  const nearEl = makeNodeEl('near', () => { nearRectReads += 1; });
  const farEl = makeNodeEl('far', () => { farRectReads += 1; });
  const context = vm.createContext({
    window: {},
    DesktopState: { state: { canvas: { scale: 1, nodes } } },
    document: {
      createElementNS: () => ({
        classList: classListStub(),
        setAttribute() {},
        dataset: {},
        style: { setProperty() {} },
        querySelector: () => ({ setAttribute() {}, style: { setProperty() {} } }),
      }),
      querySelectorAll: selector => (selector.includes('edge-handles') ? [nearEl, farEl] : []),
    },
    getComputedStyle: () => ({ borderTopLeftRadius: '8px', borderLeftWidth: '1px', borderTopWidth: '1px', boxSizing: 'border-box', width: '200px', height: '100px' }),
    requestAnimationFrame: cb => { const id = nextId++; frames.set(id, cb); return id; },
    cancelAnimationFrame: id => { frames.delete(id); },
  });
  vm.runInNewContext(read('frontend/scripts/desktop-canvas-port-interaction.js'), context);
  const api = context.window.DesktopCanvasPortInteraction.create({
    FLOATING_DROPLET_PEAK_PX: 10,
    FLOATING_PORT_TRACKING_MARGIN_PX: 36,
    FLOATING_SWELL_BORDER_PADDING_PX: 2,
    FLOATING_SWELL_EDGE_INSET_PX: 20,
    FLOATING_SWELL_EDGE_OUTSET_PX: 36,
    FLOATING_SWELL_LINK_OVERLAP_SCREEN_PX: 0,
    FLOATING_SWELL_MAX_FRAME_DELTA_SECONDS: 0.05,
    FLOATING_SWELL_PEAK_PX: 10,
    FLOATING_SWELL_VISIBLE_THRESHOLD_PX: 0.2,
    IMAGE_GROUP_LIQUID_VISIBLE_OUTSET_PX: 2,
    activeInteractionRef: { current: null },
    buildFloatingDropletPath: () => 'M0 0Z',
    buildFloatingSwellPath: () => 'M0 0Z',
    buildFloatingSwellPerimeter: () => ({ length: 100, samples: [{ x: 200, y: 150, nx: 1, ny: 0, s: 0 }] }),
    clamp: (v, lo, hi) => Math.max(lo, Math.min(hi, v)),
    closestFloatingSwellSample: (samples, x, y) => ({ sample: samples[0], distance: Math.hypot(x - samples[0].x, y - samples[0].y) }),
    contextMenuConnectionSourceAnchorRef: { current: null },
    contextMenuConnectionSourceIdRef: { current: '' },
    contextMenuConnectionSourceSideRef: { current: 'right' },
    contextMenuElRef: { current: null },
    els: {
      deskCanvasViewport: { getBoundingClientRect: () => ({ left: 0, top: 0, right: 1600, bottom: 1000 }) },
      deskCanvasWorld: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
    },
    floatingSwellModulo: v => v,
    floatingSwellPointAt: () => ({ point: { x: 200, y: 150, nx: 1, ny: 0 } }),
    floatingSwellShortestArcDelta: () => 0,
    floatingSwellSide: () => 'right',
    floatingSwellSpringAtRest: () => true,
    floatingSwellSpringStep: s => s,
    getAnchor: () => ({ x: 0, y: 0 }),
    getNodeState: id => nodes[id],
    imageGroupContentBounds: () => null,
    normalizePortSide: s => s,
    portOutwardVector: () => ({ x: 1, y: 0 }),
    prefersReducedMotion: () => true,
    refreshContextMenuConnectionPreview() {},
    renderConnectionPreview() {},
  });

  api.scheduleFloatingConnectionPort(150, 120);
  api.scheduleFloatingConnectionPort(298, 150);
  api.scheduleFloatingConnectionPort(302, 150);
  assert.equal(frames.size, 1, 'coalesces rapid pointer moves to one animation frame');
  const [cb] = [...frames.values()];
  frames.clear();
  cb();
  assert.equal(nearRectReads, 1);
  assert.equal(farRectReads, 0, 'distant node skips getBoundingClientRect via AABB pre-filter');
});

test('CSS and host canvas code uphold batch 1 and batch 2 interaction performance contracts', () => {
  const canvas = read('frontend/scripts/desktop-canvas.js');
  assert.match(canvas, /function schedulePendingInteractionMove/);
  assert.match(canvas, /function buildDragCache/);
  assert.match(canvas, /applyNodeLayout\(nodeId,\s*\{\s*deferGraph:\s*true,\s*positionOnly:\s*true\s*\}\)/);
  assert.match(canvas, /canvasConnections\.refreshNodesConnectionGeometry\(nodeIds\)/);
  assert.match(canvas, /els\.deskCanvasViewport\?\.classList\.add\('is-node-dragging'\)/);
  assert.match(canvas, /els\.deskCanvasViewport\?\.classList\.remove\('is-node-dragging'\)/);
  assert.match(canvas, /scheduleFloatingConnectionPort\(event\.clientX,\s*event\.clientY\)/);

  const liquid = read('frontend/styles/desktop-liquid.css');
  const transitionRule = liquid.match(/body\.desk-app\.theme-is-transitioning[\s\S]*?\n\}/)[0];
  assert.doesNotMatch(transitionRule, /backdrop-filter|box-shadow|\bfilter:/);

  const perf = read('frontend/styles/desktop-performance.css');
  assert.match(perf, /:not\(\.is-open\)\s*\{[^}]*content-visibility:\s*hidden;[^}]*backdrop-filter:\s*none;/s);
  assert.match(perf, /:has\(\.desk-canvas:is\(\.is-pan-dragging,\s*\.is-wheel-transforming,\s*\.is-node-dragging\)\)[\s\S]*backdrop-filter:\s*none\s*!important;/);
  assert.match(perf, /\.desk-canvas\.is-node-dragging \.desk-node\.is-dragging\s*\{[^}]*box-shadow:\s*none\s*!important;/);

  const motion = read('frontend/styles/desktop-motion.css');
  assert.match(motion, /transition-behavior:\s*allow-discrete;/);
  assert.match(motion, /content-visibility 0s linear var\(--desk-motion-duration-exit\)/);

  const html = read('frontend/desktop.html');
  for (const asset of [
    'styles/desktop-tokens.css',
    'styles/desktop-liquid.css',
    'styles/desktop-shell-geometry.css',
    'styles/desktop-geometry.css',
    'styles/desktop-motion.css',
    'styles/desktop-performance.css',
    'scripts/desktop-theme-ripple.js',
    'scripts/desktop-theme-ripple-snapshot.js',
    'scripts/desktop-canvas-selection.js',
    'scripts/desktop-canvas-viewport.js',
    'scripts/desktop-canvas-image-group-interaction.js',
    'scripts/desktop-canvas-nodes.js',
    'scripts/desktop-canvas-connections.js',
    'scripts/desktop-canvas-port-interaction.js',
    'scripts/desktop-canvas.js',
  ]) {
    assert.ok(hasCacheKey(html, asset), asset);
  }
});
