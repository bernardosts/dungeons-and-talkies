// Reconnect recipe: fresh conn id -> open stream -> auth -> auth_ok -> resume;
// frontend-api.md sec 6 (api:81-98), frontend-web.md sec 8 (web:190-203).
// Retry policy: 3 attempts, 1s/2s/4s backoff, then offer manual reconnect
// (surfaced via onManual; web:190-203). STREAM FIRST (web:167-170): open() the
// stream before sending any frame; records are born ONLY by GET /sse/{conn_id}.
import type { AuthOkFrame, ServerFrame } from "../wire/frames";
import { newConnId } from "./connId";
import { loadToken } from "./tokenStore";
import type { Transport } from "./transport";

export interface ReconnectOptions {
  transport: Transport;
  connIdFactory?: () => string;
  roomId: string;
  lastSeq: number | null;
  timeoutMs?: number;
  retryDelays?: number[];
  maxAttempts?: number;
  onManual?: () => void;
  // Called at the START of each attempt with the 1-based attempt number
  // (unit-4c ruling: additive banner feed; everything else untouched).
  onAttempt?: (attempt: number) => void;
}

export interface ReconnectResult {
  connId: string;
  is_dm: boolean;
  player_id: string;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error("reconnect: auth_ok timeout"));
    }, ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (err: unknown) => {
        clearTimeout(timer);
        reject(err instanceof Error ? err : new Error(String(err)));
      },
    );
  });
}

export async function reconnect(opts: ReconnectOptions): Promise<ReconnectResult | null> {
  const transport = opts.transport;
  const connIdFactory = opts.connIdFactory ?? newConnId;
  const timeoutMs = opts.timeoutMs ?? 5000;
  const retryDelays = opts.retryDelays ?? [1000, 2000, 4000];
  const maxAttempts = opts.maxAttempts ?? 3;

  const delayFor = (index: number): number => {
    const bounded = Math.min(index, retryDelays.length - 1);
    return retryDelays[bounded] ?? 0;
  };

  async function runAttempt(): Promise<ReconnectResult | null> {
    // Step 1: a FRESH conn id for every stream attempt (api:83-84).
    const connId = connIdFactory();
    // Subscribe BEFORE sending so the auth_ok frame cannot be missed.
    let settleAuth: ((frame: AuthOkFrame) => void) | null = null;
    let failAuth: ((err: Error) => void) | null = null;
    let settled = false;
    const authPromise = new Promise<AuthOkFrame>((resolve, reject) => {
      settleAuth = resolve;
      failAuth = reject;
    });
    // The timeout may win the race; swallow a later rejection to avoid an
    // unhandled rejection (the listener guard below keeps it from firing).
    authPromise.catch(() => {});
    const unsubscribe = transport.onFrame((frame: ServerFrame) => {
      if (settled) {
        return;
      }
      if (frame.type === "auth_ok") {
        settled = true;
        if (settleAuth) {
          settleAuth(frame);
        }
      } else if (frame.type === "error" && frame.message.startsWith("authentication failed")) {
        // Auth failure arrives as an error frame on the stream (api:413-417).
        settled = true;
        if (failAuth) {
          failAuth(new Error(frame.message));
        }
      }
    });
    try {
      // A lost token means a lost identity; there is no recovery path (api:93-96).
      const token = loadToken(opts.roomId);
      if (token === null) {
        throw new Error("reconnect: no persisted token");
      }
      // Step 2: STREAM FIRST -- open the stream, then send frames (web:167-170).
      transport.open(connId);
      // Step 3: auth re-proves identity on the fresh stream (api:87-88, 394-417).
      await transport.send(connId, {
        type: "auth",
        room_id: opts.roomId,
        token: token.token,
      });
      // Step 4: wait for auth_ok; timeout fails the attempt (api:87-88).
      const authOk = await withTimeout(authPromise, timeoutMs);
      // Step 5: resume from the last-seen seq; non-positive replays the whole
      // log (api:89-91, 614-615).
      await transport.send(connId, {
        type: "resume",
        room_id: opts.roomId,
        seq: opts.lastSeq ?? 0,
      });
      // Success: stream stays open; report identity/role from auth_ok (api:590-605).
      return { connId, is_dm: authOk.is_dm, player_id: authOk.player_id };
    } catch {
      return null;
    } finally {
      unsubscribe();
    }
  }

  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    if (opts.onAttempt) {
      opts.onAttempt(attempt + 1);
    }
    const result = await runAttempt();
    if (result !== null) {
      return result;
    }
    // Attempt failed: close the stream, then back off before the next attempt.
    transport.close();
    if (attempt < maxAttempts - 1) {
      await sleep(delayFor(attempt));
    } else {
      // maxAttempts failures: wait the final backoff, then offer manual reconnect.
      await sleep(delayFor(maxAttempts - 1));
      if (opts.onManual) {
        opts.onManual();
      }
      return null;
    }
  }
  return null;
}
