interface SkeletonRowsProps {
  rows?: number;
  columns?: number;
}

export function SkeletonRows({ rows = 5, columns = 5 }: SkeletonRowsProps) {
  return (
    <div
      aria-busy="true"
      aria-label="Loading records"
      className="liquid-glass-card overflow-hidden rounded-2xl p-4"
    >
      <div className="space-y-3">
        <div
          className="grid gap-3 border-b border-[#A9BDC9]/45 pb-3"
          style={{
            gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
          }}
        >
          {Array.from({ length: columns }).map((_, idx) => (
            <div
              key={idx}
              className="skeleton h-4 w-3/4 animate-pulse rounded bg-[#D5E1E8]/85"
            />
          ))}
        </div>

        {Array.from({ length: rows }).map((_, rowIdx) => (
          <div
            key={rowIdx}
            className="grid gap-3 py-2"
            style={{
              gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
            }}
          >
            {Array.from({ length: columns }).map((_, colIdx) => (
              <div
                key={colIdx}
                className="skeleton h-5 w-full animate-pulse rounded bg-[#E8EFF3]/90"
              />
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

interface SkeletonStatCardsProps {
  count?: number;
}

export function SkeletonStatCards({ count = 4 }: SkeletonStatCardsProps) {
  return (
    <div
      aria-busy="true"
      aria-label="Loading metrics"
      className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4"
    >
      {Array.from({ length: count }).map((_, idx) => (
        <div
          key={idx}
          className="liquid-glass-card space-y-3 rounded-2xl p-5"
        >
          <div className="skeleton h-4 w-1/2 animate-pulse rounded bg-[#D5E1E8]/85" />
          <div className="skeleton h-9 w-2/3 animate-pulse rounded bg-[#E8EFF3]/90" />
          <div className="skeleton h-4 w-3/4 animate-pulse rounded bg-[#D5E1E8]/75" />
        </div>
      ))}
    </div>
  );
}
