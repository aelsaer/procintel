"use client";

import { useState, type ReactNode } from "react";
import { Pager } from "@/components/procurement-ui";

/** A list already in the browser, shown `size` rows at a time with previous / next. */
export function PagedList<T>({
  items,
  size = 10,
  label,
  children,
}: {
  items: T[];
  size?: number;
  label: string;
  children: (item: T, index: number) => ReactNode;
}) {
  const [offset, setOffset] = useState(0);
  const start = offset < items.length ? offset : 0;
  return (
    <>
      <div className="compact-list">{items.slice(start, start + size).map((item, index) => children(item, start + index))}</div>
      <Pager label={label} offset={start} limit={size} total={items.length} onChange={setOffset} />
    </>
  );
}
