const { build } = require("esbuild");
const { copyFile, mkdir } = require("node:fs/promises");

async function compile() {
  await mkdir("dist", { recursive: true });
  await Promise.all([
    build({ entryPoints: { main: "desktop-main.ts", preload: "desktop-preload.ts", "overlay-preload": "overlay-preload.ts" }, bundle: true,
      platform: "node", format: "cjs", outdir: "dist", outExtension: { ".js": ".cjs" }, external: ["electron"] }),
    build({ entryPoints: { renderer: "desktop-renderer.tsx", overlay: "overlay.tsx" }, bundle: true, platform: "browser",
      outdir: "dist", jsx: "automatic", minify: true }),
    copyFile("desktop-index.html", "dist/index.html"),
    copyFile("overlay-index.html", "dist/overlay.html"),
    copyFile("summoners-rift-minimap.png", "dist/summoners-rift-minimap.png"),
    copyFile("draft/data.json.gz", "dist/draft-data.json.gz"),
  ]);
}

compile().catch(error => { process.stderr.write(error.message + "\n"); process.exitCode = 1; });
