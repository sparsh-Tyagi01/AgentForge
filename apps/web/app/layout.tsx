import type { Metadata } from "next";
import type { ReactNode } from "react";
import "@xyflow/react/dist/style.css";
import "./workspace.css";
import { Providers } from "../features/workflows/providers";

export const metadata: Metadata = { title: "AgentForge", description: "AI workflow automation" };
export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return <html lang="en"><body><Providers>{children}</Providers></body></html>;
}
