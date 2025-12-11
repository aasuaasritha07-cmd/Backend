import { useEffect, useState } from "react";
import { useLocation } from "wouter";
import { Button } from "@/components/ui/button";
import { getAuthHeaders } from "@/lib/auth";
import { Download, ArrowLeft, Loader } from "lucide-react";
import { motion } from "framer-motion";
import Navigation from "@/components/Navigation";

export default function Report() {
  const [, setLocation] = useLocation();
  const queryParams = typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : new URLSearchParams();
  const viewerReportId = queryParams.get('reportId');
  const [pdfUrl, setPdfUrl] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  useEffect(() => {
    if (localStorage.getItem("isAuthenticated") !== "true") {
      setLocation("/login");
    }
  }, [setLocation]);

  useEffect(() => {
    let abort = false;
    let objectUrl: string | null = null;

    const loadPdf = async () => {
      setIsLoading(true);
      try {
        if (viewerReportId) {
          const res = await fetch(`/api/report/${viewerReportId}/pdf`, { headers: getAuthHeaders() });
          if (!res.ok) {
            console.error("Failed to fetch report PDF:", res.status);
            setPdfUrl(null);
            return;
          }
          const blob = await res.blob();
          objectUrl = URL.createObjectURL(blob);
          if (!abort) setPdfUrl(objectUrl);
        } else {
          const res = await fetch(`/api/report/pdf`, { headers: getAuthHeaders() });
          if (!res.ok) {
            console.error("Failed to fetch user's latest PDF:", res.status);
            setPdfUrl(null);
          } else {
            const blob = await res.blob();
            objectUrl = URL.createObjectURL(blob);
            if (!abort) setPdfUrl(objectUrl);
          }
        }
      } catch (e) {
        console.error("Error loading PDF:", e);
        setPdfUrl(null);
      } finally {
        if (!abort) setIsLoading(false);
      }
    };

    loadPdf();

    return () => {
      abort = true;
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
      setPdfUrl((cur) => {
        if (cur && cur.startsWith("blob:")) URL.revokeObjectURL(cur);
        return null;
      });
    };
  }, [viewerReportId]);

  const handleDownload = async () => {
    try {
      const endpoint = viewerReportId 
        ? `/api/report/${viewerReportId}/pdf` 
        : `/api/report/pdf`;

      const res = await fetch(endpoint, { headers: getAuthHeaders() });
      if (!res.ok) throw new Error(`Failed to download: ${res.status}`);

      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "Analysis_Report.pdf";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      console.error("Download failed:", err);
    }
  };

  const handleUploadAgain = () => {
    setLocation("/upload");
  };

  return (
    <div className="min-h-screen bg-black text-white">
      <Navigation />

      <div className="pt-24 pb-8 px-4 sm:px-6 lg:px-8">
        <div className="max-w-7xl mx-auto">
          {/* Header with Title and Action Buttons */}
          <motion.div
            className="mb-8 flex items-center justify-between"
            initial={{ opacity: 0, y: -10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
          >
            <div>
              <h1 className="text-3xl font-semibold tracking-tight">
                Analysis Report
              </h1>
              <p className="text-slate-400 text-sm mt-1">
                Review and download your analysis results
              </p>
            </div>
            <div className="flex gap-3">
              <Button
                onClick={() => setLocation("/upload")}
                className="px-4 py-2 rounded-lg border border-slate-800 bg-slate-900/30 text-slate-400 hover:text-blue-400 hover:bg-slate-900/60 hover:border-blue-500/30 transition-all duration-200 gap-2 text-sm font-medium"
                data-testid="button-return-top"
              >
                <ArrowLeft className="h-4 w-4" strokeWidth={1.5} />
                Return
              </Button>
              <Button
                onClick={handleDownload}
                className="px-4 py-2 rounded-lg border border-blue-500/30 bg-blue-500/5 text-blue-400 hover:bg-blue-500/10 hover:border-blue-500/50 transition-all duration-200 gap-2 text-sm font-medium"
                data-testid="button-download"
              >
                <Download className="h-4 w-4" strokeWidth={1.5} />
                Download
              </Button>
            </div>
          </motion.div>

          {/* PDF Viewer Container */}
          <motion.div
            className="relative bg-slate-950 border border-slate-800 rounded-lg overflow-hidden shadow-2xl"
            style={{
              boxShadow: "0 0 40px rgba(30, 58, 138, 0.1), inset 0 1px 0 rgba(96, 165, 250, 0.05)"
            }}
            initial={{ opacity: 0, scale: 0.98 }}
            animate={{ opacity: 1, scale: 1 }}
            transition={{ duration: 0.4, delay: 0.1 }}
          >
            {/* PDF Viewer Content */}
            <div className="w-full h-screen-minus-header relative">
              {isLoading ? (
                <div className="flex items-center justify-center h-full min-h-[70vh]">
                  <div className="text-center">
                    <motion.div
                      animate={{ rotate: 360 }}
                      transition={{ duration: 2, repeat: Infinity, ease: "linear" }}
                      className="inline-block mb-4"
                    >
                      <Loader className="h-8 w-8 text-blue-500/60" strokeWidth={1.5} />
                    </motion.div>
                    <p className="text-slate-300 font-medium text-lg">Loading report</p>
                    <p className="text-slate-500 text-sm mt-1">Please wait a moment</p>
                  </div>
                </div>
              ) : pdfUrl ? (
                <iframe
                  src={pdfUrl}
                  className="w-full h-full bg-white"
                  title="PDF Report"
                  data-testid="iframe-pdf-viewer"
                  style={{ border: "none" }}
                />
              ) : (
                <div className="flex items-center justify-center h-full min-h-[70vh]">
                  <div className="text-center">
                    <div className="inline-flex items-center justify-center w-12 h-12 rounded-lg bg-slate-900/50 border border-slate-800 mb-4">
                      <Loader className="h-6 w-6 text-slate-600" strokeWidth={1.5} />
                    </div>
                    <p className="text-slate-300 font-medium text-lg">Report unavailable</p>
                    <p className="text-slate-500 text-sm mt-1 mb-6">
                      Upload files to generate a new analysis
                    </p>
                    <Button
                      onClick={() => setLocation("/upload")}
                      className="px-6 py-2 rounded-lg border border-blue-500/30 bg-blue-500/5 text-blue-400 hover:bg-blue-500/10 hover:border-blue-500/50 transition-all duration-200 gap-2 font-medium"
                      data-testid="button-new-analysis"
                    >
                      <ArrowLeft className="h-4 w-4" strokeWidth={1.5} />
                      Start New Analysis
                    </Button>
                  </div>
                </div>
              )}
            </div>
          </motion.div>

          {/* Footer Info */}
          <motion.div
            className="mt-8 px-4 py-3 rounded-lg border border-slate-800/50 bg-slate-900/20"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 0.4, delay: 0.3 }}
          >
            <p className="text-slate-500 text-xs text-center">
              Your analysis report is secure and accessible anytime from your account
            </p>
          </motion.div>
        </div>
      </div>

      <style>{`
        .h-screen-minus-header {
          height: calc(100vh - 200px);
          min-height: 70vh;
        }
      `}</style>
    </div>
  );
}