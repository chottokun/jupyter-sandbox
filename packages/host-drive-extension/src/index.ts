import { JupyterFrontEnd, JupyterFrontEndPlugin } from '@jupyterlab/application';
import { Contents, ServerConnection } from '@jupyterlab/services';
import { IDocumentManager } from '@jupyterlab/docmanager';
import { IFileBrowserFactory } from '@jupyterlab/filebrowser';
import { ISignal, Signal } from '@lumino/signaling';

export class HostDrive implements Contents.IDrive {
  private _fileChanged = new Signal<this, Contents.IChangedArgs>(this);
  private _isDisposed = false;
  private _serverSettings: ServerConnection.ISettings;

  constructor(name: string = '') {
    this.name = name;
    this._serverSettings = ServerConnection.makeSettings();
  }

  readonly name: string;

  get serverSettings(): ServerConnection.ISettings {
    return this._serverSettings;
  }

  get isDisposed(): boolean {
    return this._isDisposed;
  }

  get fileChanged(): ISignal<this, Contents.IChangedArgs> {
    return this._fileChanged;
  }

  dispose(): void {
    if (this._isDisposed) return;
    this._isDisposed = true;
    Signal.clearData(this);
  }

  private _apiUrl(path: string): string {
    const baseUrl = this._serverSettings.baseUrl;
    const cleanPath = path.replace(/^[/\\]+/, '');
    return `${baseUrl}api/contents/${encodeURIComponent(cleanPath).replace(/%2F/g, '/')}`;
  }

