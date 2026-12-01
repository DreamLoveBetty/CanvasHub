const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { hasCacheKey } = require('./asset_keys.cjs');

const root = path.resolve(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');

function loadMioModule() {
  const window = {};
  const sandbox = {
    window,
    setTimeout,
    clearTimeout,
    AbortController,
    URL,
    URLSearchParams,
  };
  vm.runInNewContext(read('frontend/scripts/desktop-gallery-mio.js'), sandbox);
  return window.DesktopGalleryMio;
}

const SAMPLE_RAW_LIBRARY = {
  ok: true,
  synced: true,
  repo_url: 'https://github.com/DreamLoveBetty/mio-design-archive-sync',
  generated: '2026-11-25',
  synced_at: '2026-11-28T00:00:00Z',
  prefix: 'masterpiece, best quality, very aesthetic, absurdres',
  negative: 'lowres, worst quality, bad anatomy',
  counts: {
    volumes: 2,
    items: 2,
    images: 4,
    local_images: 4,
    missing_images: 0,
  },
  tagdict: {
    '1girl': '一个女孩',
    'sitting on block': '坐方块',
    'hand on cheek': '手托腮',
  },
  volumes: [
    {
      slug: 'pose-03',
      series: 'pose',
      vol: 3,
      date: '2026-10-24',
      url: 'https://x.com/Mio_2am/status/2113941230740787453',
      theme_zh: '坐姿 · 方凳与地面',
      theme_en: 'Seated studies',
      tags: ['坐姿', '方凳'],
      title: 'Mio’s Pose Designs Vol. 03',
      note: '九式静态坐姿',
      sheet: 'assets/sheets/pose-03.jpg',
      sheet_cached: true,
      sheet_url: '/source_image/mio_archive/assets/sheets/pose-03.jpg',
      sheet_thumb_url: '/thumb/%2Fsource_image%2Fmio_archive%2Fassets%2Fsheets%2Fpose-03.jpg.webp?w=420',
      count: 1,
      items: [
        {
          no: 1,
          id: 'P-03-01',
          name: '方块上托腮坐',
          tags: [],
          tile: 'assets/tiles/pose-03-01.jpg',
          tile_cached: true,
          tile_url: '/source_image/mio_archive/assets/tiles/pose-03-01.jpg',
          tile_thumb_url: '/thumb/%2Fsource_image%2Fmio_archive%2Fassets%2Ftiles%2Fpose-03-01.jpg.webp?w=420',
          zh: '坐在方块上托腮。',
          prompt: '1girl, sitting on block, hand on cheek',
          prompt_zh: '一个女孩，坐方块，手托腮',
        },
      ],
    },
    {
      slug: 'hair-01',
      series: 'hair',
      vol: 1,
      date: '2026-10-11',
      url: 'https://x.com/Mio_2am/status/2109109503312703511',
      theme_zh: '长发 · 刘海与层次',
      theme_en: 'Long hair',
      tags: ['长发'],
      title: 'Mio’s Hairstyle Designs Vol. 01',
      note: '长直发与层次',
      sheet: 'assets/sheets/hair-01.jpg',
      sheet_cached: true,
      sheet_url: '/source_image/mio_archive/assets/sheets/hair-01.jpg',
      sheet_thumb_url: '/thumb/%2Fsource_image%2Fmio_archive%2Fassets%2Fsheets%2Fhair-01.jpg.webp?w=420',
      count: 1,
      items: [
        {
          no: 1,
          id: 'H-01-01',
          name: 'Light Bangs Straight',
          tags: [],
          tile: 'assets/tiles/hair-01-01.jpg',
          tile_cached: true,
          tile_url: '/source_image/mio_archive/assets/tiles/hair-01-01.jpg',
          tile_thumb_url: '/thumb/%2Fsource_image%2Fmio_archive%2Fassets%2Ftiles%2Fhair-01-01.jpg.webp?w=420',
          zh: '深棕黑长直发及胸。',
          prompt: '1girl, long straight hair',
          prompt_zh: '',
        },
      ],
    },
  ],
};

test('desktop.html places Mio档案 tab immediately after Pinterest and loads assets with cache keys', () => {
  const html = read('frontend/desktop.html');
  assert.match(
    html,
    /data-gallery-view="pinterest">Pinterest<\/button>\s*<button type="button" id="deskGalleryTabMio" role="tab" aria-selected="false" aria-controls="deskGalleryGrid" tabindex="-1" data-gallery-view="mio">Mio档案<\/button>/
  );
  assert.ok(hasCacheKey(html, 'styles/desktop-gallery-mio.css'));
  assert.ok(hasCacheKey(html, 'scripts/desktop-gallery-mio.js'));
  assert.ok(hasCacheKey(html, 'scripts/desktop-api.js'));
  assert.ok(hasCacheKey(html, 'scripts/desktop-history.js'));

  const mioScriptIdx = html.indexOf('scripts/desktop-gallery-mio.js');
  const historyScriptIdx = html.indexOf('scripts/desktop-history.js');
  assert.ok(mioScriptIdx > 0 && historyScriptIdx > mioScriptIdx, 'mio script must load before desktop-history.js');
});

test('DesktopGalleryMio pure helpers normalize, sort, filter, and map tagdict tokens', () => {
  const Mio = loadMioModule();
  const lib = Mio.normalizeLibrary(SAMPLE_RAW_LIBRARY);
  assert.equal(lib.synced, true);
  assert.equal(lib.counts.volumes, 2);
  const plain = value => JSON.parse(JSON.stringify(value));
  assert.deepEqual(plain(lib.volumes.map(v => v.slug)), ['hair-01', 'pose-03'], 'volumes sort hair -> cloth -> pose');
  assert.equal(lib.volumes[1].items[0].tileUrl, '/source_image/mio_archive/assets/tiles/pose-03-01.jpg');

  const poseOnly = Mio.filterVolumes(lib.volumes, { series: 'pose', query: '' });
  assert.deepEqual(plain(poseOnly.map(v => v.slug)), ['pose-03']);

  const byId = Mio.filterVolumes(lib.volumes, { series: 'all', query: 'P-03-01' });
  assert.equal(byId.length, 1);
  assert.equal(byId[0].matchedItems.length, 1);
  assert.equal(byId[0].matchedItems[0].id, 'P-03-01');

  const tokens = Mio.buildPromptTokens('1girl, sitting on block, unknown tag', lib.tagdict);
  assert.deepEqual(plain(tokens), [
    { token: '1girl', zh: '一个女孩' },
    { token: 'sitting on block', zh: '坐方块' },
    { token: 'unknown tag', zh: '' },
  ]);

  assert.equal(Mio.resolvePromptZh(lib.volumes[1].items[0], lib.tagdict), '一个女孩，坐方块，手托腮');
  assert.equal(Mio.resolvePromptZh(lib.volumes[0].items[0], lib.tagdict), '一个女孩，long straight hair');
});

test('desktop-gallery-mio.css consumes CanvasHub theme tokens without hardcoded beige paper overrides and preserves [hidden]', () => {
  const css = read('frontend/styles/desktop-gallery-mio.css');
  assert.match(css, /\.desk-app \.desk-mio-theme\s*\{[\s\S]*--mio-modal-bg:\s*var\(--desk-color-popover-bg\);/);
  assert.match(css, /\.desk-app \.desk-mio-theme\s*\{[\s\S]*--mio-card-bg:\s*var\(--desk-gallery-card-surface-paint\);/);
  assert.match(css, /\.desk-app \.desk-mio-theme\s*\{[\s\S]*--mio-ink:\s*var\(--desk-gallery-ink\);/);
  assert.match(css, /\.desk-app \.desk-mio-theme\s*\{[\s\S]*--mio-btn-solid-bg:\s*var\(--desk-action-primary-gloss\);/);
  assert.match(css, /\.desk-app \.desk-mio-theme\s*\{[\s\S]*--mio-accent:\s*var\(--desk-color-save-ink\);/);
  assert.match(css, /\.desk-app \.desk-mio\s*\{[\s\S]*background:\s*transparent;/);
  for (const legacyHex of ['#f2eee4', '#e9e3d5', '#fbf9f3', '#1e1d1a', '#9a3b2c']) {
    assert.equal(css.includes(legacyHex), false, `unexpected hardcoded beige/paper color ${legacyHex}`);
  }
  assert.match(css, /\.desk-mio-vol-modal\[hidden\],\s*\n\.desk-app \.desk-mio-item-modal\[hidden\],\s*\n\.desk-app \.desk-mio-lightbox\[hidden\]\s*\{\s*\n\s*display:\s*none;\s*\n\}/);
});

test('Asset Library workbench typography consumes shared serif token and refined sans micro-typography', () => {
  const tokensCss = read('frontend/styles/desktop-tokens.css');
  const mioCss = read('frontend/styles/desktop-gallery-mio.css');
  const liquidCss = read('frontend/styles/desktop-liquid.css');
  const galleryCss = read('frontend/styles/desktop-gallery.css');
  const audioCss = read('frontend/styles/desktop-gallery-audio.css');
  const geomCss = read('frontend/styles/desktop-gallery-geometry.css');
  const loraCss = read('frontend/styles/desktop-lora.css');
  const historyJs = read('frontend/scripts/desktop-history.js');

  assert.match(tokensCss, /--desk-font-family-serif:\s*Georgia,\s*"Songti SC"/);
  assert.match(mioCss, /--mio-serif:\s*var\(--desk-font-family-serif\);/);
  assert.match(galleryCss, /body\.desk-app\[data-theme\] \.desk-gallery\s*\{[\s\S]*-webkit-font-smoothing:\s*antialiased;/);
  assert.match(liquidCss, /\.desk-gallery__header h2\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);[\s\S]*font-weight:\s*var\(--desk-font-weight-medium\);/);
  assert.match(liquidCss, /\.desk-gallery-tabs button\s*\{[\s\S]*font-weight:\s*var\(--desk-font-weight-medium\);[\s\S]*letter-spacing:\s*0\.05em;/);
  assert.match(liquidCss, /\.desk-gallery-stats :is\(span, button\)\s*\{[\s\S]*font-weight:\s*var\(--desk-font-weight-regular\);[\s\S]*font-variant-numeric:\s*tabular-nums;/);
  assert.match(liquidCss, /\.desk-gallery-card__lineage em\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);/);
  assert.match(liquidCss, /\.desk-gallery-card__meta strong\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);/);
  assert.match(liquidCss, /\.desk-gallery-card__meta-copy span,\s*\n\.desk-gallery-card__meta-copy em\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);[\s\S]*font-style:\s*italic;/);
  assert.match(liquidCss, /\.desk-gallery-video__body span,\s*\n\.desk-gallery-video__body em\s*\{[\s\S]*font-style:\s*italic;/);
  assert.match(liquidCss, /\.desk-gallery-file__body span,\s*\n\.desk-gallery-file__body em\s*\{[\s\S]*font-style:\s*italic;/);
  assert.match(liquidCss, /\.desk-gallery-set em\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);[\s\S]*font-style:\s*italic;/);
  assert.match(liquidCss, /\.desk-gallery-set__meta span\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);[\s\S]*font-style:\s*italic;/);
  assert.match(geomCss, /\.desk-gallery-grid\s*\{[\s\S]*--desk-gallery-card-size:\s*162px;[\s\S]*--desk-gallery-max-columns:\s*9;/);
  assert.match(geomCss, /\.desk-gallery-grid\.is-prompt-sources\s*\{[\s\S]*--desk-gallery-max-columns:\s*0;/);
  assert.match(geomCss, /\.desk-gallery-card__description\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);[\s\S]*font-style:\s*italic;/);
  assert.match(historyJs, /readPx\('--desk-gallery-max-columns', 0\)/);
  assert.match(historyJs, /columns = Math\.min\(columns, maxColumns\)/);
  assert.match(audioCss, /\.desk-gallery-audio__subtitle\s*\{[\s\S]*font-family:\s*var\(--desk-font-family-serif\);[\s\S]*font-style:\s*italic;/);
  assert.match(loraCss, /\.desk-lora-card__text small\s*\{[^}]*font-style:\s*italic;/);
  assert.match(mioCss, /\.desk-app \.desk-mio-vol-card__foot\s*\{[\s\S]*font-family:\s*var\(--mio-serif\);/);
  assert.match(mioCss, /\.desk-app \.desk-mio__volumes\s*\{[\s\S]*grid-template-columns:\s*repeat\(5,\s*minmax\(0,\s*1fr\)\);/);
});
