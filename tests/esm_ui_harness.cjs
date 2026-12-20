const { registerHooks } = require('node:module');
const path = require('node:path');
const vm = require('node:vm');
const { pathToFileURL } = require('node:url');

const staticDir = path.join(__dirname, '../static') + path.sep;
const staticRoot = pathToFileURL(staticDir).href;
const DEFAULT_MODULES = [
  'airport_data.js',
  'airport_ui.js',
  'app/api.js',
  'app/store.js',
  'app/common.js',
  'app/route_form.js',
  'app/dashboard.js',
  'app/browser_profiles.js',
  'app/tail_form.js',
  'app/tail_jobs.js',
  'app/tail_results.js',
  'app/workspace.js',
  'app/settings.js',
];

let sequence = 0;
let pendingCaseId = null;
const overridesByCase = new Map();
globalThis.__esmTestOverrides = overridesByCase;

function caseFromUrl(url) {
  const match = String(url || '').match(/[?&](?:case|raw)=(\d+)/);
  return match ? Number(match[1]) : null;
}

registerHooks({
  resolve(specifier, context, nextResolve) {
    const resolved = nextResolve(specifier, context);
    if (resolved.url.includes('?raw=')) {
      return resolved;
    }
    const parentUrl = String(context.parentURL || '');
    if (parentUrl.includes('?raw=')) {
      const caseId = caseFromUrl(parentUrl);
      if (resolved.url.startsWith(staticRoot)) {
        const url = new URL(resolved.url);
        url.search = `?case=${caseId}`;
        return { url: url.href, shortCircuit: true };
      }
      return resolved;
    }
    const caseId = caseFromUrl(parentUrl) ?? pendingCaseId;
    if (caseId !== null && resolved.url.startsWith(staticRoot) && !resolved.url.includes('?case=')) {
      const url = new URL(resolved.url);
      url.search = `?case=${caseId}`;
      return { url: url.href, shortCircuit: true };
    }
    return resolved;
  },
  load(url, context, nextLoad) {
    if (!url.startsWith(staticRoot)) {
      return nextLoad(url, context);
    }
    if (url.includes('?raw=')) {
      return nextLoad(url.split('?')[0], { ...context, format: 'module' });
    }
    const caseId = caseFromUrl(url);
    const cleanUrl = url.split('?')[0];
    const rel = cleanUrl.slice(staticRoot.length);
    let caseOverrides = overridesByCase.get(caseId);
    if (!caseOverrides) {
      caseOverrides = new Map();
      overridesByCase.set(caseId, caseOverrides);
    }
    if (!caseOverrides.has(rel)) caseOverrides.set(rel, {});
    const loaded = nextLoad(cleanUrl, { ...context, format: 'module' });
    const sourceText = String(loaded.source || '');
    const functionNames = [...sourceText.matchAll(/^export\s+(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(/gm)]
      .map(match => match[1]);
    if (!functionNames.length || rel === 'app.js') {
      return { format: 'module', source: sourceText, shortCircuit: true };
    }
    const rawUrl = `${cleanUrl}?raw=${caseId}`;
    const wrappers = functionNames.map(name =>
      `export ${sourceText.includes(`export async function ${name}(`) ? 'async ' : ''}function ${name}(...args) {` +
      ` const fn = Object.hasOwn(__ov, ${JSON.stringify(name)}) ? __ov[${JSON.stringify(name)}] : __real.${name};` +
      ` return fn(...args); }`
    ).join('\n');
    const wrapperSource =
      `export * from ${JSON.stringify(rawUrl)};\n` +
      `import * as __real from ${JSON.stringify(rawUrl)};\n` +
      `const __ov = globalThis.__esmTestOverrides.get(${caseId})?.get(${JSON.stringify(rel)}) || {};\n` +
      wrappers + '\n';
    return { format: 'module', source: wrapperSource, shortCircuit: true };
  },
});

async function importCaseModule(rel, caseId) {
  const target = `${staticRoot}${rel}?case=${caseId}`;
  pendingCaseId = caseId;
  try {
    return await import(target);
  } finally {
    pendingCaseId = null;
  }
}

async function createEsmContext(globals = {}, modules = DEFAULT_MODULES) {
  const caseId = ++sequence;
  const caseOverrides = new Map();
  overridesByCase.set(caseId, caseOverrides);

  const previousGlobals = new Map();
  for (const [key, value] of Object.entries(globals)) {
    previousGlobals.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
  }

  const namespace = {};
  const ownerByName = new Map();
  try {
    for (const rel of modules) {
      const mod = await importCaseModule(rel, caseId);
      for (const [name, value] of Object.entries(mod)) {
        namespace[name] = value;
        ownerByName.set(name, rel);
      }
    }
  } catch (error) {
    restoreGlobals(previousGlobals);
    throw error;
  }

  const sandbox = {
    URL, URLSearchParams, Date, AbortController, Intl, JSON, Number, String, Boolean, Array, Set, Map,
    console, setTimeout, clearTimeout, setInterval, clearInterval,
    ...globals,
  };
  const holdersByName = new Map();
  for (const [name, value] of Object.entries(namespace)) {
    if (typeof value === 'function') {
      const holder = { fn: value, original: value };
      holdersByName.set(name, holder);
      Object.defineProperty(sandbox, name, {
        configurable: true,
        enumerable: true,
        get: () => holder.fn,
        set(next) {
          holder.fn = next;
          const rel = ownerByName.get(name);
          if (!caseOverrides.has(rel)) caseOverrides.set(rel, {});
          caseOverrides.get(rel)[name] = next;
        },
      });
    } else {
      sandbox[name] = value;
    }
  }
  const ctx = vm.createContext(sandbox);
  return {
    ctx,
    namespace,
    caseId,
    setOverride(rel, name, fn) {
      if (!caseOverrides.has(rel)) caseOverrides.set(rel, {});
      caseOverrides.get(rel)[name] = fn;
    },
    resetOverride(rel, name) {
      if (caseOverrides.has(rel)) delete caseOverrides.get(rel)[name];
      const holder = holdersByName.get(name);
      if (holder) holder.fn = holder.original;
    },
    cleanup() {
      overridesByCase.delete(caseId);
      restoreGlobals(previousGlobals);
    },
  };
}

function restoreGlobals(previousGlobals) {
  for (const [key, descriptor] of previousGlobals.entries()) {
    if (descriptor) Object.defineProperty(globalThis, key, descriptor);
    else delete globalThis[key];
  }
}

module.exports = { createEsmContext, DEFAULT_MODULES, staticDir };
