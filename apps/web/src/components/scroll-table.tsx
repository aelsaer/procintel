"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

/**
 * Wraps a wide table that scrolls sideways on narrow screens. While its table
 * is wider than the box, the box is a named region reachable with Tab, so a
 * keyboard user can scroll it with the arrow keys (WCAG 2.1.1). When the table
 * fits, it adds no Tab stop.
 */
export function ScrollTable({ label, children }: { label: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [scrollable, setScrollable] = useState(false);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    // ResizeObserver reports once when observing starts, then on every resize.
    const observer = new ResizeObserver(() => setScrollable(element.scrollWidth > element.clientWidth + 1));
    observer.observe(element);
    if (element.firstElementChild) observer.observe(element.firstElementChild);
    return () => observer.disconnect();
  }, []);

  return (
    <div ref={ref} className="table-shell" {...(scrollable ? { role: "region", "aria-label": label, tabIndex: 0 } : {})}>
      {children}
    </div>
  );
}
