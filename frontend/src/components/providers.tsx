"use client";

import { useState } from "react";
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";

import { Toaster } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api";
import { qk } from "@/lib/queries";

export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(() => {
    // Website session expired anywhere -> back to the owner sign-in screen.
    const onError = (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) client.setQueryData(qk.me, null);
    };
    const client: QueryClient = new QueryClient({
      queryCache: new QueryCache({ onError }),
      mutationCache: new MutationCache({ onError }),
      defaultOptions: {
        queries: {
          refetchOnWindowFocus: false,
          retry: (count, err) => !(err instanceof ApiError && err.status > 0 && err.status < 500) && count < 1,
        },
      },
    });
    return client;
  });
  return (
    <QueryClientProvider client={client}>
      <TooltipProvider>
        {children}
        <Toaster position="bottom-right" richColors closeButton />
      </TooltipProvider>
    </QueryClientProvider>
  );
}
