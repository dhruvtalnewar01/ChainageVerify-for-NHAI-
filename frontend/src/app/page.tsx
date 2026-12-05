"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { FolderIntakeForm } from "@/components/intake/FolderIntakeForm";
import { IntakeHeader } from "@/components/intake/IntakeHeader";
import { ProjectsTable } from "@/components/intake/ProjectsTable";
import { RouteErrorBoundary } from "@/components/layout/RouteErrorBoundary";
import { fetchHealth, fetchProjects } from "@/lib/api";
import type { HealthResponse, ProjectDetail, ProjectSummary } from "@/lib/types";

function WorkspaceHomeContent() {
  const router = useRouter();

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [healthError, setHealthError] = useState<unknown>(null);

  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [projectsLoading, setProjectsLoading] = useState(true);
  const [projectsError, setProjectsError] = useState<unknown>(null);

  const refreshHealth = useCallback(async () => {
    setHealthLoading(true);
    setHealthError(null);
    try {
      const data = await fetchHealth();
      setHealth(data);
    } catch (err) {
      setHealthError(err);
    } finally {
      setHealthLoading(false);
    }
  }, []);

  const refreshProjects = useCallback(async () => {
    setProjectsLoading(true);
    setProjectsError(null);
    try {
      const data = await fetchProjects();
      setProjects(data.projects);
    } catch (err) {
      setProjectsError(err);
    } finally {
      setProjectsLoading(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetchHealth()
      .then((data) => {
        if (!cancelled) {
          setHealth(data);
          setHealthError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) setHealthError(err);
      })
      .finally(() => {
        if (!cancelled) setHealthLoading(false);
      });

    fetchProjects()
      .then((data) => {
        if (!cancelled) {
          setProjects(data.projects);
          setProjectsError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) setProjectsError(err);
      })
      .finally(() => {
        if (!cancelled) setProjectsLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, []);

  const handleProjectCreated = (created: ProjectDetail) => {
    void refreshProjects();
    router.push(`/projects/${encodeURIComponent(created.id)}`);
  };

  const handleProjectDeleted = (projectId: string) => {
    setProjects((prev) => prev.filter((p) => p.id !== projectId));
  };

  return (
    <div className="mx-auto max-w-[1360px] space-y-10 px-4 py-8 sm:px-6 lg:px-8">
      <IntakeHeader
        health={health}
        healthLoading={healthLoading}
        healthError={healthError}
        onRefreshHealth={() => void refreshHealth()}
      />

      <FolderIntakeForm onProjectCreated={handleProjectCreated} />

      <ProjectsTable
        projects={projects}
        loading={projectsLoading}
        error={projectsError}
        onRetry={() => void refreshProjects()}
        onDeleted={handleProjectDeleted}
      />
    </div>
  );
}

export default function HomePage() {
  return (
    <RouteErrorBoundary title="Workspace Loading Error">
      <WorkspaceHomeContent />
    </RouteErrorBoundary>
  );
}
