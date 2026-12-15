import type { Metadata } from "next";

import { FundsView } from "@/components/views/account-views";

export const metadata: Metadata = { title: "Account Funds · NIFTY Terminal" };

export default function Page() {
  return <FundsView />;
}
