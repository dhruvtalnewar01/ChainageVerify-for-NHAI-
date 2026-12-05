import { isValidElement, type ReactNode } from "react";
import type { LucideIcon } from "lucide-react";

interface EmptyStateProps {
  icon?: LucideIcon | ReactNode;
  title: string;
  description: string;
  action?: ReactNode;
  testId?: string;
}

export function EmptyState({
  icon: IconOrNode,
  title,
  description,
  action,
  testId,
}: EmptyStateProps) {
  let renderedIcon: ReactNode = null;
  if (IconOrNode) {
    if (isValidElement(IconOrNode)) {
      renderedIcon = IconOrNode;
    } else if (
      typeof IconOrNode === "function" ||
      typeof IconOrNode === "object"
    ) {
      const IconComponent = IconOrNode as LucideIcon;
      renderedIcon = (
        <IconComponent
          className="h-6 w-6 text-[#16314A]"
          strokeWidth={1.75}
          aria-hidden="true"
        />
      );
    } else {
      renderedIcon = IconOrNode;
    }
  }

  return (
    <div
      data-testid={testId}
      className="liquid-glass-card liquid-hover-panel flex flex-col items-center justify-center rounded-2xl border-dashed border-[#5F7F98]/45 px-6 py-12 text-center"
    >
      {renderedIcon ? (
        <div className="liquid-glass-pill mb-4 inline-flex h-12 w-12 items-center justify-center rounded-xl text-[#16314A]">
          {renderedIcon}
        </div>
      ) : null}
      <h3 className="text-xl font-bold text-[#08131F]">{title}</h3>
      <p className="mt-2 max-w-lg text-base font-medium text-[#2E4F6B]">
        {description}
      </p>
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  );
}
