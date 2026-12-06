import { PageLoadingState } from "@/components/page-state";

// Phase 11 slice 11-C (plan C7; F12): the lesson page's own loading state, shaped like its header and video panel.
export default function Loading() {
  return <PageLoadingState variant="lesson" />;
}
