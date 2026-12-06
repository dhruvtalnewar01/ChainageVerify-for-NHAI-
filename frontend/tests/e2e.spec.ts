import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const SCREENSHOT_DIR = process.env.E2E_SCREENSHOT_DIR
  ? path.resolve(process.env.E2E_SCREENSHOT_DIR)
  : path.resolve(__dirname, "..", "test-results", "screenshots");

const REPO_ROOT = path.resolve(__dirname, "..", "..");
const PYTHON_EXE =
  process.platform === "win32"
    ? path.join(REPO_ROOT, "backend", ".venv", "Scripts", "python.exe")
    : path.join(REPO_ROOT, "backend", ".venv", "bin", "python");
const FIXTURE_SCRIPT = path.join(__dirname, "create_dpr_fixture.py");

interface ErrorTracker {
  consoleErrors: string[];
  pageErrors: string[];
  failedApiResponses: string[];
}

function attachErrorListeners(page: Page): ErrorTracker {
  const tracker: ErrorTracker = {
    consoleErrors: [],
    pageErrors: [],
    failedApiResponses: [],
  };
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      tracker.consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    tracker.pageErrors.push(err.message);
  });
  page.on("response", (res) => {
    if (res.status() >= 400 && !res.url().includes("favicon.ico")) {
      tracker.failedApiResponses.push(`${res.status()} ${res.url()}`);
    }
  });
  return tracker;
}

function assertNoErrors(tracker: ErrorTracker, label: string): void {
  expect(tracker.consoleErrors, `${label} console errors`).toEqual([]);
  expect(tracker.pageErrors, `${label} uncaught page errors`).toEqual([]);
  expect(tracker.failedApiResponses, `${label} failed HTTP responses`).toEqual([]);
}

async function assertNoHorizontalOverflow(page: Page, label: string): Promise<void> {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(
    dims.scrollWidth,
    `${label} horizontal overflow: scrollWidth=${dims.scrollWidth} innerWidth=${dims.innerWidth}`
  ).toBeLessThanOrEqual(dims.innerWidth);
}

async function assertTypographyScale(page: Page, label: string): Promise<void> {
  const typo = await page.evaluate(() => {
    const bodyStyle = window.getComputedStyle(document.body);
    const h1El = document.querySelector("h1");
    const h1Style = h1El ? window.getComputedStyle(h1El) : null;
    return {
      bodyFontSize: Number.parseFloat(bodyStyle.fontSize),
      h1Exists: Boolean(h1El),
      h1FontSize: h1Style ? Number.parseFloat(h1Style.fontSize) : 0,
      h1FontWeight: h1Style ? Number.parseFloat(h1Style.fontWeight) : 0,
    };
  });
  expect(typo.bodyFontSize, `${label} body fontSize`).toBeGreaterThanOrEqual(16);
  expect(typo.h1Exists, `${label} h1 exists`).toBe(true);
  expect(typo.h1FontSize, `${label} h1 fontSize`).toBeGreaterThanOrEqual(40);
  expect(typo.h1FontWeight, `${label} h1 fontWeight`).toBeGreaterThanOrEqual(700);
}

async function capturePng(page: Page, fileName: string, fullPage = true): Promise<void> {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  const targetPath = path.join(SCREENSHOT_DIR, fileName);
  const cdp = await page.context().newCDPSession(page);
  try {
    const { data } = await cdp.send("Page.captureScreenshot", {
      format: "png",
      captureBeyondViewport: fullPage,
    });
    fs.writeFileSync(targetPath, Buffer.from(data, "base64"));
  } finally {
    await cdp.detach().catch(() => undefined);
  }
}

