import type { Metadata } from "next";
import { Suspense } from "react";

import { DepthView } from "@/components/views/depth-view";

export const metadata: Metadata = { title: "Market Depth · NIFTY Terminal" };

export default function Page() {
  return (
    <Suspense>
      <DepthView />
    </Suspense>
  );
}
