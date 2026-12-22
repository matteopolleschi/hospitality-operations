// Check-in/out made offline (§9). Each event keeps its event_uuid, so sending it
// again never records it twice; the server marks it as not verified.
import { api, ApiError, AttendanceType, errorMessage } from "./api";

type QueuedEvent = { event_uuid: string; assignment_id: string; type: AttendanceType; client_time: string; site_code: string };

const KEY = "attendance-queue-v1";

export function queued(): QueuedEvent[] {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "[]");
  } catch {
    return [];
  }
}

function save(items: QueuedEvent[]) {
  localStorage.setItem(KEY, JSON.stringify(items));
}

const mustRetry = (e: ApiError) => e.status === 0 || e.status >= 500 || e.status === 401 || e.status === 403 || e.status === 429;

/** Sends now; without a connection it queues the event. Returns true if it was queued. */
export async function recordAttendance(assignment_id: string, type: AttendanceType, site_code: string): Promise<boolean> {
  const event = { event_uuid: crypto.randomUUID(), assignment_id, type, client_time: new Date().toISOString(), site_code };
  // Keep the order: nothing overtakes an event that is still waiting.
  if (queued().length === 0) {
    try {
      await api.attendance({ ...event, offline: false });
      return false;
    } catch (e) {
      if ((e as ApiError).status !== 0) throw e;
    }
  }
  save([...queued(), event]);
  return true;
}

let running: Promise<string[]> | null = null;

/** Sends what is waiting, in order. Returns the messages of refused events. */
export function syncQueue(): Promise<string[]> {
  running ??= (async () => {
    const refused: string[] = [];
    for (const event of queued()) {
      try {
        await api.attendance({ ...event, offline: true });
      } catch (e) {
        if (mustRetry(e as ApiError)) break;
        refused.push(`${event.type === "check_in" ? "Entrata" : "Uscita"} delle ${new Date(event.client_time).toLocaleString("it-IT")}: ${errorMessage(e)}`);
      }
      save(queued().filter((q) => q.event_uuid !== event.event_uuid));
    }
    return refused;
  })().finally(() => { running = null; });
  return running;
}