test.describe.serial("ChainageVerify End-to-End Verification", () => {
  let tempFixtureDir = "";
  let createdProjectId = "";

  test.beforeAll(() => {
    const tempBase = fs.mkdtempSync(path.join(os.tmpdir(), "chainageverify-e2e-"));
    tempFixtureDir = path.join(tempBase, "nh48_dpr_fixture");
    execFileSync(PYTHON_EXE, [FIXTURE_SCRIPT, tempFixtureDir], {
      stdio: "pipe",
    });
  });

  test.afterAll(() => {
    if (tempFixtureDir) {
      const tempBase = path.dirname(tempFixtureDir);
      fs.rmSync(tempBase, { recursive: true, force: true });
    }
  });

  test("1 & 2. Empty workspace root '/', typography, and responsive overflow", async ({
    page,
  }) => {
    const tracker = attachErrorListeners(page);

    await page.setViewportSize({ width: 1440, height: 900 });
    const resp = await page.goto("/", { waitUntil: "load" });
    expect(resp?.status()).toBe(200);

    await expect(page.locator("h1")).toContainText("DPR Engineering Verification");
    await expect(page.locator("#project-name-input")).toBeVisible();
    await expect(page.locator("#directory-path-input")).toBeVisible();
    await expect(page.getByTestId("projects-empty-state")).toBeVisible();
    await expect(page.getByTestId("projects-table")).toHaveCount(0);
    await expect(page.getByTestId("health-status-strip")).toHaveCount(0);
    await expect(page.getByAltText("ChainageVerify")).toBeVisible();
    const homeBodyText = await page.locator("body").innerText();
    expect(homeBodyText).not.toMatch(
      /SQLite:\s*Connected|Extraction Key|gpt-|Neuro-Symbolic/i
    );

    await assertTypographyScale(page, "Root / desktop");
    await assertNoHorizontalOverflow(page, "Root / desktop");
    await capturePng(page, "01_home_empty_desktop.png");

    await page.setViewportSize({ width: 390, height: 844 });
    await assertNoHorizontalOverflow(page, "Root / mobile");
    await capturePng(page, "01_home_empty_mobile.png");

    assertNoErrors(tracker, "Root /");
  });

  test("3. Full E2E: Ingest -> Audit SSE -> Workbench -> EvidenceDrawer -> Officer Sign-off -> Export", async ({
    page,
  }) => {
    test.setTimeout(480_000);
    const tracker = attachErrorListeners(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/", { waitUntil: "load" });

    // Ingest temporary multi-file DPR fixture
    await page.locator("#project-name-input").fill("NH-48 Surat Bharuch E2E DPR");
    await page.locator("#directory-path-input").fill(tempFixtureDir);
    await page.locator("#irc-standard-select").selectOption("AUTO");

    const ingestPromise = page.waitForResponse(
      (r) =>
        r.url().includes("/api/v1/projects/ingest-local") &&
        r.request().method() === "POST"
    );
    await page.getByRole("button", { name: /Ingest DPR Package/i }).click();
    const ingestResp = await ingestPromise;
    expect(ingestResp.status()).toBe(201);

    await page.waitForURL(/\/projects\/[^/]+$/);
    const currentUrl = new URL(page.url());
    createdProjectId = decodeURIComponent(
      currentUrl.pathname.replace(/^\/projects\//, "")
    );
    expect(createdProjectId.length).toBeGreaterThan(0);

    await expect(page.getByTestId("pre-audit-empty-state")).toBeVisible();
    await assertTypographyScale(page, "Workbench pre-audit desktop");
    await assertNoHorizontalOverflow(page, "Workbench pre-audit desktop");
    await capturePng(page, "02_workbench_preaudit_desktop.png");

    // Trigger audit & track SSE completion
    const ssePromise = page.waitForResponse(
      (r) => r.url().includes("/api/v1/audits/") && r.url().includes("/stream")
    );
    await page.getByRole("button", { name: /Run Verification Audit/i }).click();
    const sseResp = await ssePromise;
    expect(sseResp.status()).toBe(200);

    // Wait for findings table to populate once audit completes
    await expect(page.getByTestId("findings-table")).toBeVisible({
      timeout: 90_000,
    });
    await expect(page.getByTestId("officer-review-tally")).toBeVisible();

    const rowCount = await page
      .locator('[data-testid="findings-table"] tbody tr')
      .count();
    expect(rowCount).toBeGreaterThanOrEqual(5);

    // Confirm findings cover multiple suites including Geometry, Reconciliation, Pavement, BOQ
    const tableText = await page.getByTestId("findings-table").innerText();
    expect(tableText).toContain("Chainage");
    expect(tableText).toContain("Geometry");
    expect(tableText).toContain("Reconciliation");
    expect(tableText).toContain("Pavement");
    expect(tableText).toContain("BOQ");

    await assertTypographyScale(page, "Workbench populated desktop");
    await assertNoHorizontalOverflow(page, "Workbench populated desktop");
    await capturePng(page, "03_workbench_populated_desktop.png");

    // Open a PDF-backed finding (REC-003 or PAV-001) to verify PNG evidence crop
    const pdfFindingRow = page.getByTestId("finding-row-REC-003").first();
    await pdfFindingRow.click();
    await expect(page.getByTestId("evidence-drawer")).toBeVisible();
    const cropImg = page
      .getByTestId("evidence-drawer")
      .locator("img[alt*='Cropped PDF source page']");
    await expect(cropImg).toBeVisible();
    await expect
      .poll(
        async () =>
          cropImg.evaluate(
            (el: HTMLImageElement) => el.complete && el.naturalWidth > 0
          ),
        { timeout: 15_000 }
      )
      .toBe(true);
    await capturePng(page, "04_drawer_pdf_desktop.png", false);

    // Close drawer and open BOQ-001 to verify Excel grid + persist officer sign-off
    await page.getByRole("button", { name: "Close evidence drawer" }).click();
    await expect(page.getByTestId("evidence-drawer")).toHaveCount(0);

    const boqRow = page.getByTestId("finding-row-BOQ-001").first();
    await boqRow.click();
    await expect(page.getByTestId("evidence-drawer")).toBeVisible();
    await expect(page.getByTestId("excel-context-table")).toBeVisible();
    await page.getByTestId("excel-context-table").scrollIntoViewIfNeeded();
    await capturePng(page, "04_drawer_excel_grid_desktop.png", false);

    await page.getByTestId("disposition-btn-ACCEPTED").click();
    await page.locator("#officer-name-input").fill("R. Deshmukh (CE NHAI)");
    await page
      .locator("#officer-remark-input")
      .fill("Confirmed stale cached amount in Bill-01 F2 against formula D2*E2.");

    const reviewPromise = page.waitForResponse(
      (r) =>
        r.url().includes("/review") && r.request().method() === "PATCH"
    );
    await page.getByTestId("save-disposition-btn").click();
    const reviewResp = await reviewPromise;
    expect(reviewResp.status()).toBe(200);

    await expect(page.getByTestId("drawer-review-banner")).toContainText(
      "Officer Reviewed: ACCEPTED"
    );
    await capturePng(page, "04_drawer_excel_desktop.png", false);

    // Reload page and verify ACCEPTED disposition persists from SQLite
    await page.reload({ waitUntil: "load" });
    await expect(page.getByTestId("findings-table")).toBeVisible();
    await expect(page.getByTestId("finding-row-BOQ-001").first()).toContainText(
      "ACCEPTED"
    );
    await expect(page.getByTestId("officer-review-tally")).toContainText("1");

    await page.getByTestId("finding-row-BOQ-001").first().click();
    await expect(page.getByTestId("drawer-review-banner")).toContainText(
      "Officer Reviewed: ACCEPTED"
    );
    await expect(page.getByTestId("drawer-review-banner")).toContainText(
      "R. Deshmukh (CE NHAI)"
    );

    // Open contextual Scrutiny Assistant from EvidenceDrawer & test OpenAI chat
    await page.getByTestId("drawer-ask-assistant-btn").click();
    await expect(page.getByTestId("verification-assistant-drawer")).toBeVisible();
    await expect(page.getByTestId("verification-assistant-drawer")).toContainText(
      "BOQ-001"
    );
    await page
      .locator("#assistant-chat-input")
      .fill("Why is BOQ-001 flagged and what should the officer verify?");
    const chatPromise = page.waitForResponse(
      (r) =>
        r.url().includes("/api/v1/chat") && r.request().method() === "POST",
      { timeout: 60_000 }
    );
    await page.getByTestId("send-assistant-btn").click();
    const chatResp = await chatPromise;
    expect(chatResp.status()).toBe(200);
    const assistantDrawerText = await page
      .getByTestId("verification-assistant-drawer")
      .innerText();
    expect(assistantDrawerText).not.toMatch(/gpt-|openai|[A-Za-z]:\\/i);
    await page.getByRole("button", { name: "Close Scrutiny Assistant" }).click();
    await expect(page.getByTestId("verification-assistant-drawer")).toHaveCount(0);

    // Mobile drawer + workbench check
    await page.setViewportSize({ width: 390, height: 844 });
    await assertNoHorizontalOverflow(page, "Workbench drawer mobile");
    await capturePng(page, "04_drawer_excel_mobile.png", false);

    await page.getByRole("button", { name: "Close evidence drawer" }).click();
    await assertNoHorizontalOverflow(page, "Workbench populated mobile");
    await capturePng(page, "03_workbench_populated_mobile.png");

    // Restore desktop viewport & verify XLSX and PDF downloads
    await page.setViewportSize({ width: 1440, height: 900 });

    const xlsxDownloadPromise = page.waitForEvent("download");
    await page.getByTestId("export-xlsx-btn").click();
    const xlsxDownload = await xlsxDownloadPromise;
    const xlsxPath = await xlsxDownload.path();
    expect(xlsxPath).toBeTruthy();
    if (xlsxPath) {
      const bytes = fs.readFileSync(xlsxPath);
      expect(bytes.length).toBeGreaterThan(1000);
      expect(bytes.subarray(0, 2).toString("ascii")).toBe("PK");
    }

    const xlsxApiResp = await page.request.get(
      `${API_BASE_URL}/api/v1/projects/${encodeURIComponent(
        createdProjectId
      )}/export?format=xlsx`
    );
    expect(xlsxApiResp.status()).toBe(200);
    const xlsxBody = await xlsxApiResp.body();
    expect(xlsxBody.length).toBeGreaterThan(1000);
    expect(xlsxBody.subarray(0, 2).toString("ascii")).toBe("PK");

    const pdfDownloadPromise = page.waitForEvent("download");
    await page.getByTestId("export-pdf-btn").click();
    const pdfDownload = await pdfDownloadPromise;
    const pdfPath = await pdfDownload.path();
    expect(pdfPath).toBeTruthy();
    if (pdfPath) {
      const pdfBytes = fs.readFileSync(pdfPath);
      expect(pdfBytes.length).toBeGreaterThan(1000);
      expect(pdfBytes.subarray(0, 5).toString("ascii")).toBe("%PDF-");
    }

    const pdfApiResp = await page.request.get(
      `${API_BASE_URL}/api/v1/projects/${encodeURIComponent(
        createdProjectId
      )}/export?format=pdf`
    );
    expect(pdfApiResp.status()).toBe(200);
    const pdfBody = await pdfApiResp.body();
    expect(pdfBody.subarray(0, 5).toString("ascii")).toBe("%PDF-");

    // Capture populated Home route as well
    await page.goto("/", { waitUntil: "load" });
    await expect(page.getByTestId("projects-table")).toContainText(
      "NH-48 Surat Bharuch E2E DPR"
    );
    const homeTableText = await page.getByTestId("projects-table").innerText();
    expect(homeTableText).not.toContain(tempFixtureDir);
    expect(homeTableText).not.toMatch(/[A-Za-z]:\\|\/Users\/|\/home\//);
    await capturePng(page, "09_home_populated_desktop.png");

    assertNoErrors(tracker, "Full E2E workbench");
  });

  test("4. Corridor 3D WebGL canvas & reduced-motion / mobile 2D fallback", async ({
    browser,
    page,
  }) => {
    test.setTimeout(180_000);
    expect(createdProjectId).toBeTruthy();
    const corridorUrl = `/projects/${encodeURIComponent(createdProjectId)}/corridor`;

    // Reduced-motion context -> 2D SVG fallback
    const reducedContext = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      reducedMotion: "reduce",
    });
    const reducedPage = await reducedContext.newPage();
    const reducedTracker = attachErrorListeners(reducedPage);
    await reducedPage.goto(corridorUrl, { waitUntil: "load" });
    await expect(reducedPage.getByTestId("corridor-2d-fallback")).toBeVisible();
    await assertNoHorizontalOverflow(reducedPage, "Corridor reducedMotion desktop");
    await capturePng(reducedPage, "06_corridor_reduced_motion_desktop.png");
    assertNoErrors(reducedTracker, "Corridor reducedMotion desktop");
    await reducedContext.close();

    // Mobile 390x844 context -> 2D SVG fallback
    const mobileContext = await browser.newContext({
      viewport: { width: 390, height: 844 },
    });
    const mobilePage = await mobileContext.newPage();
    const mobileTracker = attachErrorListeners(mobilePage);
    await mobilePage.goto(corridorUrl, { waitUntil: "load" });
    await expect(mobilePage.getByTestId("corridor-2d-fallback")).toBeVisible({
      timeout: 20_000,
    });
    await assertNoHorizontalOverflow(mobilePage, "Corridor mobile fresh");
    await capturePng(mobilePage, "06_corridor_mobile.png");
    assertNoErrors(mobileTracker, "Corridor mobile fresh");
    await mobileContext.close();

    // Desktop 3D WebGL view + dynamic resize fallback
    const tracker = attachErrorListeners(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(corridorUrl, { waitUntil: "load" });

    await expect(page.locator("canvas")).toBeVisible({ timeout: 20_000 });
    await expect(page.getByTestId("selected-pin-card")).toBeVisible();
    await assertTypographyScale(page, "Corridor 3D desktop");
    await assertNoHorizontalOverflow(page, "Corridor 3D desktop");
    await capturePng(page, "05_corridor_3d_desktop.png");
    assertNoErrors(tracker, "Corridor 3D desktop");

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByTestId("corridor-2d-fallback")).toBeVisible();
    await assertNoHorizontalOverflow(page, "Corridor mobile resize");
    assertNoErrors(tracker, "Corridor mobile resize");
  });

  test("5. Manifest tiers/roles/PARSED status & Benchmarks fault-injection suite", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    expect(createdProjectId).toBeTruthy();
    const tracker = attachErrorListeners(page);

    // Manifest route
    const manifestUrl = `/projects/${encodeURIComponent(createdProjectId)}/manifest`;
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(manifestUrl, { waitUntil: "load" });

    await expect(page.getByTestId("manifest-table")).toBeVisible();
    const manifestRows = page.locator('[data-testid="manifest-table"] tbody tr');
    await expect(manifestRows).toHaveCount(9);

    const manifestText = await page.getByTestId("manifest-table").innerText();
    expect(manifestText).toContain("Tier 1");
    expect(manifestText).toContain("Tier 2");
    expect(manifestText).toContain("Tier 3");
    expect(manifestText).toContain("CURVE_REPORT");
    expect(manifestText).toContain("COST_ESTIMATE");
    expect(manifestText).toContain("ALIGNMENT_KMZ");
    expect(manifestText).toContain("PARSED");

    await assertTypographyScale(page, "Manifest desktop");
    await assertNoHorizontalOverflow(page, "Manifest desktop");
    await capturePng(page, "07_manifest_desktop.png");

    await page.setViewportSize({ width: 390, height: 844 });
    await assertNoHorizontalOverflow(page, "Manifest mobile");
    await capturePng(page, "07_manifest_mobile.png");

    // Benchmarks route
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/benchmarks", { waitUntil: "load" });

    await expect(page.getByTestId("benchmarks-empty-state")).toBeVisible();
    await assertTypographyScale(page, "Benchmarks empty desktop");
    await assertNoHorizontalOverflow(page, "Benchmarks empty desktop");
    await capturePng(page, "08_benchmarks_empty_desktop.png");

    await page.locator("#benchmark-project-select").selectOption(createdProjectId);
    const benchRunPromise = page.waitForResponse(
      (r) =>
        r.url().includes("/api/v1/benchmarks/run") &&
        r.request().method() === "POST",
      { timeout: 120_000 }
    );
    await page.getByTestId("run-benchmark-btn").click();
    const benchResp = await benchRunPromise;
    expect(benchResp.status()).toBe(202);

    await expect(page.getByTestId("benchmark-suite-table")).toBeVisible({
      timeout: 60_000,
    });
    await expect(page.getByTestId("benchmark-comparison-table")).toBeVisible();
    await expect(page.getByTestId("benchmark-history-table")).toBeVisible();
    const suiteRows = page.locator(
      '[data-testid="benchmark-suite-table"] tbody tr'
    );
    await expect(suiteRows).toHaveCount(5);

    const benchText = await page.getByTestId("benchmark-suite-table").innerText();
    expect(benchText).toContain("Suite A: Chainage");
    expect(benchText).toContain("Suite E: BOQ");
    expect(benchText).toContain("%");

    const compRows = page.locator(
      '[data-testid="benchmark-comparison-table"] tbody tr'
    );
    await expect(compRows).toHaveCount(2);
    const compText = await page
      .getByTestId("benchmark-comparison-table")
      .innerText();
    expect(compText).not.toMatch(
      /gpt-|Neuro-Symbolic|Provenance Gate|Naive Single-Prompt LLM/i
    );

    const jsonDl = page.waitForEvent("download");
    await page.getByTestId("export-benchmark-json-btn").click();
    const jsonDownload = await jsonDl;
    expect(jsonDownload.suggestedFilename()).toContain(".json");

    const csvDl = page.waitForEvent("download");
    await page.getByTestId("export-benchmark-csv-btn").click();
    const csvDownload = await csvDl;
    expect(csvDownload.suggestedFilename()).toContain(".csv");

    await assertNoHorizontalOverflow(page, "Benchmarks populated desktop");
    await capturePng(page, "08_benchmarks_populated_desktop.png");

    await page.setViewportSize({ width: 390, height: 844 });
    await assertNoHorizontalOverflow(page, "Benchmarks populated mobile");
    await capturePng(page, "08_benchmarks_populated_mobile.png");

    assertNoErrors(tracker, "Manifest and Benchmarks");
  });
});
