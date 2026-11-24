import type { ReactNode } from "react";

const paths: Record<string, ReactNode> = {
  logo: <><path d="m3 9 9-5 9 5-9 5-9-5Z"/><path d="m3 13 9 5 9-5M7 17l5 3 5-3"/></>,
  plus: <path d="M12 5v14M5 12h14"/>,
  search: <><circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4 4"/></>,
  arrow: <path d="M5 12h14m-6-6 6 6-6 6"/>,
  check: <path d="m5 12 4 4L19 6"/>,
  clock: <><circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/></>,
  undo: <path d="M8 5 3 10l5 5m-5-5h10a6 6 0 0 1 0 12"/>,
  redo: <path d="m16 5 5 5-5 5m5-5H11a6 6 0 0 0 0 12"/>,
  trigger: <path d="m13 3-8 11h6l-1 7 9-11h-6l1-7Z"/>,
  data: <><path d="M9 6H7v4l-2 2 2 2v4h2m6-12h2v4l2 2-2 2v4h-2"/><path d="M11 12h2"/></>,
  logic: <><rect x="9" y="3" width="6" height="5" rx="1"/><path d="M12 8v5m-6 3v-3h12v3"/><rect x="3" y="16" width="6" height="5" rx="1"/><rect x="15" y="16" width="6" height="5" rx="1"/></>,
  control: <><circle cx="12" cy="12" r="8"/><path d="M12 8v4m0 4h.01"/></>,
  http: <><circle cx="12" cy="12" r="8"/><path d="M4 12h16m-8-8a12 12 0 0 1 0 16 12 12 0 0 1 0-16Z"/></>,
  flow: <><rect x="3" y="8" width="7" height="8" rx="1"/><rect x="15" y="8" width="6" height="8" rx="1"/><path d="M10 12h5"/></>,
  link: <path d="M8 16l8-8m-3-3 1-1a4 4 0 0 1 6 6l-4 4a4 4 0 0 1-6 0m1 5-1 1a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0"/>,
  play: <path d="m8 5 12 7-12 7V5Z"/>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/></>,
};

export function Icon({ name }: { name: string }) {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {Object.hasOwn(paths, name) ? paths[name] : paths.flow}
  </svg>;
}
