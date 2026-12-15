import type { Metadata } from "next";

import { BrokerView } from "@/components/views/broker-view";

export const metadata: Metadata = { title: "Broker Connection · NIFTY Terminal" };

export default function Page() {
  return <BrokerView />;
}
