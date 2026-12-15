import type { Metadata } from "next";
import { Suspense } from "react";

import { ChartView } from "@/components/views/chart-view";

export const metadata: Metadata = { title: "NIFTY Live Chart · NIFTY Terminal" };

export default function Page() {
  return (
    <Suspense>
      <ChartView />
    </Suspense>
  );
}
