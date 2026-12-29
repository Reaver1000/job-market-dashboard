// Build data/dashboard_feed.json: fresh aggregate views for the dashboard page,
// computed from the day's fresh snapshot with the exact aggregate logic in web/app.js.
// The raw fresh rows stay private (7-day gate); only aggregates are published here.
// Usage: node write_dashboard_feed.mjs
import fs from "node:fs";
import path from "node:path";

const root = process.cwd();
const dataDir = path.join(root, "data");
const snaps = fs.readdirSync(dataDir).filter(f => /^jobs_snapshot_\d{4}-\d{2}-\d{2}\.csv$/.test(f)).sort();
if (!snaps.length) throw new Error("no dated snapshots in data/");
const snapFile = snaps[snaps.length - 1];
const snapDate = snapFile.match(/(\d{4}-\d{2}-\d{2})/)[1];
const csvText = fs.readFileSync(path.join(dataDir, snapFile), "utf8");

const appSrc = fs.readFileSync(path.join(root, "web", "app.js"), "utf8");
const marker = "// ---------------- browser bootstrap ----------------";
if (!appSrc.includes(marker)) throw new Error("browser bootstrap marker missing in web/app.js");
const pureSrc = appSrc.split(marker)[0];
const pure = new Function(pureSrc + "\nreturn { parseCSV, derive, aggregate, countBy };")();

const rows = pure.derive(pure.parseCSV(csvText));
const sourcesAll = pure.countBy(rows, "source");
const defaultSources = sourcesAll.slice(0, 10).map(e => e[0]);
const defaultRows = rows.filter(r => defaultSources.includes(r.source));
const windows = {};
for (const [key, w] of [["7", 7], ["30", 30], ["90", 90], ["all", 0]]) {
  windows[key] = pure.aggregate(defaultRows, w, snapDate);
}

let publicSnapshot = null;
try {
  const latestRows = pure.parseCSV(fs.readFileSync(path.join(dataDir, "latest.csv"), "utf8"));
  publicSnapshot = latestRows.reduce((m, r) => r.posted && r.posted > m ? r.posted : m, "") || null;
} catch (e) { publicSnapshot = null; }

const feed = {
  snapshot_date: snapDate,
  public_snapshot_date: publicSnapshot,
  generated_at: new Date().toISOString(),
  total_rows: rows.length,
  default_sources: defaultSources,
  sources_all: sourcesAll,
  windows,
};
fs.writeFileSync(path.join(dataDir, "dashboard_feed.json"), JSON.stringify(feed));
console.log("wrote data/dashboard_feed.json", "snapshot", snapDate, "public latest", publicSnapshot, "rows", rows.length, "sources", sourcesAll.length);
