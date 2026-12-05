import { JupyterFrontEnd, JupyterFrontEndPlugin } from '@jupyterlab/application';
import { ICodeCellModel } from '@jupyterlab/cells';
import { PageConfig } from '@jupyterlab/coreutils';
import { IDocumentManager } from '@jupyterlab/docmanager';
import * as nbformat from '@jupyterlab/nbformat';
import { INotebookTracker, NotebookPanel } from '@jupyterlab/notebook';
import { Kernel, KernelMessage } from '@jupyterlab/services';

interface BridgeErrorResult {
  error: {
    ename: string;
    evalue: string;
    traceback?: string[];
  };
}

interface ExecutionErrorInfo {
  ename: string;
  evalue: string;
  traceback: string[];
}

function bridgeError(message: string): BridgeErrorResult {
  return {
    error: {
      ename: 'BridgeError',
      evalue: message
    }
  };
}

/**
 * オプトイン有効化フラグを判定する（決定 #10）。
 * URL クエリ ?jboxAgentBridge=1 または jupyter-config-data の jboxAgentBridge: true で有効。
 */
function isBridgeEnabled(): boolean {
  try {
    const params = new URLSearchParams(window.location.search);
    const queryVal = params.get('jboxAgentBridge');
    if (queryVal === '1' || queryVal === 'true') {
      return true;
    }
  } catch {
    // ignore URL parse errors
  }

  const configVal = PageConfig.getOption('jboxAgentBridge');
  return configVal === 'true' || configVal === '1';
}

/**
 * カーネルの requestExecute を実行し、iopub メッセージから nbformat 互換出力を収集する。
 */
async function executeOnKernel(
  kernel: Kernel.IKernelConnection,
  code: string,
  options: { storeHistory: boolean; stopOnError: boolean; silent?: boolean }
): Promise<{
  outputs: nbformat.IOutput[];
  executionCount: number | null;
  status: 'ok' | 'error';
  error?: ExecutionErrorInfo;
}> {
  const outputs: nbformat.IOutput[] = [];
  let executionCount: number | null = null;
  let errorInfo: ExecutionErrorInfo | undefined;

  const future = kernel.requestExecute({
    code,
    silent: options.silent ?? false,
    store_history: options.storeHistory,
    stop_on_error: options.stopOnError
  });

  future.onIOPub = (msg: KernelMessage.IIOPubMessage) => {
    const msgType = msg.header.msg_type;
    if (msgType === 'stream') {
      const content = msg.content as KernelMessage.IStreamMsg['content'];
      const last = outputs[outputs.length - 1];
      // 同一ストリーム名が連続する場合は追記マージする
      if (last && last.output_type === 'stream' && (last as nbformat.IStream).name === content.name) {
        const prevText = Array.isArray(last.text) ? last.text.join('') : String(last.text);
        (last as nbformat.IStream).text = prevText + content.text;
      } else {
        outputs.push({
          output_type: 'stream',
          name: content.name,
          text: content.text
        });
      }
    } else if (msgType === 'display_data') {
      const content = msg.content as KernelMessage.IDisplayDataMsg['content'];
      outputs.push({
        output_type: 'display_data',
        data: content.data as nbformat.IMimeBundle,
        metadata: (content.metadata || {}) as nbformat.OutputMetadata
      });
    } else if (msgType === 'execute_result') {
      const content = msg.content as KernelMessage.IExecuteResultMsg['content'];
      outputs.push({
        output_type: 'execute_result',
        execution_count: content.execution_count,
        data: content.data as nbformat.IMimeBundle,
        metadata: (content.metadata || {}) as nbformat.OutputMetadata
      });
    } else if (msgType === 'error') {
      const content = msg.content as KernelMessage.IErrorMsg['content'];
      errorInfo = {
        ename: content.ename,
        evalue: content.evalue,
        traceback: content.traceback
      };
      outputs.push({
        output_type: 'error',
        ename: content.ename,
        evalue: content.evalue,
        traceback: content.traceback
      });
    } else if (msgType === 'execute_input') {
      const content = msg.content as KernelMessage.IExecuteInputMsg['content'];
      executionCount = content.execution_count;
    }
  };

  const reply = await future.done;
  if (reply && reply.content.status === 'error' && !errorInfo) {
    const errContent = reply.content as {
      ename?: string;
      evalue?: string;
      traceback?: string[];
    };
    errorInfo = {
      ename: errContent.ename || 'Error',
      evalue: errContent.evalue || '',
      traceback: errContent.traceback || []
    };
  }
  if (executionCount === null && reply && 'execution_count' in reply.content) {
    executionCount = (reply.content as { execution_count?: number | null }).execution_count ?? null;
  }

  return {
    outputs,
    executionCount,
    status: errorInfo ? 'error' : 'ok',
    ...(errorInfo ? { error: errorInfo } : {})
  };
}

