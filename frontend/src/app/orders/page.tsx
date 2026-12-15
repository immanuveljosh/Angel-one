import type { Metadata } from "next";

import { OrdersView } from "@/components/views/orders-view";

export const metadata: Metadata = { title: "Order Book · NIFTY Terminal" };

export default function Page() {
  return <OrdersView />;
}
