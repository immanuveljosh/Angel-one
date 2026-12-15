import type { Metadata } from "next";

import { OptionsView } from "@/components/views/options-view";

export const metadata: Metadata = { title: "Options Chain · NIFTY Terminal" };

export default function Page() {
  return <OptionsView />;
}
