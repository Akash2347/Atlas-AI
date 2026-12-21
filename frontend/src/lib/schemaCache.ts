import type { SchemaResponse } from './api';

let cachedSchemaEntry: { revision: number; data: SchemaResponse } | null = null;
let inFlightSchemaPromise: Promise<SchemaResponse> | null = null;

export function getCachedSchemaEntry() {
  return cachedSchemaEntry;
}

export function setCachedSchemaEntry(entry: { revision: number; data: SchemaResponse } | null) {
  cachedSchemaEntry = entry;
}

export function getInFlightSchemaPromise() {
  return inFlightSchemaPromise;
}

export function setInFlightSchemaPromise(promise: Promise<SchemaResponse> | null) {
  inFlightSchemaPromise = promise;
}

export function clearSchemaClientCache() {
  cachedSchemaEntry = null;
  inFlightSchemaPromise = null;
}
