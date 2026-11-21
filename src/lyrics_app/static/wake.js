// Keep a phone's screen on while a song plays. Browsers drop the lock whenever the page
// is hidden, so each poll asks again; that's a no-op while we still hold it.

const wake = { want: false, lock: null, pending: false };

export async function keepAwake(on) {
  if (!navigator.wakeLock) return;  // older browsers, or plain http
  wake.want = on;
  if (!on) {
    wake.lock?.release();
    wake.lock = null;
    return;
  }
  if ((wake.lock && !wake.lock.released) || wake.pending || document.hidden) return;
  wake.pending = true;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (wake.want) wake.lock = lock;
    else lock.release();  // playback stopped while we waited
  } catch {
    // refused, e.g. in battery saver; the next poll tries again
  } finally {
    wake.pending = false;
  }
}