const agentBridgePlugin: JupyterFrontEndPlugin<void> = {
  id: 'electron-jupyter-sandbox:agent-bridge-extension',
  autoStart: true,
  requires: [IDocumentManager, INotebookTracker],
  activate: (
    _app: JupyterFrontEnd,
    docManager: IDocumentManager,
    tracker: INotebookTracker
  ) => {
    // 決定 #10: 有効化フラグが真でない限り即 return し、window 露出・イベント購読を一切行わない
    if (!isBridgeEnabled()) {
      return;
    }

    let activePanel: NotebookPanel | null = null;

    const getPanel = (): NotebookPanel | null => {
      if (activePanel && !activePanel.isDisposed) {
        return activePanel;
      }
      return tracker.currentWidget && !tracker.currentWidget.isDisposed
        ? tracker.currentWidget
        : null;
    };

    const requirePythonKernel = ():
      | { panel: NotebookPanel; kernel: Kernel.IKernelConnection }
      | BridgeErrorResult => {
      const panel = getPanel();
      if (!panel) {
        return bridgeError('No active notebook panel');
      }
      const session = panel.sessionContext.session;
      const kernel = session?.kernel;
      if (!session || !kernel) {
        return bridgeError('Kernel session is not established');
      }
      if (kernel.name !== 'python') {
        return bridgeError(`Unsupported kernel '${kernel.name}'; expected 'python'`);
      }
      return { panel, kernel };
    };

    const runSingleCell = async (
      panel: NotebookPanel,
      kernel: Kernel.IKernelConnection,
      index: number,
      stopOnError: boolean
    ) => {
      const model = panel.context.model;
      if (!model) {
        return bridgeError('Notebook model is not available');
      }
      if (!Number.isInteger(index) || index < 0 || index >= model.cells.length) {
        return bridgeError(`Cell index ${index} out of range (0..${model.cells.length - 1})`);
      }

      const cell = model.cells.get(index);
      if (cell.type !== 'code') {
        return {
          index,
          executionCount: null,
          outputs: [],
          status: 'ok' as const,
          skipped: true
        };
      }

      const codeCell = cell as ICodeCellModel;
      codeCell.outputs.clear();
      codeCell.executionCount = null;

      const source = codeCell.sharedModel.getSource();
      const result = await executeOnKernel(kernel, source, {
        storeHistory: true,
        stopOnError
      });

      for (const out of result.outputs) {
        codeCell.outputs.add(out);
      }
      codeCell.executionCount = result.executionCount;

      return {
        index,
        executionCount: result.executionCount,
        outputs: result.outputs,
        status: result.status,
        ...(result.error ? { error: result.error } : {})
      };
    };

    const bridge = {
      async openNotebook(path: string) {
        try {
          const widget = docManager.openOrReveal(path);
          if (!widget) {
            return bridgeError(`Failed to open notebook '${path}'`);
          }
          const panel = widget as NotebookPanel;
          await panel.context.ready;
          await panel.sessionContext.ready;

          const session = panel.sessionContext.session;
          const kernel = session?.kernel;
          if (!session || !kernel) {
            return bridgeError('Kernel session failed to start');
          }
          if (kernel.name !== 'python') {
            return bridgeError(`Unsupported kernel '${kernel.name}'; expected 'python'`);
          }

          const preload = (window as any).__JBOX_PRELOAD__;
          if (preload && typeof preload.waitForPreload === 'function') {
            await preload.waitForPreload(session.id);
          }

          activePanel = panel;
          return {
            sessionId: session.id,
            path: panel.context.path
          };
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async getCells() {
        try {
          const panel = getPanel();
          if (!panel || !panel.context.model) {
            return bridgeError('No active notebook');
          }
          const cells = panel.context.model.cells;
          const result: Array<{
            index: number;
            id: string;
            type: string;
            source: string;
          }> = [];
          for (let i = 0; i < cells.length; i++) {
            const cell = cells.get(i);
            result.push({
              index: i,
              id: cell.id,
              type: cell.type,
              source: cell.sharedModel.getSource()
            });
          }
          return result;
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async setCell(index: number, source: string) {
        try {
          const panel = getPanel();
          if (!panel || !panel.context.model) {
            return bridgeError('No active notebook');
          }
          const cells = panel.context.model.cells;
          if (!Number.isInteger(index) || index < 0 || index >= cells.length) {
            return bridgeError(`Cell index ${index} out of range (0..${cells.length - 1})`);
          }
          const cell = cells.get(index);
          cell.sharedModel.setSource(source);
          return {
            index,
            id: cell.id,
            type: cell.type,
            source: cell.sharedModel.getSource()
          };
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async runCell(index: number, options?: { stopOnError?: boolean }) {
        try {
          const ctx = requirePythonKernel();
          if ('error' in ctx) {
            return ctx;
          }
          return await runSingleCell(
            ctx.panel,
            ctx.kernel,
            index,
            options?.stopOnError ?? true
          );
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async exec(code: string) {
        try {
          const ctx = requirePythonKernel();
          if ('error' in ctx) {
            return ctx;
          }
          const result = await executeOnKernel(ctx.kernel, code, {
            storeHistory: false,
            stopOnError: true
          });
          return {
            outputs: result.outputs,
            status: result.status,
            ...(result.error ? { error: result.error } : {})
          };
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async runAll(options?: { stopOnError?: boolean }) {
        try {
          const ctx = requirePythonKernel();
          if ('error' in ctx) {
            return ctx;
          }
          const stopOnError = options?.stopOnError ?? true;
          const cells = ctx.panel.context.model?.cells;
          if (!cells) {
            return bridgeError('Notebook model is not available');
          }
          const summaries: Array<Record<string, unknown>> = [];
          for (let i = 0; i < cells.length; i++) {
            const cell = cells.get(i);
            if (cell.type !== 'code') {
              continue;
            }
            const res = await runSingleCell(ctx.panel, ctx.kernel, i, stopOnError);
            summaries.push(res as Record<string, unknown>);
            if ('status' in res && res.status === 'error' && stopOnError) {
              break;
            }
          }
          return summaries;
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async syncNow() {
        try {
          const ctx = requirePythonKernel();
          if ('error' in ctx) {
            return ctx;
          }
          const syncCode = `
import builtins
if hasattr(builtins, "_sandbox_push_memfs_files"):
    await builtins._sandbox_push_memfs_files()
`;
          const result = await executeOnKernel(ctx.kernel, syncCode, {
            storeHistory: false,
            stopOnError: true,
            silent: true
          });
          return {
            status: result.status,
            ...(result.error ? { error: result.error } : {})
          };
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async save() {
        try {
          const panel = getPanel();
          if (!panel) {
            return bridgeError('No active notebook');
          }
          await panel.context.save();
          return {
            path: panel.context.path,
            status: 'ok' as const
          };
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      },

      async closeNotebook() {
        try {
          const panel = getPanel();
          if (!panel) {
            return bridgeError('No active notebook');
          }
          // 保存確認ダイアログを抑止して保存せずに閉じる（保存は save() で明示する）
          if (panel.context.model) {
            panel.context.model.dirty = false;
          }
          panel.dispose();
          if (activePanel === panel) {
            activePanel = null;
          }
          return { status: 'ok' as const };
        } catch (err) {
          return bridgeError(err instanceof Error ? err.message : String(err));
        }
      }
    };

    (window as any).__JBOX_AGENT_BRIDGE__ = bridge;
  }
};

export default agentBridgePlugin;
