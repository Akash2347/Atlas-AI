import { memo } from 'react';
import { BaseEdge, EdgeLabelRenderer, getSmoothStepPath, useViewportStore, type EdgeProps } from '@xyflow/react';
import type { ErdRelationshipEdge as ErdRelationshipEdgeType } from './erdGraph';

const showLabelAtZoomSelector = (state: { transform: [number, number, number] }) => state.transform[2] >= 0.6;

function ErdRelationshipEdgeInner({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  selected,
  markerEnd,
}: EdgeProps<ErdRelationshipEdgeType>) {
  const showLabelAtZoom = useViewportStore(showLabelAtZoomSelector);
  const parallelCount = Math.max(1, data?.parallelCount ?? 1);
  const parallelIndex = data?.parallelIndex ?? 0;
  const parallelSpread = parallelCount > 1 ? parallelIndex - (parallelCount - 1) / 2 : 0;

  const [edgePath, labelX, labelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 12,
    offset: Math.max(16, 26 + parallelIndex * 18),
  });

  // Slightly separate labels on parallel edges between the same two tables
  const badgeX = labelX + parallelSpread * 12;
  const badgeY = labelY + parallelSpread * 20;

  const isSelected = Boolean(selected || data?.selected);
  const isHighlighted = Boolean(data?.highlighted);
  const isDimmed = Boolean(data?.dimmed);
  const isVerified = (data?.verificationStatus || 'verified') === 'verified';

  const strokeColor = isSelected
    ? '#55BFA3'
    : isHighlighted
      ? '#44AA8F'
      : isVerified
        ? '#0D9B78'
        : '#D6A85C';

  const strokeWidth = isSelected ? 2.6 : isHighlighted ? 2.2 : 1.75;
  const opacity = isDimmed ? 0.14 : isSelected || isHighlighted ? 1 : 0.78;
  const showLabel = isSelected || isHighlighted || showLabelAtZoom;
  const cardinality = data?.cardinality || (isVerified ? '1:N' : 'Inferred');

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        interactionWidth={18}
        style={{
          stroke: strokeColor,
          strokeWidth,
          strokeDasharray: isVerified ? undefined : '6 4',
          opacity,
          transition: 'stroke 120ms ease, stroke-width 120ms ease, opacity 120ms ease',
        }}
      />
      {showLabel && !isDimmed && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: 'absolute',
              transform: `translate(-50%, -50%) translate(${badgeX}px, ${badgeY}px)`,
              pointerEvents: 'none',
            }}
            className={`rounded-md border px-1.5 py-0.5 font-mono text-[10px] font-bold leading-none shadow-sm ${
              isSelected
                ? 'border-[#55BFA3] bg-[#172724] text-[#F2F4F5]'
                : isVerified
                  ? 'border-[#292F30] bg-[#101213]/95 text-[#55BFA3]'
                  : 'border-[#8E6420] bg-[#262015]/95 text-[#D6A85C]'
            }`}
          >
            {cardinality}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

export const ErdRelationshipEdge = memo(ErdRelationshipEdgeInner);
export default ErdRelationshipEdge;
