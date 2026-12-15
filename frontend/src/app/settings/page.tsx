import type { Metadata } from "next";

import { SettingsView } from "@/components/views/settings-view";

export const metadata: Metadata = { title: "Settings · NIFTY Terminal" };

export default function Page() {
  return <SettingsView />;
}
