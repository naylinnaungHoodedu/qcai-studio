import { PageLoadingState } from "@/components/page-state";

// Phase 11 slice 11-C (plan C7; F12): the modules hub's own loading state, shaped like its hero.
export default function Loading() {
  return <PageLoadingState variant="modules" />;
}
