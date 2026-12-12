import assert from "node:assert/strict";
import { createServer } from "node:http";
import { test } from "node:test";
import { readSeasonalTheme } from "../lib/seasonal-theme.server.ts";

test("the HTTPS site reads the selected theme from its HTTP upstream", async (t) => {
  const requests: { path: string | undefined; scheme: string | string[] | undefined }[] = [];
  const server = createServer((request, response) => {
    const scheme = request.headers["x-forwarded-proto"];
    requests.push({ path: request.url, scheme });
    if (scheme !== "https") {
      response.writeHead(301, { Location: "/unexpected-redirect" }).end();
      return;
    }
    setTimeout(() => {
      response.writeHead(200, { "Content-Type": "application/json" }).end('{"theme":"yalda"}');
    }, 900);
  });
  t.after(() => server.close());
  await new Promise<void>(resolve => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  assert.ok(address && typeof address === "object");
  const previous = process.env.INTERNAL_API_URL;
  t.after(() => {
    if (previous === undefined) delete process.env.INTERNAL_API_URL;
    else process.env.INTERNAL_API_URL = previous;
  });
  process.env.INTERNAL_API_URL = `http://127.0.0.1:${address.port}`;

  assert.equal(await readSeasonalTheme(true), "yalda");
  assert.equal(await readSeasonalTheme(false), "default");
  assert.deepEqual(requests, [
    { path: "/api/v1/seasonal-theme", scheme: "https" },
    { path: "/api/v1/seasonal-theme", scheme: undefined },
  ]);
});
