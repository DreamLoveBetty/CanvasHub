const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { hasCacheKey } = require('./asset_keys.cjs');

const root = path.resolve(__dirname, '..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');

test('Desktop shell applies unified sans token and antialiased font smoothing globally', () => {
  const liquidCss = read('frontend/styles/desktop-liquid.css');
  const shellCss = read('frontend/styles/desktop-shell.css');
  const galleryCss = read('frontend/styles/desktop-gallery.css');

  assert.match(
    liquidCss,
    /body\.desk-app\s*\{[\s\S]*?font-family:\s*var\(--desk-font-family-sans\);\s*-webkit-font-smoothing:\s*antialiased;\s*-moz-osx-font-smoothing:\s*grayscale;/
  );
  assert.match(
    shellCss,
    /body\.desk-app\[data-theme\]\s*\{[\s\S]*?font-family:\s*var\(--desk-font-family-sans\);\s*-webkit-font-smoothing:\s*antialiased;\s*-moz-osx-font-smoothing:\s*grayscale;/
  );
  assert.match(
    galleryCss,
    /body\.desk-app\[data-theme\] \.desk-gallery\s*\{[\s\S]*-webkit-font-smoothing:\s*antialiased;/
  );
});

test('Editorial headings and panel titles use serif display token while keeping controls sans/mono', () => {
  const liquidCss = read('frontend/styles/desktop-liquid.css');
  const geometryCss = read('frontend/styles/desktop-geometry.css');
  const promptCss = read('frontend/styles/desktop-prompt-library.css');
  const shellCss = read('frontend/styles/desktop-shell.css');
  const compareCss = read('frontend/styles/desktop-compare.css');

  // Settings title h2 + monospace version (cards/nav/inputs untouched)
  assert.match(
    liquidCss,
    /\.desk-settings__title h2\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*letter-spacing:\s*0\.04em;[^}]*line-height:\s*1\.15;/
  );
  assert.match(
    geometryCss,
    /body\.desk-app\[data-theme\] \.desk-settings__title h2\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-size:\s*var\(--desk-font-size-panel-title\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.04em;/
  );
  assert.match(
    geometryCss,
    /body\.desk-app\[data-theme\] \.desk-settings__version\s*\{[^}]*font-family:\s*var\(--desk-font-family-mono\);[^}]*font-variant-numeric:\s*tabular-nums;/
  );

  // Release notes modal
  assert.match(
    shellCss,
    /body\.desk-app\[data-theme\] \.desk-release__header span\s*\{[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.14em;/
  );
  assert.match(
    shellCss,
    /body\.desk-app\[data-theme\] \.desk-release__header h2\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.03em;/
  );
  assert.match(
    shellCss,
    /body\.desk-app\[data-theme\] \.desk-release__item h3\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    shellCss,
    /body\.desk-app\[data-theme\] \.desk-release__item li\s*\{[^}]*font-weight:\s*var\(--desk-font-weight-regular\);/
  );
  assert.match(
    liquidCss,
    /\.desk-release__meta time\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );

  // Prompt Library
  assert.match(
    promptCss,
    /\.desk-prompt-library__identity h2\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.04em;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library__tabs button\s*\{[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    geometryCss,
    /body\.desk-app\[data-theme\] \.desk-prompt-library__tabs button\s*\{\s*letter-spacing:\s*0\.04em;\s*\}/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library__list-head strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library__list-head span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library__empty\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library-row__title strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library-row__preview\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library-row__meta span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library-row__side\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-library-row__insert\s*\{[^}]*font-family:\s*var\(--desk-font-family-sans\);[^}]*font-style:\s*normal;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-editor-pane__head h3\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.02em;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-editor-pane__head p\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-section-title em\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-template__stats strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-template__stats span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-template__module-list span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-color__preview span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-color__preview small\s*\{[^}]*font-family:\s*var\(--desk-font-family-mono\);[^}]*font-weight:\s*var\(--desk-font-weight-regular\);/
  );
  assert.match(
    promptCss,
    /\.desk-prompt-color__scenes span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );

  // Pinterest analysis/split modals
  for (const kind of ['analysis', 'split']) {
    assert.match(
      liquidCss,
      new RegExp(`\\.desk-pinterest-${kind}-modal__identity h2\\s*\\{[^}]*font-family:\\s*var\\(--desk-font-family-serif\\);[^}]*font-weight:\\s*var\\(--desk-font-weight-medium\\);`)
    );
    assert.match(
      liquidCss,
      new RegExp(`\\.desk-pinterest-${kind}-modal__source strong\\s*\\{[^}]*font-family:\\s*var\\(--desk-font-family-serif\\);[^}]*font-weight:\\s*var\\(--desk-font-weight-medium\\);`)
    );
    assert.match(
      liquidCss,
      new RegExp(`\\.desk-pinterest-${kind}-modal__source span\\s*\\{[^}]*font-family:\\s*var\\(--desk-font-family-serif\\);[^}]*font-style:\\s*italic;`)
    );
  }

  // Compare modal
  assert.match(
    compareCss,
    /body\.desk-app\[data-theme\] \.desk-compare__label\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    compareCss,
    /body\.desk-app\[data-theme\] \.desk-compare__section p\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    compareCss,
    /body\.desk-app\[data-theme\] \.desk-compare__section pre\s*\{[^}]*font-family:\s*inherit;[^}]*font-weight:\s*var\(--desk-font-weight-regular\);/
  );
  assert.match(
    compareCss,
    /body\.desk-app\[data-theme\] \.desk-compare__diff-row span\s*\{[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    compareCss,
    /body\.desk-app\[data-theme\] \.desk-compare__diff-row strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );
  assert.match(
    compareCss,
    /body\.desk-app\[data-theme\] \.desk-compare__empty\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    compareCss,
    /body\.desk-app \.desk-compare__hint\s*\{[^}]*font-family:var\(--desk-font-family-serif\);[^}]*font-style:italic;/
  );
});

test('History sidebar and preview modals use editorial hierarchy while preserving regex contracts', () => {
  const liquidCss = read('frontend/styles/desktop-liquid.css');
  const galleryGeomCss = read('frontend/styles/desktop-gallery-geometry.css');

  assert.match(
    liquidCss,
    /\.desk-history__header strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.03em;/
  );
  assert.match(
    liquidCss,
    /\.desk-history-item strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-size:\s*var\(--desk-font-size-caption\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    galleryGeomCss,
    /:where\(body\.desk-app\[data-theme\]\) \.desk-history-empty\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    galleryGeomCss,
    /:where\(body\.desk-app\[data-theme\]\) \.desk-history-item__meta\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );

  // Gallery preview modal
  assert.match(
    liquidCss,
    /\.desk-gallery-preview__section h2\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-size:\s*var\(--desk-font-size-body\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    liquidCss,
    /\.desk-gallery-preview__meta-row strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );
  assert.match(
    liquidCss,
    /\.desk-gallery-lineage-group > strong,\s*\n\.desk-gallery-lineage-empty\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
  assert.match(
    liquidCss,
    /\.desk-gallery-lineage-chip em\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );

  // File preview modal
  assert.match(
    liquidCss,
    /\.desk-file-preview-modal__info h2\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);[^}]*letter-spacing:\s*0\.03em;/
  );
  assert.match(
    liquidCss,
    /\.desk-file-preview-modal__meta span\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;[^}]*font-variant-numeric:\s*tabular-nums;/
  );
  assert.match(
    liquidCss,
    /\.desk-file-preview-modal__meta b\s*\{[^}]*font-family:\s*var\(--desk-font-family-sans\);[^}]*font-style:\s*normal;[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    liquidCss,
    /\.desk-file-preview-modal__layer-copy strong\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-weight:\s*var\(--desk-font-weight-medium\);/
  );
  assert.match(
    liquidCss,
    /\.desk-file-preview-modal__layer-copy em\s*\{[^}]*font-family:\s*var\(--desk-font-family-serif\);[^}]*font-style:\s*italic;/
  );
});

test('Canvas nodes, settings controls, and prompt inputs remain free of serif font family overrides', () => {
  const canvasNodesGeom = read('frontend/styles/desktop-canvas-nodes-geometry.css');
  const settingsAuthGeom = read('frontend/styles/desktop-settings-auth-geometry.css');
  const promptCss = read('frontend/styles/desktop-prompt-library.css');
  const html = read('frontend/desktop.html');

  assert.equal(canvasNodesGeom.includes('--desk-font-family-serif'), false);
  assert.equal(settingsAuthGeom.includes('--desk-font-family-serif'), false);
  assert.match(
    promptCss,
    /\.desk-prompt-library button,\s*\n\.desk-prompt-library input,\s*\n\.desk-prompt-library select,\s*\n\.desk-prompt-library textarea\s*\{\s*font-family:\s*inherit;\s*\}/
  );

  for (const cssPath of [
    'styles/desktop-liquid.css',
    'styles/desktop-gallery-geometry.css',
    'styles/desktop-prompt-library.css',
    'styles/desktop-shell.css',
    'styles/desktop-geometry.css',
    'styles/desktop-compare.css',
  ]) {
    assert.ok(hasCacheKey(html, cssPath), `${cssPath} must carry a cache key`);
  }
});
