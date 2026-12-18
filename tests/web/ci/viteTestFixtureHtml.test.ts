import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import type { IncomingMessage, ServerResponse } from "node:http";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");

function dispatch(
  middlewares: { handle: (req: IncomingMessage, res: ServerResponse, next: (err?: unknown) => void) => void },
  url: string,
): Promise<{ statusCode: number; headers: Record<string, string>; body: string; error?: unknown }> {
  return new Promise((resolve) => {
    const req = Object.assign(new EventEmitter(), {
      url,
      originalUrl: url,
      method: "GET",
      headers: { accept: "text/html", host: "127.0.0.1:5173" },
    });
    const headers: Record<string, string> = {};
    let body = "";
    let settled = false;
    const finish = (error?: unknown) => {
      if (settled) return;
      settled = true;
      resolve({ statusCode: res.statusCode, headers, body, error });
    };
    const res = Object.assign(new EventEmitter(), {
      statusCode: 200,
      writableEnded: false,
      setHeader(name: string, value: string | string[]) {
        headers[name.toLowerCase()] = Array.isArray(value) ? value.join(", ") : String(value);
      },
      getHeader(name: string) {
        return headers[name.toLowerCase()];
      },
      writeHead(code: number, extra?: Record<string, string>) {
        res.statusCode = code;
        if (extra) {
          for (const [k, v] of Object.entries(extra)) res.setHeader(k, v);
        }
        return res;
      },
      write(chunk: string | Buffer) {
        body += chunk.toString();
        return true;
      },
      end(chunk?: string | Buffer) {
        if (chunk !== undefined) body += chunk.toString();
        res.writableEnded = true;
        finish();
        return res;
      },
    });
    middlewares.handle(req as unknown as IncomingMessage, res as unknown as ServerResponse, (err) => finish(err));
  });
}

test("Vite dev server serves existing test fixture HTML with React preamble and returns 404 when missing", async () => {
  const server = await createServer({
    configFile: path.join(REPO_ROOT, "vite.config.ts"),
    server: { middlewareMode: true, watch: null },
    appType: "spa",
    logLevel: "silent",
  });
  try {
    const existing = await dispatch(server.middlewares, "/tests/browser/assistant_activity.html");
    assert.equal(existing.error, undefined);
    assert.equal(existing.statusCode, 200);
    assert.match(existing.headers["content-type"] ?? "", /text\/html/);
    assert.match(existing.body, /@react-refresh/);
    assert.match(existing.body, /assistant_activity_fixture\.tsx/);

    const missing = await dispatch(server.middlewares, "/tests/browser/nonexistent-fixture.html");
    assert.equal(missing.error, undefined);
    assert.equal(missing.statusCode, 404);
    assert.equal(missing.body, "Not Found");
  } finally {
    await server.close();
  }
});
