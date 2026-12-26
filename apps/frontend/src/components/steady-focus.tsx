"use client";

import { Component, createRef, type ReactNode } from "react";

type Props = { className?: string; children: ReactNode };
type Held = { control: Element; top: number } | null;

// The part of a page where cards come and go while the learner types in one of them. When a change moves the control in
// use, the page scrolls by the same distance, so the control stays where the learner sees it. The browser's own scroll
// anchoring does not do this in every layout. A class, because only a class can measure before React changes the page.
export class SteadyFocus extends Component<Props> {
  root = createRef<HTMLDivElement>();

  getSnapshotBeforeUpdate(): Held {
    const control = document.activeElement;
    if (!control || !this.root.current?.contains(control)) {
      return null;
    }
    const { top, bottom } = control.getBoundingClientRect();
    // Out of view: the learner is reading another part of the page.
    return bottom > 0 && top < window.innerHeight ? { control, top } : null;
  }

  componentDidUpdate(_props: Props, _state: unknown, held: Held) {
    if (held && document.activeElement === held.control) {
      const moved = held.control.getBoundingClientRect().top - held.top;
      if (moved) {
        window.scrollBy({ top: moved, behavior: "instant" });
      }
    }
  }

  render() {
    return (
      <div className={this.props.className} ref={this.root}>
        {this.props.children}
      </div>
    );
  }
}
