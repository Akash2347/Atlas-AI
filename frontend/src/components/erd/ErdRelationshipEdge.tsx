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
    ? '#22D3EE'
    : isHighlighted
      ? '#60A5FA'
      : isVerified
        ? '#38BDF8'
        : '#F59E0B';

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
                ? 'border-[#22D3EE] bg-[#0B192C] text-[#67E8F9]'
                : isVerified
                  ? 'border-[#1E3A5F] bg-[#0F172A]/95 text-[#7DD3FC]'
                  : 'border-[#92400E] bg-[#1C140A]/95 text-[#FCD34D]'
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