  async get(
    path: string,
    options?: Contents.IFetchOptions
  ): Promise<Contents.IModel> {
    const url = new URL(this._apiUrl(path));
    if (options) {
      if (options.content !== undefined) {
        url.searchParams.set('content', options.content ? '1' : '0');
      }
      if (options.type) {
        url.searchParams.set('type', options.type);
      }
      if (options.format) {
        url.searchParams.set('format', options.format);
      }
    }
    // When no explicit format is requested for a file read (e.g. Pyodide DriveFS.open),
    // request base64 so DriveFS does not cache format='text' for empty/UTF-8 files and
    // corrupt subsequent binary writes via TextDecoder('utf-8').
    if (
      !options?.format &&
      options?.content !== false &&
      options?.type !== 'notebook' &&
      options?.type !== 'directory'
    ) {
      url.searchParams.set('format', 'base64');
    }

    const res = await ServerConnection.makeRequest(url.toString(), {}, this._serverSettings);
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.message || `Failed to fetch contents: ${res.statusText}`);
    }
    return await res.json();
  }

  getDownloadUrl(path: string): Promise<string> {
    return Promise.resolve(this._apiUrl(path));
  }

  async newUntitled(options?: Contents.ICreateOptions): Promise<Contents.IModel> {
    const path = options?.path || '';
    const url = this._apiUrl(path);
    const init: RequestInit = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        type: options?.type || 'notebook',
        ext: options?.ext || ''
      })
    };

    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to create untitled: ${res.statusText}`);
    }
    const model = await res.json();
    this._fileChanged.emit({
      type: 'new',
      oldValue: null,
      newValue: model
    });
    return model;
  }

  async save(
    path: string,
    options: Partial<Contents.IModel> = {}
  ): Promise<Contents.IModel> {
    const url = this._apiUrl(path);
    const init: RequestInit = {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(options)
    };

    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to save content: ${res.statusText}`);
    }
    const model = await res.json();
    this._fileChanged.emit({
      type: 'save',
      oldValue: null,
      newValue: model
    });
    return model;
  }

  async delete(path: string): Promise<void> {
    const url = this._apiUrl(path);
    const init: RequestInit = { method: 'DELETE' };

    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to delete item: ${res.statusText}`);
    }
    this._fileChanged.emit({
      type: 'delete',
      oldValue: { path },
      newValue: null
    });
  }

  async rename(oldPath: string, newPath: string): Promise<Contents.IModel> {
    const url = this._apiUrl(oldPath);
    const init: RequestInit = {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: newPath })
    };

    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to rename item: ${res.statusText}`);
    }
    const model = await res.json();
    this._fileChanged.emit({
      type: 'rename',
      oldValue: { path: oldPath },
      newValue: model
    });
    return model;
  }

  async copy(fromPath: string, toDir: string): Promise<Contents.IModel> {
    const url = this._apiUrl(toDir);
    const init: RequestInit = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ copy_from: fromPath })
    };

    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to copy item: ${res.statusText}`);
    }
    const model = await res.json();
    this._fileChanged.emit({
      type: 'new',
      oldValue: null,
      newValue: model
    });
    return model;
  }

  async checkpointCollisions?(path: string): Promise<number> {
    return 0;
  }

  async listCheckpoints(path: string): Promise<Contents.ICheckpointModel[]> {
    const url = `${this._apiUrl(path)}/checkpoints`;
    const res = await ServerConnection.makeRequest(url, {}, this._serverSettings);
    if (!res.ok) {
      return [];
    }
    return await res.json();
  }

  async createCheckpoint(path: string): Promise<Contents.ICheckpointModel> {
    const url = `${this._apiUrl(path)}/checkpoints`;
    const init: RequestInit = { method: 'POST' };
    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to create checkpoint: ${res.statusText}`);
    }
    return await res.json();
  }

  async restoreCheckpoint(path: string, checkpointId: string): Promise<void> {
    const url = `${this._apiUrl(path)}/checkpoints/${checkpointId}`;
    const init: RequestInit = { method: 'POST' };
    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to restore checkpoint: ${res.statusText}`);
    }
  }

  async deleteCheckpoint(path: string, checkpointId: string): Promise<void> {
    const url = `${this._apiUrl(path)}/checkpoints/${checkpointId}`;
    const init: RequestInit = { method: 'DELETE' };
    const res = await ServerConnection.makeRequest(url, init, this._serverSettings);
    if (!res.ok) {
      throw new Error(`Failed to delete checkpoint: ${res.statusText}`);
    }
  }
}

/**
 * 画面右下にステータストーストを表示する（preload-extension のトースト要素があれば再利用する）
 */
function showStatusToast(message: string, durationMs: number = 3500): void {
  let toast = document.getElementById('sandbox-status-toast');
  if (!toast) {
    toast = document.createElement('div');
    toast.id = 'sandbox-status-toast';
    toast.style.position = 'fixed';
    toast.style.bottom = '28px';
    toast.style.right = '20px';
    toast.style.zIndex = '10000';
    toast.style.padding = '8px 14px';
    toast.style.borderRadius = '6px';
    toast.style.backgroundColor = 'var(--jp-layout-color2, #2b2b2b)';
    toast.style.color = 'var(--jp-ui-font-color1, #ffffff)';
    toast.style.border = '1px solid var(--jp-border-color1, #555555)';
    toast.style.boxShadow = '0 4px 12px rgba(0, 0, 0, 0.25)';
    toast.style.fontSize = '12px';
    toast.style.fontFamily = 'var(--jp-ui-font-family, sans-serif)';
    toast.style.transition = 'opacity 0.25s ease';
    toast.style.pointerEvents = 'none';
    document.body.appendChild(toast);
  }
  toast.textContent = message;
  toast.style.opacity = '1';

  const prevTimer = (toast as any)._hideTimer;
  if (prevTimer) {
    clearTimeout(prevTimer);
  }
  if (durationMs > 0) {
    (toast as any)._hideTimer = setTimeout(() => {
      if (toast) toast.style.opacity = '0';
    }, durationMs);
  }
}

const hostDrivePlugin: JupyterFrontEndPlugin<void> = {
  id: 'electron-jupyter-sandbox:host-drive-extension',
  autoStart: true,
  requires: [IDocumentManager, IFileBrowserFactory],
  activate: (app: JupyterFrontEnd, docManager: IDocumentManager, factory: IFileBrowserFactory) => {
    const drive = new HostDrive('');
    docManager.services.contents.addDrive(drive);
    (docManager.services.contents as any)._defaultDrive = drive;
    console.log('[HostDrive] Host Contents Drive successfully registered as primary default drive.');

    // Electron ネイティブメニュー（インポート / エクスポート）との IPC 連携
    const electronApp = (window as any).ElectronApp;
    if (electronApp) {
      if (typeof electronApp.onFileImported === 'function') {
        electronApp.onFileImported(async (payload: { fileNames?: string[]; openFile?: string }) => {
          try {
            const browser = factory.tracker.currentWidget;
            if (browser && browser.model) {
              await browser.model.refresh();
            }
            if (payload?.openFile) {
              await docManager.openOrReveal(payload.openFile);
            }
          } catch (err) {
            console.error('[HostDrive] Failed to handle imported file:', err);
          }
        });
      }

      if (typeof electronApp.onRequestExportData === 'function') {
        electronApp.onRequestExportData(async (payload: { targetPath?: string }) => {
          if (!payload?.targetPath) return;
          try {
            const currentWidget = app.shell.currentWidget;
            const context = currentWidget ? docManager.contextForWidget(currentWidget) : undefined;
            let targetApiPath = context?.path;

            if (!targetApiPath) {
              const browser = factory.tracker.currentWidget;
              const selected = browser?.selectedItems().next();
              if (selected && !selected.done && selected.value) {
                targetApiPath = selected.value.path;
              }
            }

            if (!targetApiPath) {
              targetApiPath = 'welcome.ipynb';
            }

            if (context && context.model.dirty) {
              await context.save();
            }

            const model = await drive.get(targetApiPath, { content: true });
            let exportContent: string;
            let format: 'text' | 'base64' = 'text';

            if (model.type === 'notebook' || model.format === 'json') {
              exportContent = JSON.stringify(model.content, null, 1) + '\n';
            } else if (model.format === 'base64') {
              exportContent = String(model.content || '');
              format = 'base64';
            } else {
              exportContent = String(model.content || '');
            }

            const res = await electronApp.completeExportFile(payload.targetPath, exportContent, format);
            if (res?.success) {
              const savedName = payload.targetPath.split(/[/\\]/).pop() || targetApiPath;
              showStatusToast(`✅ エクスポートしました: ${savedName}`, 3500);
            } else {
              showStatusToast(`❌ エクスポートに失敗しました: ${res?.error || '不明なエラー'}`, 4500);
            }
          } catch (err: any) {
            console.error('[HostDrive] Failed to export active document:', err);
            if (typeof electronApp.cancelExportFile === 'function') {
              await electronApp.cancelExportFile(payload.targetPath).catch(() => {});
            }
            const msg = String(err?.message || err || '');
            if (msg.includes('Not Found') || msg.includes('404')) {
              showStatusToast('⚠️ エクスポート対象のノートブックが見つかりません。ノートブックを開いてから再度お試しください。', 4500);
            } else {
              showStatusToast(`❌ エクスポートに失敗しました: ${msg || '不明なエラー'}`, 4500);
            }
          }
        });
      }
    }
  }
};

export default hostDrivePlugin;
