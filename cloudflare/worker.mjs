import { DurableObject } from "cloudflare:workers";

const APP_PORT = 8000;
const IDLE_TIMEOUT_MS = 10 * 60 * 1000;
const REQUIRED = ["PUBLIC_BASE_URL", "WEB_DATABASE_URL", "WEB_DB_KEY", "HOME_LINK_SECRET"];
const APP_ENV = [
  ...REQUIRED, "STAFF_PASSWORD", "NOTICE_STALE_HOURS",
  "BROWSER_STT", "BROWSER_ENDPOINTING_MS", "DEEPGRAM_API_KEY",
  "LLM_PROVIDER", "LLM_MODEL", "LLM_REASONING_EFFORT", "LLM_API_KEY",
];

export class HantongContainer extends DurableObject {
  starting;
  ready = false;

  async fetch(request) {
    const container = this.ctx.container;
    const port = container.getTcpPort(APP_PORT);

    if (!container.running || !this.ready) {
      this.starting ??= this.startAndWait(container, port).finally(() => {
        this.starting = undefined;
      });
      if (!(await this.starting)) {
        return new Response("Hantong is starting or its database is unavailable.", { status: 503 });
      }
    }

    // The bound port selects the container. Keep the public hostname for the app's Origin check.
    const target = new URL(request.url);
    target.protocol = "http:";
    const forwarded = new Request(target, request);
    forwarded.headers.delete("Host");
    return port.fetch(forwarded);
  }

  async startAndWait(container, port) {
    this.ready = false;
    if (!container.running) {
      const env = { SMS_PROVIDER: "mock", STAFF_COOKIE_SECURE: "1", HF_HUB_DISABLE_TELEMETRY: "1" };
      for (const key of APP_ENV) {
        if (typeof this.env[key] === "string" && this.env[key]) env[key] = this.env[key];
      }
      container.start({ image: container.images.base, instance: "standard-1", enableInternet: true, env });
    }
    await container.setInactivityTimeout(IDLE_TIMEOUT_MS);

    const deadline = Date.now() + 30_000;
    while (Date.now() < deadline) {
      try {
        const response = await port.fetch("http://container/health", { signal: AbortSignal.timeout(1000) });
        await response.body?.cancel();
        if (response.ok) {
          this.ready = true;
          return true;
        }
      } catch {
        // The port can refuse connections while the container starts.
      }
      await scheduler.wait(250);
    }
    return false;
  }
}

export default {
  fetch(request, env) {
    if (REQUIRED.some((key) => !env[key]?.trim())) {
      return new Response("Hantong deployment settings are incomplete.", { status: 503 });
    }
    const publicOrigin = env.PUBLIC_BASE_URL.trim().replace(/\/$/, "");
    if (!publicOrigin.startsWith("https://")) {
      return new Response("Hantong requires an HTTPS public URL.", { status: 503 });
    }
    if (new URL(request.url).origin !== publicOrigin) {
      return new Response("Not found", { status: 404 });
    }
    return env.HANTONG.getByName("hantong").fetch(request);
  },
};
