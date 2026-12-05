"use client";

import { useEffect } from "react";

const OPTICAL_SELECTOR = [
  ".liquid-glass-card",
  ".liquid-glass-section",
  ".liquid-glass-table",
  ".liquid-glass-subcard",
  ".liquid-glass-btn",
  ".liquid-glass-btn-primary",
  ".liquid-glass-pill",
  ".liquid-hover-pop",
  ".liquid-hover-row",
  ".liquid-hover-panel",
  ".liquid-hover-3d-glow",
].join(", ");

/**
 * Updates --mx and --my percentages on the nearest optical glass surface under the pointer
 * without triggering React re-renders, creating physical Fresnel/caustic light tracking.
 */
export function PointerSpecularTracker() {
  useEffect(() => {
    if (typeof window === "undefined") return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    let rafId = 0;
    let lastClientX = 0;
    let lastClientY = 0;
    let lastTarget: EventTarget | null = null;
    const tracked = new Set<HTMLElement>();

    const updateSurfaces = () => {
      rafId = 0;
      const el = lastTarget instanceof HTMLElement ? lastTarget : null;
      if (!el) return;

      const matched: HTMLElement[] = [];
      let cur: HTMLElement | null = el;
      while (cur) {
        if (cur.matches(OPTICAL_SELECTOR)) {
          matched.push(cur);
        }
        cur = cur.parentElement;
      }

      for (const prev of tracked) {
        if (!matched.includes(prev)) {
          prev.style.removeProperty("--mx");
          prev.style.removeProperty("--my");
          prev.style.removeProperty("--tilt-x");
          prev.style.removeProperty("--tilt-y");
          tracked.delete(prev);
        }
      }

      for (const node of matched) {
        const rect = node.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) continue;
        const px = ((lastClientX - rect.left) / rect.width) * 100;
        const py = ((lastClientY - rect.top) / rect.height) * 100;
        const clampedX = Math.max(-15, Math.min(115, px));
        const clampedY = Math.max(-15, Math.min(115, py));
        node.style.setProperty("--mx", `${clampedX.toFixed(1)}%`);
        node.style.setProperty("--my", `${clampedY.toFixed(1)}%`);

        // Subtle micro-tilt (max +/- 1.8deg) for glass cards/buttons
        const nx = (clampedX - 50) / 50;
        const ny = (clampedY - 50) / 50;
        node.style.setProperty("--tilt-x", `${(-ny * 1.6).toFixed(2)}deg`);
        node.style.setProperty("--tilt-y", `${(nx * 1.6).toFixed(2)}deg`);
        tracked.add(node);
      }
    };

    const handleMove = (ev: PointerEvent) => {
      if (ev.pointerType !== "mouse") return;
      lastClientX = ev.clientX;
      lastClientY = ev.clientY;
      lastTarget = ev.target;
      if (!rafId) {
        rafId = window.requestAnimationFrame(updateSurfaces);
      }
    };

    const handleLeave = () => {
      for (const prev of tracked) {
        prev.style.removeProperty("--mx");
        prev.style.removeProperty("--my");
        prev.style.removeProperty("--tilt-x");
        prev.style.removeProperty("--tilt-y");
      }
      tracked.clear();
    };

    window.addEventListener("pointermove", handleMove, { passive: true });
    document.addEventListener("pointerleave", handleLeave, { passive: true });
    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      window.removeEventListener("pointermove", handleMove);
      document.removeEventListener("pointerleave", handleLeave);
    };
  }, []);

  return null;
}
