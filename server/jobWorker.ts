import { spawn } from "child_process";
import path from "path";
import fs from "fs";
import { storage, type Report } from "./storage";
import type { Job } from "@shared/schema";
import { randomUUID } from "crypto";
import { db } from "./db";
import { sql } from "drizzle-orm";

const MAX_PARALLEL_JOBS = 2;
const POLL_INTERVAL_MS = 5000;
const DB_RETRY_INTERVAL_MS = 10000;
const MAX_DB_RETRIES = 30;

let runningJobs = 0;
let isRunning = false;
let dbConnected = false;

async function processPythonScript(
  scriptPath: string,
  inputPath: string,
  outputDir: string
): Promise<{ stdout: string; stderr: string; code: number }> {
  return new Promise((resolve, reject) => {
    const scriptFullPath = path.isAbsolute(scriptPath)
      ? scriptPath
      : path.resolve(process.cwd(), scriptPath);
    const inputFullPath = path.isAbsolute(inputPath)
      ? inputPath
      : path.resolve(process.cwd(), inputPath);

    console.log(`[JobWorker] Running: ${scriptFullPath} ${inputFullPath} ${outputDir}`);

    if (!fs.existsSync(scriptFullPath)) {
      return reject(new Error(`Python script not found: ${scriptFullPath}`));
    }
    if (!fs.existsSync(inputFullPath)) {
      return reject(new Error(`Input path not found: ${inputFullPath}`));
    }

    fs.mkdirSync(outputDir, { recursive: true });

    const child = spawn("python", [scriptFullPath, inputFullPath, outputDir], {
      windowsHide: true,
      cwd: process.cwd(),
    });

    let stdout = "";
    let stderr = "";

    child.stdout.on("data", (chunk) => {
      stdout += chunk.toString();
    });
    child.stderr.on("data", (chunk) => {
      stderr += chunk.toString();
    });

    child.on("error", (err) => reject(err));

    child.on("close", (code) => {
      if (code === 0) {
        resolve({ stdout, stderr, code: code ?? 0 });
      } else {
        reject(new Error(`Python exited with code ${code}\n${stderr}`));
      }
    });
  });
}

async function processJob(job: Job): Promise<void> {
  const startTime = Date.now();
  console.log(`[JobWorker] Starting job ${job.jobId}`);

  try {
    await storage.updateJobStatus(job.jobId, "processing");
    await storage.addJobLog(job.jobId, "Job started processing");

    const inputPath = job.inputPath;
    const outputDir = job.outputPath || path.join(process.cwd(), "jobs_output", job.jobId);

    fs.mkdirSync(outputDir, { recursive: true });

    let scriptPath = "";
    const uploadType = path.dirname(inputPath).split(path.sep).pop();

    if (uploadType === "single-image" || inputPath.match(/\.(jpg|jpeg|png|webp)$/i)) {
      scriptPath = path.join(process.cwd(), "python_codes", "single.py");
    } else if (uploadType === "multiple-images") {
      scriptPath = path.join(process.cwd(), "python_codes", "multii.py");
    } else if (uploadType === "video" || inputPath.match(/\.(mp4|webm|mov)$/i)) {
      scriptPath = path.join(process.cwd(), "python_codes", "video.py");
    } else {
      scriptPath = path.join(process.cwd(), "python_codes", "single.py");
    }

    await storage.addJobLog(job.jobId, `Running script: ${path.basename(scriptPath)}`);
    
    const result = await processPythonScript(scriptPath, inputPath, outputDir);
    
    await storage.addJobLog(job.jobId, `Script completed. stdout: ${result.stdout.slice(0, 500)}`);
    
    if (result.stderr) {
      await storage.addJobLog(job.jobId, `stderr: ${result.stderr.slice(0, 500)}`);
    }

    // Now generate the PDF report using the segmentation output
    await storage.addJobLog(job.jobId, "Starting PDF report generation...");
    console.log(`[JobWorker] Starting PDF generation for job ${job.jobId}`);

    // Determine which scripts to run based on upload type
    const reportScripts = [
      { script: "1_rack_match.py", input: "rack" },
      { script: "2_switch_match.py", input: "switch" },
      { script: "3_patchpanel_match.py", input: "patch_panel" },
      { script: "4_1_conneted_port_match.py", input: "connected_port" },
      { script: "5_cable_match.py", input: "cables" },
    ];

    const resultsDir = path.join(outputDir, "Results");
    fs.mkdirSync(resultsDir, { recursive: true });

    try {
      for (const reportScript of reportScripts) {
        const segmentedInputDir = path.join(outputDir, reportScript.input);
        if (fs.existsSync(segmentedInputDir)) {
          const scriptPath = path.join(process.cwd(), "python_codes", reportScript.script);
          await storage.addJobLog(job.jobId, `Running report script: ${reportScript.script}`);
          
          const reportResult = await processPythonScript(scriptPath, segmentedInputDir, resultsDir);
          await storage.addJobLog(job.jobId, `${reportScript.script} completed`);
        }
      }

      // Run merge script to generate final PDF
      const mergeScriptPath = path.join(process.cwd(), "python_codes", "6_merge_result.py");
      await storage.addJobLog(job.jobId, "Running merge script to generate final PDF...");
      
      const mergeResult = await processPythonScript(mergeScriptPath, resultsDir, resultsDir);
      await storage.addJobLog(job.jobId, "Merge script completed");

      // Verify PDF was created
      const pdfPath = path.join(resultsDir, "Merged_Result.pdf");
      if (!fs.existsSync(pdfPath)) {
        throw new Error("PDF file was not created after merge script");
      }

      await storage.updateJobStatus(job.jobId, "done");
      const duration = (Date.now() - startTime) / 1000;
      await storage.addJobLog(job.jobId, `Job completed successfully with PDF in ${duration.toFixed(2)}s`);
      console.log(`[JobWorker] Job ${job.jobId} completed with PDF in ${duration.toFixed(2)}s`);
    } catch (reportError: any) {
      await storage.addJobLog(job.jobId, `Report generation failed: ${reportError.message}`);
      throw new Error(`Report generation failed: ${reportError.message}`);
    }

  } catch (error: any) {
    console.error(`[JobWorker] Job ${job.jobId} failed:`, error);
    await storage.updateJobStatus(job.jobId, "failed", error.message || "Unknown error");
    await storage.addJobLog(job.jobId, `Job failed: ${error.message}`);
  }
}

