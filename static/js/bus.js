// Tiny event bus so views can react to shared state without importing each other.
const handlers = new Map();
export function on(name, fn) {
  if (!handlers.has(name)) handlers.set(name, new Set());
  handlers.get(name).add(fn);
  return () => handlers.get(name).delete(fn);
}
export function emit(name, value) {
  for (const fn of handlers.get(name) || []) fn(value);
}
