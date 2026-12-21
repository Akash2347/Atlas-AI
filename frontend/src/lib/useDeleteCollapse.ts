import { useCallback, useRef, useState } from 'react';

const COLLAPSE_DURATION_MS = 230;

/**
 * Reusable Delete Collapse coordinator:
 *  - Prevents duplicate delete requests for the same item ID.
 *  - Awaits backend deletion BEFORE collapsing the item visually.
 *  - On backend failure, restores the item untouched and rethrows for error UI.
 *  - On backend success, collapses smoothly (230ms) then runs `onRemoved`.
 */
export function useDeleteCollapse() {
  const [deletingIds, setDeletingIds] = useState<Record<string, boolean>>({});
  const [collapsingIds, setCollapsingIds] = useState<Record<string, boolean>>({});
  const inFlightRef = useRef<Set<string>>(new Set());

  const runDelete = useCallback(
    async (
      id: string,
      performDelete: () => Promise<void> | void,
      onRemoved: () => void,
    ): Promise<boolean> => {
      const key = String(id);
      if (inFlightRef.current.has(key)) return false;
      inFlightRef.current.add(key);
      setDeletingIds(prev => ({ ...prev, [key]: true }));
      try {
        await performDelete();
        setCollapsingIds(prev => ({ ...prev, [key]: true }));
        const reduced =
          typeof window !== 'undefined' &&
          typeof window.matchMedia === 'function' &&
          window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (!reduced) {
          await new Promise(resolve => window.setTimeout(resolve, COLLAPSE_DURATION_MS));
        }
        onRemoved();
        return true;
      } catch (err) {
        setCollapsingIds(prev => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
        throw err;
      } finally {
        inFlightRef.current.delete(key);
        setDeletingIds(prev => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
        setCollapsingIds(prev => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
      }
    },
    [],
  );

  return {
    runDelete,
    isDeleting: (id: string | number) => Boolean(deletingIds[String(id)]),
    isCollapsing: (id: string | number) => Boolean(collapsingIds[String(id)]),
  };
}