async function pollAndProcessJobs(): Promise<void> {
  if (runningJobs >= MAX_PARALLEL_JOBS) {
    return;
  }

  const availableSlots = MAX_PARALLEL_JOBS - runningJobs;
  const waitingJobs = await storage.getWaitingJobs(availableSlots);

  for (const job of waitingJobs) {
    if (runningJobs >= MAX_PARALLEL_JOBS) break;

    runningJobs++;
    
    processJob(job)
      .catch((err) => {
        console.error(`[JobWorker] Unexpected error processing job ${job.jobId}:`, err);
      })
      .finally(() => {
        runningJobs--;
      });
  }
}

async function checkDatabaseConnection(): Promise<boolean> {
  try {
    await db.execute(sql`SELECT 1`);
    return true;
  } catch (error) {
    return false;
  }
}

export function startJobWorker(): void {
  if (isRunning) {
    console.log("[JobWorker] Already running");
    return;
  }

  isRunning = true;
  console.log(`[JobWorker] Starting with ${MAX_PARALLEL_JOBS} parallel workers`);

  const poll = async () => {
    if (!isRunning) return;
    
    if (!dbConnected) {
      const connected = await checkDatabaseConnection();
      if (!connected) {
        console.log("[JobWorker] Waiting for database connection...");
        setTimeout(poll, DB_RETRY_INTERVAL_MS);
        return;
      }
      dbConnected = true;
      console.log("[JobWorker] Database connection established, starting job processing");
    }
    
    try {
      await pollAndProcessJobs();
      setTimeout(poll, POLL_INTERVAL_MS);
    } catch (error: any) {
      const isDbError = error.code === 'ECONNREFUSED' || 
                        error.code === 'ENOTFOUND' ||
                        error.code === 'ETIMEDOUT' ||
                        error.code === 'PROTOCOL_CONNECTION_LOST' ||
                        error.message?.includes('ECONNREFUSED') ||
                        error.message?.includes('connect') ||
                        error.message?.includes('Connection');
      
      if (isDbError) {
        dbConnected = false;
        console.log("[JobWorker] Database connection error, will retry in", DB_RETRY_INTERVAL_MS / 1000, "seconds...");
        setTimeout(poll, DB_RETRY_INTERVAL_MS);
      } else {
        console.error("[JobWorker] Poll error:", error);
        setTimeout(poll, DB_RETRY_INTERVAL_MS);
      }
    }
  };

  poll();
}

export function stopJobWorker(): void {
  isRunning = false;
  console.log("[JobWorker] Stopped");
}

export function getWorkerStatus(): { running: boolean; activeJobs: number; maxJobs: number } {
  return {
    running: isRunning,
    activeJobs: runningJobs,
    maxJobs: MAX_PARALLEL_JOBS,
  };
}
