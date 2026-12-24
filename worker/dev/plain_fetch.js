// Before worker.js gives every request ten seconds: a browser's socket stays open longer.
export const plain = globalThis.fetch;
