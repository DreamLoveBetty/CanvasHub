// Registers the built-in `colab_upscale` node extension with DesktopLocalExtensions.
(function () {
  'use strict';

  const M = window.DesktopColabUpscaleModel;
  const C = window.DesktopCanvasColabUpscale;
  const registry = window.DesktopLocalExtensions;
  if (!M || !C || !registry?.register) return;

  registry.register({
    id: M.TYPE,
    menuItems: [M.MENU_ITEM],
    nodeTypes: [M.TYPE],
    imageOutputSourceTypes: [M.TYPE],
    notchedSelectors: ['.desk-node--colab-upscale'],
    definitions: [
      {
        types: [M.TYPE],
        normalize: M.normalize,
      },
    ],
    createCanvasDomain(host) {
      const controller = C.create(host);
      host.taskRegistry?.register?.('colab_upscale', {
        client: () => window.DesktopEasyColabH3API?.tasks,
        listCancelable: controller.getCancelableTasks,
        showStatus: controller.showStatus,
      });
      return controller;
    },
  });
})();
