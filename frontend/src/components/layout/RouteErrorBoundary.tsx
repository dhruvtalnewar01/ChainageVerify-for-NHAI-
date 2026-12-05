"use client";

import { Component, type ReactNode } from "react";
import { ErrorBanner } from "./ErrorBanner";

interface Props {
  children: ReactNode;
  title?: string;
}

interface State {
  error: Error | null;
}

export class RouteErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  private handleReset = () => {
    this.setState({ error: null });
  };

  render() {
    if (this.state.error) {
      return (
        <div className="mx-auto max-w-[1360px] px-4 py-8 sm:px-6 lg:px-8">
          <ErrorBanner
            error={this.state.error}
            title={this.props.title ?? "View Rendering Error"}
            onRetry={this.handleReset}
          />
        </div>
      );
    }
    return this.props.children;
  }
}
