import type { SchemaResponse } from './api';

const DEFAULT_SCOPE = '__default__';

type CachedEntry = { revision: number; data: SchemaResponse };

const cachedSchemaEntries = new Map<string, CachedEntry>();
const inFlightSchemaPromises = new Map<string, Promise<SchemaResponse>>();

function normalizeKey(sourceId?: string | null): string {
  const trimmed = typeof sourceId === 'string' ? sourceId.trim() : '';
  return trimmed || DEFAULT_SCOPE;
}

export function getCachedSchemaEntry(sourceId?: string | null): CachedEntry | null {
  return cachedSchemaEntries.get(normalizeKey(sourceId)) ?? null;
}

export function setCachedSchemaEntry(
  entry: CachedEntry | null,
  sourceId?: string | null,
) {
  const key = normalizeKey(sourceId);
  if (entry === null) {
    cachedSchemaEntries.delete(key);
  } else {
    cachedSchemaEntries.set(key, entry);
  }
}

export function getInFlightSchemaPromise(sourceId?: string | null): Promise<SchemaResponse> | null {
  return inFlightSchemaPromises.get(normalizeKey(sourceId)) ?? null;
}

export function setInFlightSchemaPromise(
  promise: Promise<SchemaResponse> | null,
  sourceId?: string | null,
) {
  const key = normalizeKey(sourceId);
  if (promise === null) {
    inFlightSchemaPromises.delete(key);
  } else {
    inFlightSchemaPromises.set(key, promise);
  }
}

export function clearSchemaClientCache(sourceId?: string | null) {
  if (sourceId !== undefined && sourceId !== null && sourceId.trim() !== '') {
    const key = normalizeKey(sourceId);
    cachedSchemaEntries.delete(key);
    inFlightSchemaPromises.delete(key);
    return;
  }
  cachedSchemaEntries.clear();
  inFlightSchemaPromises.clear();
}
