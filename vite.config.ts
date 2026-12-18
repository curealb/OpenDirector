import { webNotices } from "./apps/web/webNotices";
import { readFileSync } from "node:fs";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";
import { build as esbuild } from "esbuild";

const REPO_ROOT = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.join(REPO_ROOT, "apps", "web");

const MOTION_THREE_ASSET_PATH = "assets/motion-templates/three.min.js";
const MOTION_THREE_LICENSE_PATH = "assets/motion-templates/LICENSE";
let cachedThreeBundle: Promise<Uint8Array> | null = null;

function readMotionThreeLicense(): Buffer {
  const bytes = readFileSync(new URL("./node_modules/three/LICENSE", import.meta.url));
  if (bytes.byteLength === 0) {
    throw new Error("Upstream Three.js LICENSE file is empty");
  }
  return bytes;
}

function buildMotionThreeBundle(): Promise<Uint8Array> {
  if (!cachedThreeBundle) {
    cachedThreeBundle = esbuild({
      entryPoints: ["three"],
      bundle: true,
      minify: true,
      format: "iife",
      globalName: "THREE",
      platform: "browser",
      target: "es2020",
      banner: { js: "/*! For license information please see LICENSE */" },
      legalComments: "inline",
      write: false,
    }).then((result) => {
      const file = result.outputFiles?.[0];
      if (!file) throw new Error("Failed to bundle Three.js for Motion Studio templates");
      return file.contents;
    });
  }
  return cachedThreeBundle;
}

function motionThreeBundlePlugin(): Plugin {
  const serveBundle = (
    req: { url?: string },
    res: { statusCode: number; setHeader: (k: string, v: string) => void; end: (b: Buffer) => void },
    next: (err?: unknown) => void,
  ) => {
    const pathname = (req.url ?? "").split("?", 1)[0];
    if (pathname.startsWith("/fonts/")) {
      res.setHeader("Access-Control-Allow-Origin", "*");
      next();
      return;
    }
    if (pathname === `/${MOTION_THREE_LICENSE_PATH}`) {
      try {
        const licenseBytes = readMotionThreeLicense();
        res.statusCode = 200;
        res.setHeader("Content-Type", "text/plain; charset=utf-8");
        res.setHeader("Cache-Control", "public, max-age=3600");
        res.end(licenseBytes);
      } catch (err) {
        next(err);
      }
      return;
    }
    if (pathname !== `/${MOTION_THREE_ASSET_PATH}`) {
      next();
      return;
    }
    buildMotionThreeBundle()
      .then((bytes) => {
        res.statusCode = 200;
        res.setHeader("Content-Type", "application/javascript; charset=utf-8");
        res.setHeader("Cache-Control", "public, max-age=3600");
        res.end(Buffer.from(bytes));
      })
      .catch(next);
  };

  return {
    name: "opendirector-motion-three-bundle",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (req.url && (req.url.startsWith("/tests/") || req.url.startsWith("/node_modules/.vite/"))) {
          const [pathname, query = ""] = req.url.split("?", 2);
          const abs = path.resolve(REPO_ROOT, pathname.slice(1));
          if (pathname.startsWith("/tests/") && pathname.endsWith(".html") && abs.startsWith(path.join(REPO_ROOT, "tests") + path.sep)) {
            readFile(abs, "utf8")
              .then((raw) => server.transformIndexHtml(req.url ?? pathname, raw))
              .then((html) => {
                res.statusCode = 200;
                res.setHeader("Content-Type", "text/html; charset=utf-8");
                res.end(html);
              })
              .catch((err) => {
                if (err && (err as NodeJS.ErrnoException).code === "ENOENT") {
                  res.statusCode = 404;
                  res.setHeader("Content-Type", "text/plain; charset=utf-8");
                  res.end("Not Found");
                  return;
                }
                next(err);
              });
            return;
          }
          const posixAbs = abs.replaceAll("\\", "/");
          req.url = `/@fs/${posixAbs.replace(/^\/+/, "")}${query ? `?${query}` : ""}`;
        }
        next();
      });
      server.middlewares.use(serveBundle);
    },
    configurePreviewServer(server) {
      server.middlewares.use(serveBundle);
    },
    async generateBundle() {
      const [bytes, licenseBytes] = await Promise.all([
        buildMotionThreeBundle(),
        Promise.resolve(readMotionThreeLicense()),
      ]);
      this.emitFile({
        type: "asset",
        fileName: MOTION_THREE_ASSET_PATH,
        source: bytes,
      });
      this.emitFile({
        type: "asset",
        fileName: MOTION_THREE_LICENSE_PATH,
        source: licenseBytes,
      });
    },
  };
}

// The local API serves projects, model settings and generation tasks.
const api: Record<string, ProxyOptions> = {
  "/api": {
    target: process.env.OPENDIRECTOR_API_URL ?? "http://127.0.0.1:8000",
    changeOrigin: true,
    configure(proxy) {
      proxy.on("proxyReq", (upstream, _request, response) => {
        // Forward browser cancellation too: transient SAM previews should stop
        // inference when their editor closes, including behind the dev proxy.
        response.on("close", () => {
          if (!response.writableEnded) upstream.destroy();
        });
      });
    },
  },
};

// Machine-local toolchains and project data are not frontend source files.
const ignoredDirectories = [
  "**/.cache/**",
  "**/.toolchain/**",
  "**/.venv/**",
  "**/projects/**",
  "**/.opendirector/**",
];

export default defineConfig({
  root: WEB_ROOT,
  publicDir: "public",
  plugins: [webNotices(REPO_ROOT), react(), motionThreeBundlePlugin()],
  build: {
    outDir: path.join(REPO_ROOT, "dist"),
    emptyOutDir: true,
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    fs: { allow: [REPO_ROOT] },
    proxy: api,
    watch: { ignored: ignoredDirectories },
  },
  preview: { host: "127.0.0.1", proxy: api },
});
