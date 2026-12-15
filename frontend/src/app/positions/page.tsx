import type { Metadata } from "next";

import { PositionsView } from "@/components/views/account-views";

export const metadata: Metadata = { title: "Positions · NIFTY Terminal" };

export default function Page() {
  return <PositionsView />;
}
