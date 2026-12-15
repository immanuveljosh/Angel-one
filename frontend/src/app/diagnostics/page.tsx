import type { Metadata } from "next";

import { DiagnosticsView } from "@/components/views/diagnostics-view";

export const metadata: Metadata = { title: "API Diagnostics · NIFTY Terminal" };

export default function Page() {
  return <DiagnosticsView />;
}
