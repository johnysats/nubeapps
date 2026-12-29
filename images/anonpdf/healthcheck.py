"""Container liveness check (I6).

Docker only marks an unhealthy container; ``restart: unless-stopped`` acts on
exit alone. So after several consecutive failures this kills every process
of the app user, the server exits and Docker restarts it. Needs
``init: true`` in compose: signals never reach PID 1 from inside.
Killing loses the in-memory store, but a hung server cannot serve it anyway.
"""

import os
import signal
import sys
import time
import urllib.request

# Generous: heavy jobs share the CPU. Worst case 3*20 + 2*10 = 80 s must stay
# below the Dockerfile HEALTHCHECK --timeout (90 s), or Docker cuts this short.
ATTEMPTS, TIMEOUT, PAUSE = 3, 20, 10
STARTUP_GRACE = 180  # never kill a server that may still be starting


def container_age() -> float:
    """Seconds since PID 1 (the container's init) started."""
    with open("/proc/1/stat") as f:
        # Field 22 (starttime, in clock ticks) is index 19 once split past the
        # last ")": the command name (field 2) may itself contain spaces/parens.
        ticks = int(f.read().rsplit(")", 1)[1].split()[19])
    with open("/proc/stat") as f:
        btime = next(int(l.split()[1]) for l in f if l.startswith("btime"))
    return time.time() - (btime + ticks / os.sysconf("SC_CLK_TCK"))


def main(kill=os.kill) -> int:
    for attempt in range(ATTEMPTS):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8002/healthz", timeout=TIMEOUT) as r:
                if r.status == 200:
                    return 0
        except Exception:
            pass
        if attempt < ATTEMPTS - 1:
            time.sleep(PAUSE)

    # kill(-1) hits EVERY process of the current user. Outside the container
    # that is the whole host account, so it only runs where the image says so.
    if os.environ.get("ANONPDF_CONTAINER") != "1":
        print("healthz failed; not inside the AnonPDF container, nothing killed", file=sys.stderr)
        return 1
    if container_age() < STARTUP_GRACE:
        return 1  # unhealthy, but let it finish starting
    print("healthz failed; killing the server so Docker restarts it", file=sys.stderr)
    kill(-1, signal.SIGKILL)
    return 1


if __name__ == "__main__":
    sys.exit(main())
