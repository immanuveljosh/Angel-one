import type { Metadata } from "next";

import { PortfolioView } from "@/components/views/account-views";

export const metadata: Metadata = { title: "Portfolio · NIFTY Terminal" };

export default function Page() {
  return <PortfolioView />;
}
