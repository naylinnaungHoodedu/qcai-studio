import Link from "next/link";
import { ReactNode } from "react";

import { LessonNavigationStatus } from "@/components/lesson-navigation-status";
import { PrimaryNav } from "@/components/primary-nav";
import { RouteLoadingBoundary } from "@/components/route-loading-boundary";
import { SiteFooter } from "@/components/site-footer";
import { TeachingAssistantChat } from "@/components/teaching-assistant-chat";
import { ThemeToggle } from "@/components/theme-toggle";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="site-header">
        <div>
          <Link href="/" className="brand-mark">
            QC+AI Studio
          </Link>
          <p className="brand-subtitle">
            Hardware-constrained learning for quantum computing and artificial intelligence
          </p>
        </div>
        <div className="site-header-actions">
          <ThemeToggle />
          <PrimaryNav />
        </div>
      </header>
      <main id="main-content">
        <LessonNavigationStatus />
        <RouteLoadingBoundary>{children}</RouteLoadingBoundary>
      </main>
      <SiteFooter />
      <TeachingAssistantChat />
    </div>
  );
}
