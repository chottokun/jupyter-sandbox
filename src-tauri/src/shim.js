(function () {
  function subscribe(name, cb) {
    let disposed = false;
    let unlisten = null;
    const tauri = window.__TAURI__;
    if (!tauri || !tauri.event || typeof tauri.event.listen !== "function") {
      return function () {};
    }

    tauri.event
      .listen(name, function (e) {
        if (!disposed && typeof cb === "function") {
          cb(e.payload);
        }
      })
      .then(function (fn) {
        if (disposed) {
          if (typeof fn === "function") {
            fn();
          }
        } else {
          unlisten = fn;
        }
      })
      .catch(function (err) {
        console.error("[ElectronApp shim] listen failed:", name, err);
      });

    return function () {
      disposed = true;
      if (typeof unlisten === "function") {
        const fn = unlisten;
        unlisten = null;
        fn();
      }
    };
  }

  window.ElectronApp = {
    isElectron: false,
    isTauri: true,
    openFile: function () {
      return window.__TAURI__.core.invoke("ejs_open_file");
    },
    saveFile: function (defaultName, data) {
      return window.__TAURI__.core.invoke("ejs_save_file", {
        defaultName: defaultName,
        data: data,
      });
    },
    completeExportFile: function (targetPath, content, format) {
      return window.__TAURI__.core.invoke("ejs_complete_export_file", {
        targetPath: targetPath,
        content: content,
        format: format,
      });
    },
    cancelExportFile: function (targetPath) {
      return window.__TAURI__.core.invoke("ejs_cancel_export_file", {
        targetPath: targetPath,
      });
    },
    onFileImported: function (cb) {
      return subscribe("app:file-imported", cb);
    },
    onRequestExportData: function (cb) {
      return subscribe("app:request-export-data", cb);
    },
  };
})();
