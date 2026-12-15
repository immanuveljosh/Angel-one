import type { Metadata } from "next";

import { TradesView } from "@/components/views/account-views";

export const metadata: Metadata = { title: "Trade Book · NIFTY Terminal" };

export default function Page() {
  return <TradesView />;
}
