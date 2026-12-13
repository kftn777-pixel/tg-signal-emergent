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

if (!fs.existsSync(path.join(fe, "node_modules", ".bin", "craco"))) run("npm install --legacy-peer-deps --no-audit --no-fund");
// react-scripts' webpack chain needs ajv 8 hoisted; the lockfile resolves an older one
run("npm install --no-save --legacy-peer-deps --no-audit --no-fund ajv@8.20.0");
run("npx craco build");

const out = path.join(root, "dist");
fs.rmSync(out, { recursive: true, force: true });
fs.cpSync(path.join(fe, "build"), out, { recursive: true });
console.log("Built site copied to dist/");
