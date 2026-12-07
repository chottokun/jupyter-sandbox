#!/usr/bin/env node
/**
 * JupyterLite ビルド出力（jupyterlite/）から本番不要ファイルを削除・検証するスクリプト。
 * --dir <path> で対象ディレクトリを指定可能（省略時はリポジトリ直下の jupyterlite/）。
 * --check 指定時は削除を行わず、不要ファイルの残存チェックおよび必須ファイルの存在チェックを実施する。
 */

const fs = require('fs');
const path = require('path');

const ROOT_DIR = path.resolve(__dirname, '..');
const DEFAULT_TARGET_DIR = path.join(ROOT_DIR, 'jupyterlite');

// パッケージに必ず含まれていなければならない相対パス一覧
const REQUIRED_RELATIVE_FILES = [
  'lab/index.html',
  'jupyter-lite.json',
  'static/pyodide/pyodide.asm.wasm',
  'static/pyodide/pyodide-lock.json',
  'static/pyodide/python_stdlib.zip',
  'pypi/all.json',
];

/**
 * コマンドライン引数から対象ディレクトリと --check フラグを解析する。
 * @param {string[]} argv
 */
function parseArgs(argv) {
  let targetDir = DEFAULT_TARGET_DIR;
  let isCheckOnly = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--check') {
      isCheckOnly = true;
    } else if (arg === '--dir' && i + 1 < argv.length) {
      targetDir = path.resolve(process.cwd(), argv[++i]);
    }
  }

  return { targetDir, isCheckOnly };
}

/**
 * 指定ディレクトリ配下を再帰的に走査し、条件に一致するファイルパスを収集する。
 * @param {string} dir 走査対象ディレクトリ
 * @param {(fullPath: string, name: string) => boolean} predicate 判定関数
 * @param {string[]} results 結果配列
 */
function collectMatchingFiles(dir, predicate, results = []) {
  if (!fs.existsSync(dir)) return results;
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      collectMatchingFiles(fullPath, predicate, results);
    } else if (entry.isFile() && predicate(fullPath, entry.name)) {
      results.push(fullPath);
    }
  }
  return results;
}

/**
 * 指定された jupyterlite ディレクトリ配下から削除対象となる不要ファイル一覧を返す。
 * @param {string} targetDir 対象の jupyterlite ディレクトリ
 * @returns {string[]} 対象ファイルの絶対パス一覧
 */
function findUnwantedFiles(targetDir = DEFAULT_TARGET_DIR) {
  if (!fs.existsSync(targetDir)) {
    return [];
  }

  const targets = new Set();

  // 1. 対象ディレクトリ配下のすべてのソースマップ (*.map)
  for (const file of collectMatchingFiles(targetDir, (_p, name) => name.endsWith('.map'))) {
    targets.add(file);
  }

  // 2. 対象ディレクトリ直下のビルド設定・スキーマファイル
  for (const entry of fs.readdirSync(targetDir, { withFileTypes: true })) {
    if (!entry.isFile()) continue;
    if (/^rspack\.config.*\.js$/.test(entry.name) || entry.name === 'jupyterlite.schema.v0.json') {
      targets.add(path.join(targetDir, entry.name));
    }
  }

  // 3. static/pyodide/ 直下の不要ファイル
  const pyodideDir = path.join(targetDir, 'static', 'pyodide');
  if (fs.existsSync(pyodideDir)) {
    const pyodideExactNames = new Set(['python', 'python.exe', 'python.bat', 'python_cli_entry.mjs']);
    for (const entry of fs.readdirSync(pyodideDir, { withFileTypes: true })) {
      if (!entry.isFile()) continue;
      const name = entry.name;
      const isTarget =
        pyodideExactNames.has(name) ||
        name.endsWith('.d.ts') ||
        /^console.*\.html$/.test(name) ||
        name.endsWith('.whl.metadata') ||
        name.endsWith('-tests.zip') ||
        /^test-.*\.whl$/.test(name) ||
        /^test_.*\.whl$/.test(name) ||
        /^test-.*\.zip$/.test(name) ||
        /^numpy_tests-.*\.whl$/.test(name);

      if (isTarget) {
        targets.add(path.join(pyodideDir, name));
      }
    }
  }

  return Array.from(targets).sort();
}

/**
 * 必須ファイルが欠落していないか確認し、欠落している相対パス一覧を返す。
 * @param {string} targetDir 対象の jupyterlite ディレクトリ
 * @returns {string[]} 欠落ファイルの相対パス一覧
 */
function findMissingRequiredFiles(targetDir = DEFAULT_TARGET_DIR) {
  if (!fs.existsSync(targetDir)) {
    return [targetDir];
  }

  const missing = [];
  for (const rel of REQUIRED_RELATIVE_FILES) {
    if (!fs.existsSync(path.join(targetDir, rel))) {
      missing.push(rel);
    }
  }

  // libopenblas-*.zip はバージョン番号が変動するためプレフィックス一致で存在確認する
  const pyodideDir = path.join(targetDir, 'static', 'pyodide');
  const hasOpenblas =
    fs.existsSync(pyodideDir) &&
    fs.readdirSync(pyodideDir).some((name) => name.startsWith('libopenblas-') && name.endsWith('.zip'));
  if (!hasOpenblas) {
    missing.push('static/pyodide/libopenblas-*.zip');
  }

  return missing;
}

function main() {
  const { targetDir, isCheckOnly } = parseArgs(process.argv.slice(2));

  if (!fs.existsSync(targetDir)) {
    if (isCheckOnly) {
      console.error(`[prune_jupyterlite] 対象ディレクトリが存在しません: ${targetDir}`);
      process.exit(1);
    }
    console.log(`[prune_jupyterlite] 対象ディレクトリが存在しないためスキップします: ${targetDir}`);
    process.exit(0);
  }

  const targets = findUnwantedFiles(targetDir);

  if (isCheckOnly) {
    const missing = findMissingRequiredFiles(targetDir);
    if (targets.length > 0 || missing.length > 0) {
      if (targets.length > 0) {
        console.error(`[prune_jupyterlite] 不要ファイルが ${targets.length} 件残っています:`);
        for (const file of targets) {
          console.error(`  - ${path.relative(targetDir, file)}`);
        }
      }
      if (missing.length > 0) {
        console.error(`[prune_jupyterlite] 必須ファイルが ${missing.length} 件欠落しています:`);
        for (const rel of missing) {
          console.error(`  - ${rel}`);
        }
      }
      process.exit(1);
    }

    console.log(`[prune_jupyterlite] チェック完了 (${targetDir}): 不要ファイル 0 件 / 必須ファイル欠落 0 件。`);
    process.exit(0);
  }

  let totalBytes = 0;
  for (const file of targets) {
    const stat = fs.statSync(file);
    totalBytes += stat.size;
    fs.unlinkSync(file);
  }

  const savedMb = (totalBytes / (1024 * 1024)).toFixed(2);
  console.log(`[prune_jupyterlite] 不要ファイル ${targets.length} 件を削除しました（削減サイズ: ${savedMb} MB）。`);
}

if (require.main === module) {
  main();
}

module.exports = { findUnwantedFiles, findMissingRequiredFiles };
