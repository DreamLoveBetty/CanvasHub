// Built-in extension adapter registering Ideogram 4.6 MLX BF16 into DesktopCanvas.
(function () {
  'use strict';

  const registry = window.DesktopLocalExtensions;
  const IdeogramModel = window.DesktopIdeogram46Model;
  const IdeogramAPI = window.DesktopIdeogram46API;
  const CanvasIdeogram = window.DesktopCanvasIdeogram46;
  const IdeogramTools = window.DesktopIdeogram46Tools;
  if (!registry || !IdeogramModel || !IdeogramAPI || !CanvasIdeogram) return;

  registry.register({
    id: 'ideogram46',
    menuItems: [
      { ...IdeogramModel.MENU_ITEM, paletteGroup: 'image' },
    ],
    notchedSelectors: ['.desk-node--ideogram46'],
    historyProviders: [
      {
        key: 'ideogram46',
        label: 'Ideogram 4.6',
        match: (type, provider, item) => (
          type === 'ideogram46'
          || type === 'ideogram46-image'
          || provider === 'ideogram46'
          || item?.provider === 'ideogram46'
        ),
      },
    ],
    resultLabels: {
      ideogram46: 'Ideogram 4.6 · MLX BF16',
      'ideogram46-image': 'Ideogram 4.6 · MLX BF16',
    },
    definitions: [
      {
        types: [IdeogramModel.TYPE],
        normalize: node => IdeogramModel.normalize(node),
      },
    ],
    createModelTools(host) {
      if (!IdeogramTools) return [];
      const tool = IdeogramTools.create({
        api: IdeogramAPI,
        escapeHtml: host.escapeHtml,
        rerender: host.rerender,
        notify: host.notify,
      });
      return [{ ...tool, tab: 'common', label: 'Ideogram 4.6 · MLX BF16' }];
    },
    createCanvasDomain(host) {
      const controller = CanvasIdeogram.create({
        model: IdeogramModel,
        api: IdeogramAPI,
        getCanvas: host.getCanvas,
        getNodeState: host.getNodeState,
        getNodeElement: host.getNodeElement,
        getImageReferences: host.getConnectedImageReferences,
        getTextNodes: host.getConnectedTextNodes,
        getPrompt: host.getVisibleInputPrompt,
        materializeText: host.materializeTextNode,
        addNode: host.addNode,
        connectNodes: host.connectNodes,
        setImageFromResult: host.setImageNodeFromResult || host.setImageFromResult,
        applyNodeLayout: host.applyNodeLayout,
        updateLinkPath: host.updateLinkPath,
        saveState: host.saveState || host.save,
        reportStatus: feedback => host.taskRegistry?.report?.('ideogram46', feedback),
        progressView: host.canvasProgress,
        openModelTools: () => window.DesktopSettings?.openTab?.('model-tools', 'common'),
      });

      host.taskRegistry?.register?.('ideogram46', {
        client: () => IdeogramAPI.tasks,
        listCancelable: controller.getCancelableTasks,
        showStatus: controller.showStatus,
      });

      return {
        id: 'ideogram46',
        types: [IdeogramModel.TYPE],
        connections: [controller.connections],
        nodeHtml(node) {
          if (node.type === IdeogramModel.TYPE) return controller.nodeHtml(node);
          return '';
        },
        reconcile() {
          controller.reconcile();
        },
        dispose(nodeId) {
          controller.dispose(nodeId);
        },
        disposeAll() {
          controller.disposeAll();
        },
        graphChanged() {
          controller.graphChanged();
        },
        refreshTaskNode(nodeId) {
          controller.paint(nodeId);
        },
      };
    },
  });
})();
