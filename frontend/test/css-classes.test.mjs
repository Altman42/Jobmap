/**
 * Catches the most common styling bug in a project with no component-level
 * CSS: a class used in JSX that no longer has a rule (renamed on one side
 * only). That produces an unstyled element rather than an error, so nothing
 * fails until someone looks at the page -- and this project can't currently
 * run a browser in CI.
 *
 * Dynamic classes (`conf-${confidence}`) can't be resolved statically, so
 * known dynamic prefixes are allow-listed explicitly rather than the check
 * being loosened.
 */
import { readFileSync, readdirSync } from "fs";
import { fileURLToPath } from "url";
import { dirname, join } from "path";

const testDir = dirname(fileURLToPath(import.meta.url));
const srcDir = join(testDir, "..", "src");

// Every test file must be wired into `npm test`, which is what CI runs.
//
// Caught for real: the health-indicator tests existed and passed when run by
// hand, but were not in the npm script -- so CI would have gone green while
// never executing them. A test nobody runs is worse than no test, because it
// looks like coverage. The script lists files explicitly rather than using a
// shell glob so it works on Windows, which is exactly why it's easy to forget
// one -- hence this check.
{
  const script = JSON.parse(
    readFileSync(join(testDir, "..", "package.json"), "utf8")
  ).scripts.test;
  for (const file of readdirSync(testDir).filter((f) => f.endsWith(".test.mjs"))) {
    if (!script.includes(file)) {
      console.error(`FAIL: ${file} is never run by \`npm test\`, so CI skips it`);
      process.exitCode = 1;
    }
  }
}

// Class names built at runtime from data, e.g. `conf-${selected.confidence}`.
// Every concrete value is asserted below, so this isn't a blanket escape.
const DYNAMIC_PREFIXES = ["conf-", "timeline-"];
const DYNAMIC_CONCRETE = [
  "conf-high", "conf-medium", "conf-low",
  "timeline-up", "timeline-down", "timeline-flat",
];

const jsxFiles = readdirSync(srcDir).filter((f) => f.endsWith(".jsx"));

const used = new Set();
for (const file of jsxFiles) {
  const s = readFileSync(join(srcDir, file), "utf8");

  // className="a b c"
  for (const m of s.matchAll(/className="([^"{}]+)"/g)) {
    m[1].split(/\s+/).forEach((c) => c && used.add(c));
  }

  // className={`a b ${cond ? "c" : "d"}`} -- take the literal chunks, plus
  // the strings inside interpolations.
  //
  // Only the *result* branches of a ternary count. Scanning the whole
  // interpolation also picks up the comparison operand
  // (`kind === "hiring" ? ...`), which is a data value, not a class -- that
  // produced a false failure on `.hiring` the first time this ran.
  for (const m of s.matchAll(/className=\{`([^`]*)`\}/g)) {
    const body = m[1];
    for (const interp of body.matchAll(/\$\{([^}]*)\}/g)) {
      const expr = interp[1];
      const q = expr.indexOf("?");
      const branches = q === -1 ? expr : expr.slice(q + 1);
      for (const lit of branches.matchAll(/"([^"]*)"/g)) {
        lit[1].split(/\s+/).forEach((c) => c && used.add(c));
      }
    }
    body.replace(/\$\{[^}]*\}/g, " ").split(/\s+/).forEach((c) => c && used.add(c));
  }
}

const css = readFileSync(join(srcDir, "styles.css"), "utf8");
const defined = new Set([...css.matchAll(/\.([a-zA-Z][\w-]*)/g)].map((m) => m[1]));

const isDynamic = (c) => DYNAMIC_PREFIXES.some((p) => c === p || c.startsWith(p));
const missing = [...used].filter((c) => !defined.has(c) && !isDynamic(c)).sort();

let failed = 0;

if (missing.length) {
  console.log("FAIL  used in JSX but never styled:");
  missing.forEach((c) => console.log(`        .${c}`));
  failed = 1;
} else {
  console.log(`OK    every one of ${used.size} JSX classes has a CSS rule`);
}

// The dynamic ones can't be checked by usage, so assert each concrete value
// a component can actually produce is styled.
const missingDynamic = DYNAMIC_CONCRETE.filter((c) => !defined.has(c));
if (missingDynamic.length) {
  console.log("FAIL  dynamic class values with no rule:", missingDynamic.join(", "));
  failed = 1;
} else {
  console.log(`OK    all ${DYNAMIC_CONCRETE.length} dynamic class values styled`);
}

// Design tokens must resolve -- a typo'd var() silently renders transparent.
const varsDefined = new Set([...css.matchAll(/^\s*(--[\w-]+):/gm)].map((m) => m[1]));
const varsUsed = new Set([...css.matchAll(/var\((--[\w-]+)/g)].map((m) => m[1]));
const missingVars = [...varsUsed].filter((v) => !varsDefined.has(v)).sort();
if (missingVars.length) {
  console.log("FAIL  var() referencing undefined tokens:", missingVars.join(", "));
  failed = 1;
} else {
  console.log(`OK    all ${varsUsed.size} CSS variables resolve`);
}

process.exit(failed);
