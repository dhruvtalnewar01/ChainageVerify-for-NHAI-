"use client";

import { useState } from "react";
import { Download, FileSpreadsheet, FileText, Loader2 } from "lucide-react";
import { downloadScrutinyExport } from "@/lib/api";
import type { ExportFormatType } from "@/lib/types";

interface ExportMenuProps {
  projectId: string;
  disabled: boolean;
  onError: (err: unknown) => void;
}

export function ExportMenu({ projectId, disabled, onError }: ExportMenuProps) {
  const [downloading, setDownloading] = useState<ExportFormatType | null>(null);

  const handleExport = async (format: ExportFormatType) => {
    setDownloading(format);
    try {
      await downloadScrutinyExport(projectId, format, false);
    } catch (err) {
      onError(err);
    } finally {
      setDownloading(null);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        disabled={disabled || downloading !== null}
        onClick={() => handleExport("xlsx")}
        data-testid="export-xlsx-btn"
        className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold text-[#16654A] disabled:opacity-50"
      >
        {downloading === "xlsx" ? (
          <Loader2
            className="h-4 w-4 animate-spin text-[#08131F]"
            strokeWidth={1.8}
            aria-hidden="true"
          />
        ) : (
          <FileSpreadsheet
            className="h-4 w-4 text-[#16654A]"
            strokeWidth={1.8}
            aria-hidden="true"
          />
        )}
        <span>Export XLSX</span>
      </button>

      <button
        type="button"
        disabled={disabled || downloading !== null}
        onClick={() => handleExport("pdf")}
        data-testid="export-pdf-btn"
        className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold text-[#08131F] disabled:opacity-50"
      >
        {downloading === "pdf" ? (
          <Loader2
            className="h-4 w-4 animate-spin text-[#08131F]"
            strokeWidth={1.8}
            aria-hidden="true"
          />
        ) : (
          <FileText
            className="h-4 w-4 text-[#2E4F6B]"
            strokeWidth={1.8}
            aria-hidden="true"
          />
        )}
        <span>Export PDF</span>
        <Download className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
      </button>
    </div>
  );
}
