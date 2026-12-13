const { execSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const root = path.join(__dirname, "..");
const fe = path.join(root, "frontend");
const env = {
  ...process.env,
  CI: "false",
  REACT_APP_BACKEND_URL: process.env.REACT_APP_BACKEND_URL || "https://truthful-caring-production-2afb0cf6.up.railway.app",
};
const run = (cmd) => execSync(cmd, { cwd: fe, env, stdio: "inherit" });

const install = (extra) => {
  try {
    run(`npm install --legacy-peer-deps --no-audit --no-fund ${extra}`);
  } catch {
    run(`npm install --force --no-audit --no-fund ${extra}`);
  }
};

if (!fs.existsSync(path.join(fe, "node_modules", ".bin", "craco"))) install("");
// react-scripts' webpack chain needs ajv 8 hoisted; the lockfile resolves an older one
install("--no-save ajv@8.20.0");
run("npx craco build");

const out = path.join(root, "dist");
fs.rmSync(out, { recursive: true, force: true });
fs.cpSync(path.join(fe, "build"), out, { recursive: true });
console.log("Built site copied to dist/");
